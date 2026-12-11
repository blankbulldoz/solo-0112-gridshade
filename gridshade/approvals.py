"""Window approval and enablement: freeze a read, then activate it later.

Calibration staff approve a rectangular window against one enablement result.
The approval records the cut it was read at, so later edits never leak into
collector reads. Enabling publishes that frozen result as the single current
enablement of a device; concurrent enablements are serialized by a generation.
"""
from .composite import collect
from .devices import require_device
from .encoding import digest, encode
from .errors import ServiceError
from .inputs import ident, integer, text
from .keys import approval_key, approval_prefix, enablement_key, enabled_key
from .receipts import retry
from .window import Window


def pack_points(points):
    return [[point["x"], point["y"], point["source"], point["action"],
             point["origin_revision"], point["reason"]] for point in points]


def _window_field(body):
    nested = body.get("window")
    return nested if isinstance(nested, dict) else body


def approve(engine, device, body):
    request = ident(body.get("request"), "请求号")
    expected = integer(body.get("expected"), 0, 2**53 - 1, "批准所依据的修订")
    base = body.get("base")
    if base is not None:
        base = ident(base, "基准启用号")
    reason = text(body.get("reason"), "批准说明", 72) if body.get("reason") is not None else None

    def prepare(view, seq):
        current = require_device(view, device)
        window = Window.from_mapping(_window_field(body), current)
        fields = {"expected": expected, "base": base, "window": window.wire(), "reason": reason}
        signature = digest(encode(fields))
        key = approval_key(device, request)
        replay = retry(view, key, signature)
        if replay is not None:
            return {}, replay
        if base is not None:
            origin = view.get(enablement_key(device, base))
            if origin is None:
                raise ServiceError(404, "enablement_missing", "基准启用结果不存在")
            snapshot_seq, revision = origin["snapshot_seq"], origin["revision"]
        else:
            snapshot_seq, revision = view.seq, current["revision"]
        if revision != expected:
            raise ServiceError(409, "stale_revision", f"批准依据应为修订 {expected}，该启用结果来自修订 {revision}",
                               {"expected": expected, "actual": revision})
        with engine.at(snapshot_seq) as snapshot:
            points, counts = collect(snapshot, device, window)
        record = {
            "request": request, "device": device, "seq": seq, "revision": revision,
            "snapshot_seq": snapshot_seq, "base": base, "window": window.wire(), "reason": reason,
            "counts": counts, "points": len(points), "sha256": signature,
            "points_sha256": digest(encode(pack_points(points))),
        }
        return {key: record}, {**record, "replayed": False}

    return engine.write(prepare)


def enable(engine, device, body):
    request = ident(body.get("request"), "请求号")
    approval = ident(body.get("approval"), "批准号")
    expected = integer(body.get("expected"), 0, 2**53 - 1, "前置启用代号")

    def prepare(view, seq):
        require_device(view, device)
        signature = digest(encode({"expected": expected, "approval": approval}))
        key = enablement_key(device, request)
        replay = retry(view, key, signature)
        if replay is not None:
            return {}, replay
        approved = view.get(approval_key(device, approval))
        if approved is None:
            raise ServiceError(404, "approval_missing", "该批准窗口不存在")
        current = view.get(enabled_key(device))
        generation = current["generation"] if current is not None else 0
        if generation != expected:
            raise ServiceError(409, "enablement_superseded", f"现行启用结果已到代号 {generation}，本次提交基于 {expected}",
                               {"enabled": current})
        receipt = {
            "request": request, "device": device, "approval": approval, "generation": generation + 1,
            "seq": seq, "snapshot_seq": approved["snapshot_seq"], "revision": approved["revision"],
            "window": approved["window"], "counts": approved["counts"], "points": approved["points"],
            "sha256": signature,
        }
        pointer = {
            "device": device, "generation": generation + 1, "request": request, "approval": approval,
            "seq": seq, "snapshot_seq": approved["snapshot_seq"], "revision": approved["revision"],
            "window": approved["window"],
        }
        return {key: receipt, enabled_key(device): pointer}, {"replayed": False}

    outcome = engine.write(prepare)
    with engine.view() as view:
        receipt = view.get(enablement_key(device, request))
        return {**_frozen(engine, view, device, receipt), "replayed": outcome["replayed"]}


def _frozen(engine, view, device, receipt):
    approved = view.get(approval_key(device, receipt["approval"]))
    if approved is None:
        raise ServiceError(503, "approval_lost", "批准记录缺失，无法重建启用结果")
    window = Window.from_record(approved["window"])
    with engine.at(approved["snapshot_seq"]) as snapshot:
        record = require_device(snapshot, device)
        points, counts = collect(snapshot, device, window)
        if record["revision"] != approved["revision"] or counts != approved["counts"]:
            raise ServiceError(503, "snapshot_inconsistent", "冻结切面与批准记录不一致")
        if digest(encode(pack_points(points))) != approved["points_sha256"]:
            raise ServiceError(503, "snapshot_inconsistent", "冻结切面的坐标摘要与批准记录不一致")
    return {
        "device": record, "request": receipt["request"], "approval": approved["request"],
        "generation": receipt["generation"], "seq": receipt["seq"], "snapshot_seq": approved["snapshot_seq"],
        "revision": approved["revision"], "reason": approved["reason"], "window": window.wire(),
        "points": points, "counts": counts, "sha256": receipt["sha256"],
        "points_sha256": approved["points_sha256"],
    }


def read_enablement(engine, device, request):
    with engine.view() as view:
        receipt = view.get(enablement_key(device, request))
        if receipt is None:
            raise ServiceError(404, "enablement_missing", "未找到该启用回执")
        return _frozen(engine, view, device, receipt)


def current(engine, device):
    with engine.view() as view:
        pointer = view.get(enabled_key(device))
        if pointer is None:
            raise ServiceError(404, "not_enabled", "该探测器还没有启用的窗口")
        receipt = view.get(enablement_key(device, pointer["request"]))
        if receipt is None:
            raise ServiceError(503, "enablement_lost", "现行启用回执缺失")
        return _frozen(engine, view, device, receipt)


def read_approval(engine, device, request):
    with engine.view() as view:
        record = view.get(approval_key(device, request))
        if record is None:
            raise ServiceError(404, "approval_missing", "未找到该批准窗口")
        return record


def approvals(engine, device, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        records = [value for _, value in view.matching(approval_prefix(device))]
        return {"seq": view.seq, "approvals": records}
