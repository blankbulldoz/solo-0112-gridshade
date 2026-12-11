from .devices import require_device
from .edits import normalize
from .errors import ServiceError
from .inputs import ident, integer
from .keys import device_key, point_key, receipt_key
from .receipts import DEFAULT_SOURCE, fingerprint, retry


def submit(engine, device, body):
    request = ident(body.get("request"), "请求号")
    source = ident(body.get("source", DEFAULT_SOURCE), "录入端")
    expected = integer(body.get("expected"), 0, 2**53 - 1, "前置修订")

    def prepare(view, seq):
        current = require_device(view, device)
        edits = normalize(body.get("edits"), current)
        signature = fingerprint(expected, edits)
        replay = retry(view, device, source, request, signature)
        if replay is not None:
            return {}, replay
        if current["revision"] != expected:
            raise ServiceError(409, "stale_revision", f"探测器已更新到修订 {current['revision']}，请重新查看")
        revision = current["revision"] + 1
        receipt = {"request": request, "source": source, "revision": revision, "seq": seq,
                   "changes": len(edits), "sha256": signature}
        changes = {device_key(device): {**current, "revision": revision},
                   receipt_key(device, source, request): receipt}
        for edit in edits:
            point = point_key(device, edit["x"], edit["y"], edit["plane"])
            changes[point] = None if edit["action"] == "remove" else {
                "action": edit["action"], "reason": edit["reason"], "revision": revision,
            }
        return changes, {**receipt, "replayed": False}

    return engine.write(prepare)
