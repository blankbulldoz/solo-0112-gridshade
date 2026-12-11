from .devices import require_device
from .edits import normalize
from .errors import ServiceError
from .inputs import ident, integer
from .keys import device_key, point_key, receipt_key, stamp_key
from .receipts import fingerprint, retry


def last_write(view, device, edit):
    """Revision of the last write to one layer and coordinate, plus its mark.

    Stamps survive removal, so a point masked and then withdrawn still counts as
    written. Marks written before stamps existed fall back to their own revision.
    """
    stamp = view.get(stamp_key(device, edit["x"], edit["y"], edit["plane"]))
    mark = view.get(point_key(device, edit["x"], edit["y"], edit["plane"]))
    revisions = [item["revision"] for item in (stamp, mark) if item is not None]
    return mark, max(revisions, default=None)


def conflicts(view, device, edits, expected):
    found = []
    for edit in edits:
        mark, revision = last_write(view, device, edit)
        if revision is None or revision <= expected:
            continue
        found.append({
            "x": edit["x"], "y": edit["y"], "plane": edit["plane"],
            "expected": expected, "revision": revision,
            "action": None if mark is None else mark["action"],
            "reason": None if mark is None else mark["reason"],
        })
    return found


def submit(engine, device, body):
    request = ident(body.get("request"), "请求号")
    expected = integer(body.get("expected"), 0, 2**53 - 1, "前置修订")

    def prepare(view, seq):
        current = require_device(view, device)
        edits = normalize(body.get("edits"), current)
        signature = fingerprint(expected, edits)
        key = receipt_key(device, request)
        replay = retry(view, key, signature)
        if replay is not None:
            return {}, replay
        if expected > current["revision"]:
            raise ServiceError(409, "stale_revision", f"前置修订 {expected} 超过当前修订 {current['revision']}", {"conflicts": []})
        found = conflicts(view, device, edits, expected)
        if found:
            raise ServiceError(409, "stale_revision", "提交含他人已写入的层和坐标，整批未生效",
                               {"conflicts": found, "revision": current["revision"]})
        revision = current["revision"] + 1
        receipt = {"request": request, "revision": revision, "seq": seq, "changes": len(edits), "sha256": signature}
        changes = {device_key(device): {**current, "revision": revision}, key: receipt}
        for edit in edits:
            changes[point_key(device, edit["x"], edit["y"], edit["plane"])] = (
                None if edit["action"] == "remove"
                else {"action": edit["action"], "reason": edit["reason"], "revision": revision}
            )
            changes[stamp_key(device, edit["x"], edit["y"], edit["plane"])] = {"revision": revision, "seq": seq}
        return changes, {**receipt, "replayed": False}

    return engine.write(prepare)
