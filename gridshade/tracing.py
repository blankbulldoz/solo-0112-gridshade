"""Late detector-usage records and retroactive trace decisions.

领域映射（与工位术语对应）：

* 临时放行 / 遮回 —— 台架层同一坐标先 ``pass`` 后 ``mask``（或 ``remove``）的版本链；
* 恢复批准 —— 含台架遮点的整批提交，其收据保留修订、序号与原批准范围；
* 实际用过的切面 —— 使用记录绑定的班次在登记时钉住的 cut seq，按版本链重建；
* 子单 —— 工单内逐坐标的决定，只有确实落在临时放行区间内的恢复批准才会被重新送审；
* 待核 —— 班次、有效标记或原批准引用缺失，不能自动定性的坐标。

所有结论只从某个稳定 ``View`` 的版本链与持久收据推导，后台刷段/压实后仍可复查。
"""
from .devices import require_device
from .encoding import digest, encode
from .errors import ServiceError
from .history import effective, full_chain, pass_intervals
from .inputs import ident, integer, invalid, text
from .keys import (shift_key, shift_prefix, trace_chunk_key,
                   trace_key, trace_prefix, usage_key, usage_prefix,
                   withdraw_key, withdraw_prefix)
from .window import Window

DECISION_CHUNK = 64
USAGE_POINT_LIMIT = 2_048
OUTCOMES = ("resubmit", "continue", "unverified")


def fingerprint(payload):
    return digest(encode(payload))


def require_window(body, device, label="批准窗口"):
    if not isinstance(body, dict):
        invalid(f"{label}须为矩形对象")
    x = integer(body.get("x", 0), 0, device["width"] - 1, "窗口起点 X")
    y = integer(body.get("y", 0), 0, device["height"] - 1, "窗口起点 Y")
    w = integer(body.get("w", device["width"] - x), 1, device["width"] - x, "窗口宽度")
    h = integer(body.get("h", device["height"] - y), 1, device["height"] - y, "窗口高度")
    return {"x": x, "y": y, "w": w, "h": h}


def normalize_coordinates(body, device, window):
    raw = body.get("coordinates")
    if raw is None:
        raw = [{"x": x, "y": y}
               for y in range(window["y"], window["y"] + window["h"])
               for x in range(window["x"], window["x"] + window["w"])]
    if not isinstance(raw, list) or not 1 <= len(raw) <= USAGE_POINT_LIMIT:
        invalid(f"追溯坐标须为 1 至 {USAGE_POINT_LIMIT} 项")
    points = {}
    bound = Window(window["x"], window["y"], window["w"], window["h"])
    for item in raw:
        if not isinstance(item, dict):
            invalid("追溯坐标格式无效")
        x = integer(item.get("x"), 0, device["width"] - 1, "横坐标")
        y = integer(item.get("y"), 0, device["height"] - 1, "纵坐标")
        if not bound.contains(x, y):
            invalid("追溯坐标超出声明的批准窗口")
        points[(y, x)] = (x, y)
    return [points[key] for key in sorted(points)]


def register_shift(engine, device, body):
    shift = ident(body.get("shift"), "班次号")
    note = text(body.get("note", "班次切面登记"), "班次说明", 72)

    def prepare(view, seq):
        require_device(view, device)
        key = shift_key(device, shift)
        if view.get(key) is not None:
            raise ServiceError(409, "shift_exists", "该班次已登记切面")
        record = {"shift": shift, "cut": seq, "note": note, "seq": seq}
        return {key: record}, record

    return engine.write(prepare)


def list_shifts(engine, device, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        return {"seq": view.seq, "shifts": [value for _, value in view.matching(shift_prefix(device))]}


def ingest_usage(engine, device, body):
    record_id = ident(body.get("record"), "使用记录号")
    shift = ident(body.get("shift"), "班次号")
    sampled_at = text(body.get("sampled_at"), "采样时间", 48)

    def prepare(view, seq):
        current = require_device(view, device)
        window = require_window(body, current, "使用窗口")
        coordinates = normalize_coordinates(body, current, window)
        if view.get(shift_key(device, shift)) is None:
            raise ServiceError(404, "shift_missing", "使用记录引用的班次未登记切面")
        payload = {"shift": shift, "sampled_at": sampled_at, "window": window, "coordinates": coordinates}
        signature = fingerprint(payload)
        key = usage_key(device, record_id)
        stored = view.get(key)
        if stored is not None:
            if stored["sha256"] != signature:
                raise ServiceError(409, "usage_reused", "使用记录号已用于另一份内容")
            return {}, {**stored, "replayed": True}
        value = {"record": record_id, **payload, "sha256": signature, "ingest_seq": seq}
        return {key: value}, {**value, "replayed": False}

    return engine.write(prepare)


def get_usage(engine, device, record_id, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        value = view.get(usage_key(device, record_id))
        if value is None:
            raise ServiceError(404, "usage_missing", "未找到该使用记录")
        return value


def list_usage(engine, device, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        return {"seq": view.seq, "records": [value for _, value in view.matching(usage_prefix(device))]}


def _receipt_map(view, device):
    """All confirmed receipts of one device keyed by the revision they produced."""
    prefix = f"receipt/{device}/"
    result = {}
    for key, receipt in view.matching(prefix):
        result.setdefault(receipt["revision"], receipt)
    return result


def _state_brief(state):
    row = state["row"]
    return {"plane": state["plane"], "action": row.value["action"],
            "revision": row.value["revision"], "seq": row.seq, "reason": row.value["reason"]}


def _base_decision(x, y, usage, window, cut):
    return {"x": x, "y": y, "record": usage["record"], "shift": usage["shift"],
            "sampled_at": usage["sampled_at"], "used_cut": cut, "window": window}


def _decide_coordinate(view, device, x, y, usage, shift_record, window, receipts, head_seq):
    cut = shift_record["cut"]
    base = _base_decision(x, y, usage, window, cut)
    used = effective(view, device, x, y, cut)
    head = effective(view, device, x, y, head_seq)
    bench_rows = full_chain(view, device, x, y, "bench")

    def unverified(reason, detail):
        return {**base, "outcome": "unverified", "reason": reason, "detail": detail,
                "used_state": None if used is None else _state_brief(used)}

    if used is None:
        return unverified("mark_missing", "采样切面内该坐标没有任何有效标记，找不到实际引用")

    if used["plane"] == "bench" and used["row"].value["action"] == "mask":
        # 采样时该坐标仍按台架遮挡使用：原恢复批准没有被临时放行消费，继续有效。
        current_revision = None if head is None else head["row"].value["revision"]
        return {**base, "outcome": "continue",
                "approval_revision": used["row"].value["revision"],
                "approval_request": receipts.get(used["row"].value["revision"], {}).get("request"),
                "evidence": {
                    "sampled_at": usage["sampled_at"], "used_cut": cut,
                    "used_effective": _state_brief(used),
                    "current_state": None if head is None else _state_brief(head),
                    "current_matches_approval": current_revision == used["row"].value["revision"],
                    "window": window,
                }}

    if used["plane"] != "bench" or used["row"].value["action"] != "pass":
        # 出厂遮点或无标记被采样，不涉及台架临时放行/恢复批准。
        return unverified("not_passed", "采样切面内该坐标未处于台架临时放行状态，未引用恢复批准")

    # 采样时确实处于台架临时放行：找放行之后第一个台架遮回。
    mask_row = None
    for row in bench_rows:
        if row.seq > cut and row.value is not None and row.value["action"] == "mask":
            mask_row = row
            break
    if mask_row is None:
        return unverified("recover_missing", "放行之后没有遮回提交，不存在需要追溯的恢复批准")

    receipt = receipts.get(mask_row.value["revision"])
    if receipt is None:
        return unverified("approval_missing", "遮回修订的原批准收据已不在可读切面，留待人工核对")
    if head is None or head["plane"] != "bench" or head["row"].value["action"] != "mask":
        return unverified("mask_not_current", "当前切面的有效结果已不是台架遮挡，原批准范围无法对回")
    if head["row"].value["revision"] != mask_row.value["revision"]:
        return unverified("approval_superseded", "遮回批准已被后续台架修订取代，需按现行批准另开核对")

    intervals = [list(span) for span in pass_intervals(bench_rows)
                 if cut >= span[0] and (span[1] is None or cut < span[1])]
    evidence = {
        "sampled_at": usage["sampled_at"], "used_cut": cut,
        "used_effective": _state_brief(used),
        "pass_revision": used["row"].value["revision"], "pass_seq": used["row"].seq,
        "pass_reason": used["row"].value["reason"], "pass_intervals": intervals,
        "mask_seq": mask_row.seq, "mask_revision": mask_row.value["revision"],
        "mask_reason": mask_row.value["reason"],
        "approval_receipt": receipt["request"], "approval_seq": receipt["seq"],
        "approval_revision": receipt["revision"], "approval_sha256": receipt["sha256"],
        "current_state": _state_brief(head), "window": window,
    }
    return {**base, "outcome": "resubmit",
            "sub_order": f"{receipt['request']}@{x},{y}",
            "approval_request": receipt["request"], "evidence": evidence}


def _load_inputs(view, device, record_ids):
    require_device(view, device)
    usages = []
    for record_id in record_ids:
        value = view.get(usage_key(device, record_id))
        if value is None:
            raise ServiceError(404, "usage_missing", f"使用记录 {record_id} 尚未送达")
        usages.append(value)
    window = dict(usages[0]["window"])
    for value in usages[1:]:
        if value["window"] != window:
            raise ServiceError(409, "window_mismatch", "同一工单只能追溯同一批准窗口的使用记录")
    return usages, window


def _group_decisions(decisions):
    grouped = {outcome: [] for outcome in OUTCOMES}
    for decision in decisions:
        grouped[decision["outcome"]].append(decision)
    return grouped


def _read_decisions(view, device, order, chunks):
    decisions = []
    for index in range(chunks):
        part = view.get(trace_chunk_key(device, order, index))
        if part is None:
            raise ServiceError(500, "trace_corrupt", "工单决定分片缺失，卷内容不完整")
        decisions.extend(part["decisions"])
    return decisions


def _available_decisions(view, device, order, chunks):
    """Tolerant read for an order interrupted before its finalize commit."""
    decisions, missing = [], []
    for index in range(chunks):
        part = view.get(trace_chunk_key(device, order, index))
        if part is None:
            missing.append(index)
        else:
            decisions.extend(part["decisions"])
    return decisions, missing


def _target_resubmits(view, device, target_order):
    """Resubmit sub-orders of the previous-round order being withdrawn."""
    target = view.get(trace_key(device, target_order))
    if target is None:
        return None
    if target["state"] != "ready":
        # 前序工单在持久化途中中断，没有已确认的送审子单可撤回。
        return []
    result = []
    for decision in _read_decisions(view, device, target_order, target["chunks"]):
        if decision["outcome"] == "resubmit" and not decision.get("withdrawn"):
            result.append({"x": decision["x"], "y": decision["y"],
                           "sub_order": decision["sub_order"], "target_order": target_order})
    return result


def trace(engine, device, body):
    order = ident(body.get("order"), "追溯工单号")
    records = body.get("records")
    if not isinstance(records, list) or not records or len(records) > 64:
        invalid("追溯须引用 1 至 64 批已送达的使用记录")
    record_ids = [ident(item, "使用记录号") for item in records]
    withdraw_of = body.get("withdraw_order")
    if withdraw_of is not None:
        withdraw_of = ident(withdraw_of, "前序工单号")
    note = text(body.get("note", "迟到记录追溯"), "追溯说明", 72)

    with engine.view() as view:
        head_seq = view.seq
        header_key = trace_key(device, order)
        existing = view.get(header_key)
        if existing is not None:
            return _replay_order(view, device, order, existing, body)
        usages, window = _load_inputs(view, device, record_ids)
        if withdraw_of is not None and view.get(trace_key(device, withdraw_of)) is None:
            raise ServiceError(404, "trace_missing", "要撤回的前序工单不存在")
        receipts = _receipt_map(view, device)
        decisions = []
        for usage in usages:
            shift_record = view.get(shift_key(device, usage["shift"]))
            if shift_record is None:
                for x, y in usage["coordinates"]:
                    decisions.append({**_base_decision(x, y, usage, window, None),
                                      "outcome": "unverified", "reason": "shift_missing",
                                      "detail": "班次切面登记已不可读，留待人工核对", "used_state": None})
                continue
            for x, y in usage["coordinates"]:
                decisions.append(_decide_coordinate(view, device, x, y, usage, shift_record,
                                                    window, receipts, head_seq))
        withdrawals = _target_resubmits(view, device, withdraw_of) if withdraw_of is not None else []
        if withdrawals is None:
            raise ServiceError(404, "trace_missing", "要撤回的前序工单不存在")
        payload = {"records": record_ids, "window": window, "withdraw_order": withdraw_of, "note": note}
        signature = fingerprint(payload)

    # 结论只来自上面的稳定切面；随后在写锁内分事务持久化，新提交不改变已得结论。
    for decision in decisions:
        if decision["outcome"] == "resubmit":
            decision["state"] = "open"
    summary = {outcome: len(group) for outcome, group in _group_decisions(decisions).items()}
    chunks = (len(decisions) + DECISION_CHUNK - 1) // DECISION_CHUNK

    def persist_header(view, seq):
        header = {"order": order, "device": device, "records": record_ids, "window": window,
                  "withdraw_order": withdraw_of, "note": note, "sha256": signature,
                  "summary": summary, "chunks": max(chunks, 1),
                  "state": "open", "head_seq": head_seq, "created_seq": seq}
        return {header_key: header}, header

    header = engine.write(persist_header)
    for index in range(chunks):
        part = decisions[index * DECISION_CHUNK:(index + 1) * DECISION_CHUNK]
        key = trace_chunk_key(device, order, index)
        value = {"order": order, "chunk": index, "decisions": part}
        engine.write(lambda view, seq, key=key, value=value: ({key: value}, value))
    for item in withdrawals:
        key = withdraw_key(device, order, item["x"], item["y"])
        value = {"order": order, "target": withdraw_of, "x": item["x"], "y": item["y"],
                 "sub_order": item["sub_order"], "state": "withdrawn"}
        engine.write(lambda view, seq, key=key, value=value: ({key: value}, value))

    def finalize(view, seq):
        ready = {**view.get(header_key), "state": "ready", "ready_seq": seq}
        return {header_key: ready}, ready

    ready = engine.write(finalize)
    return _order_response(ready, decisions, withdrawals)


def _replay_order(view, device, order, existing, body):
    if existing["state"] != "ready":
        raise ServiceError(409, "trace_interrupted",
                           "该工单号的上一次追溯在持久化途中中断，请改用新工单号重提")
    signature = fingerprint({"records": existing["records"], "window": existing["window"],
                             "withdraw_order": existing["withdraw_order"], "note": existing["note"]})
    requested = fingerprint({"records": body.get("records"), "window": existing["window"],
                             "withdraw_order": body.get("withdraw_order"),
                             "note": body.get("note", "迟到记录追溯")})
    if requested != signature:
        raise ServiceError(409, "trace_reused", "工单号已用于另一份追溯内容")
    decisions = _read_decisions(view, device, order, existing["chunks"])
    withdrawals = _target_resubmits(view, device, existing["withdraw_order"]) \
        if existing["withdraw_order"] else []
    return {**_order_response(existing, decisions, withdrawals or []), "replayed": True}


def _order_response(header, decisions, withdrawals):
    grouped = _group_decisions(decisions)
    open_subs = [decision for decision in grouped["resubmit"] if not decision.get("withdrawn")]
    withdrawn = [{
        "x": item["x"], "y": item["y"], "sub_order": item["sub_order"],
        "state": "withdrawn", "target_order": item.get("target_order"),
        "target": header["withdraw_order"],
    } for item in withdrawals]
    return {
        "order": header["order"], "device": header["device"], "state": header["state"],
        "records": header["records"], "window": header["window"],
        "withdraw_order": header["withdraw_order"], "head_seq": header["head_seq"],
        "summary": header["summary"], "sha256": header["sha256"],
        "resubmit": open_subs,
        "withdrawn": withdrawn,
        "continue": grouped["continue"], "unverified": grouped["unverified"],
        "withdrawals": list(withdrawals),
    }


def get_order(engine, device, order, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        header = view.get(trace_key(device, order))
        if header is None:
            raise ServiceError(404, "trace_missing", "未找到该追溯工单")
        if header["state"] != "ready":
            # 工单头已确认但分块/终态在崩溃前未写完：暴露中断证据，不伪装成已完成。
            decisions, missing = _available_decisions(view, device, order, header["chunks"])
            response = _order_response(header, decisions, [])
            response["interrupted"] = True
            response["missing_chunks"] = missing
            response["message"] = "追溯在持久化途中中断，已确认的部分决定如下，请用新工单号重提"
            return response
        decisions = _read_decisions(view, device, order, header["chunks"])
        withdrawals = _target_resubmits(view, device, header["withdraw_order"]) \
            if header["withdraw_order"] else []
        return _order_response(header, decisions, withdrawals or [])


def list_orders(engine, device, token=None):
    with engine.view(token) as view:
        require_device(view, device)
        orders = []
        for key, header in view.matching(trace_prefix(device)):
            if key == trace_key(device, header["order"]):
                orders.append({"order": header["order"], "state": header["state"],
                               "summary": header["summary"], "records": header["records"],
                               "head_seq": header["head_seq"], "withdraw_order": header["withdraw_order"]})
        return {"seq": view.seq, "orders": orders}


def list_withdrawals(engine, device, token=None):
    """Durable audit trail of every sub-order withdrawal across trace orders."""
    with engine.view(token) as view:
        require_device(view, device)
        markers = [value for _, value in view.matching(withdraw_prefix(device)) if value is not None]
        markers.sort(key=lambda value: (value["order"], value["y"], value["x"]))
        return {"seq": view.seq, "withdrawals": markers}
