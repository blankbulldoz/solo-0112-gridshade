"""恢复核对：用卷外客户收据账本逐笔对账，并校验多点编辑的语义终态。"""
from .dataset import DEVICE
from .traffic import full_window, point_lookup

def _point_key(device, x, y, plane):
    return f"point/{device}/{y:04d}/{x:04d}/{plane}"


def multi_edit_atomicity(client, dataset, ledger, *, volume, frame_evidence=None):
    """已确认多点编辑必须整笔完整可见，分两条独立路径证明。

    路径一（HTTP 终态）：完全不看服务端状态，按客户账本顺序在本地重放
    每个点的最后动作，得到独立期望终态，再与现行窗口逐层比对。
    路径二（磁盘原子性）：基于压实前/急停时采集的帧证据，账本里每个已
    确认请求对应的事务序号都必须存在，且该序号下的点数等于该笔编辑数
    （一事务一帧、整帧可见或整帧缺失，不存在半笔）。压实后旧版本行会被
    合并回收，所以不能用压实后的段重数，只能用当时的 WAL 帧快照。
    """
    # 路径一：本地重放客户确认。
    local_final = {}
    edit_count_by_request = {}
    for entry in ledger.records:
        body = entry.get("body") or {}
        edits = body.get("edits")
        if not edits:
            continue
        edit_count_by_request[entry["request"]] = len(edits)
        for item in edits:
            key = _point_key(DEVICE, item["x"], item["y"], item["plane"])
            local_final[key] = None if item["action"] == "remove" else item

    window = full_window(client)
    server_final = {}
    for point in window["points"]:
        for plane, value in point["layers"].items():
            server_final[_point_key(DEVICE, point["x"], point["y"], plane)] = value

    state_mismatches = []
    for key, expected_item in local_final.items():
        observed = server_final.get(key)
        if expected_item is None:
            if observed is not None:
                state_mismatches.append({"key": key, "reason": "本地重放为移除但服务端仍可见"})
        else:
            if observed is None or observed["action"] != expected_item["action"]:
                state_mismatches.append({"key": key, "reason": "终态动作不符",
                                         "expected": expected_item["action"],
                                         "observed": observed and observed["action"]})
    extra_keys = set(server_final) - set(local_final)
    if extra_keys:
        state_mismatches.append({"reason": "服务端出现账本外的点", "keys": sorted(extra_keys)[:5]})

    # 路径二：用压实前/急停时的帧证据核对整笔完整性。
    rows_by_seq = frame_evidence if frame_evidence is not None else disk_materialized(volume)
    request_seq = {entry["request"]: entry["seq"] for entry in ledger.records
                   if entry["request"] != "<register>"}
    frame_problems = []
    checked_transactions = 0
    for request, seq in request_seq.items():
        rows = rows_by_seq.get(seq)
        if not rows:
            frame_problems.append({"request": request, "seq": seq, "reason": "已确认事务在帧证据中完全缺失"})
            continue
        point_rows = [row for row in rows if row.key.startswith(f"point/{DEVICE}/")]
        checked_transactions += 1
        if len(point_rows) != edit_count_by_request[request]:
            frame_problems.append({"request": request, "seq": seq,
                                   "reason": "事务点数与客户确认不一致",
                                   "frame_points": len(point_rows),
                                   "confirmed_edits": edit_count_by_request[request]})

    return {
        "http_state_mismatches": state_mismatches[:10],
        "frame_problems": frame_problems[:10],
        "checked_transactions": checked_transactions,
        "ok": not state_mismatches and not frame_problems,
    }


def disk_materialized(volume):
    from . import disk_forensics as disk
    return disk.materialized_rows(volume)


def reconcile_ledger(client, ledger, *, expect_missing=()):
    """账本中每一笔客户确认都必须在重开的卷上逐笔查到同一收据。

    expect_missing 中的请求号对应“客户从未收到确认”的半帧事务，
    服务端也必须查无此收据。
    """
    report = {"matched": 0, "mismatches": [], "confirmed_missing": [], "unexpected": []}
    server_side = {}
    for entry in ledger.records:
        if entry["request"] == "<register>":
            continue
        code, body = client.call(f"detectors/{DEVICE}/receipts/{entry['request']}")
        if code == 404:
            if entry["request"] in expect_missing:
                report["confirmed_missing"].append(entry["request"])
                continue
            report["unexpected"].append({"request": entry["request"], "reason": "客户有确认但服务端缺收据"})
            continue
        assert code == 200, (entry["request"], code, body)
        server_side[entry["request"]] = body
        problems = []
        for field in ("seq", "revision", "changes", "sha256"):
            if body.get(field) != entry[field]:
                problems.append({"field": field, "ledger": entry[field], "server": body.get(field)})
        if problems:
            report["mismatches"].append({"request": entry["request"], "problems": problems})
        else:
            report["matched"] += 1

    for request in expect_missing:
        if request in ledger.by_request():
            report["unexpected"].append({"request": request, "reason": "半帧事务不应出现在客户账本"})
        else:
            code, body = client.call(f"detectors/{DEVICE}/receipts/{request}")
            if code != 404:
                report["unexpected"].append({"request": request, "reason": "半帧事务在服务端可见", "body": body})
            elif request not in report["confirmed_missing"]:
                report["confirmed_missing"].append(request)
    report["ok"] = not report["mismatches"] and not report["unexpected"]
    return report


def replay_idempotency(client, ledger):
    """相同语义重投必须返回原收据（200 + replayed），用于崩溃后请求号核对路径。"""
    checked = []
    for entry in ledger.records[-6:]:
        if entry["request"] == "<register>" or entry.get("body", {}).get("edits") is None:
            continue
        body = entry["body"]
        code, reply = client.call(f"detectors/{DEVICE}/edits", body)
        ok = code == 200 and reply["replayed"] and reply["seq"] == entry["seq"] and reply["sha256"] == entry["sha256"]
        checked.append({"request": entry["request"], "ok": ok, "code": code})
    return {"checks": checked, "ok": all(item["ok"] for item in checked)}


def expected_final_counts(dataset):
    """独立计算数据集语义终态的三类计数，不依赖服务端实现。"""
    state = {}  # (x,y,plane) -> action 或 None（移除）
    for commit in dataset.commits:
        for item in commit.edits:
            state[(item["x"], item["y"], item["plane"])] = None if item["action"] == "remove" else item["action"]
    points = {}
    for (x, y, plane), action in state.items():
        if action is None:
            continue
        points.setdefault((x, y), {})[plane] = action
    masked = 0
    explicit_pass = 0
    for stack in points.values():
        top = stack.get("bench", stack.get("factory"))
        if top == "mask":
            masked += 1
        else:
            explicit_pass += 1
    total = dataset.width * dataset.height
    return {"masked": masked, "explicit_pass": explicit_pass, "unmarked": total - len(points),
            "occupied_points": len(points)}


def semantic_state(client, dataset, *, extra_masked=0):
    """校验窗口计数与关键坐标的多层可见性。

    extra_masked：并发窗口新增的遮点数，全部落在原本无标记的坐标上，
    因此 masked 增加 N、unmarked 减少 N，explicit_pass 不变。
    """
    window = full_window(client)
    expected = expected_final_counts(dataset)
    expected_adjusted = {
        "masked": expected["masked"] + extra_masked,
        "explicit_pass": expected["explicit_pass"],
        "unmarked": expected["unmarked"] - extra_masked,
    }
    counts = dict(window["counts"])
    count_ok = all(counts[key] == expected_adjusted[key] for key in expected_adjusted)
    checks = []

    def expect_point(x, y, plane, present, *, action=None):
        layer = point_lookup(window, x, y, plane)
        if present:
            ok = layer is not None and layer["action"] == action
        else:
            ok = layer is None
        checks.append({"x": x, "y": y, "plane": plane, "ok": ok, "observed": layer})

    # 出厂遮点完整可见；台架放行压住同坐标出厂遮点（两层记录都在）。
    expect_point(0, 0, "factory", True, action="mask")
    expect_point(0, 0, "bench", True, action="pass")
    # 台架遮点撤除后该坐标回落：台架层无记录，出厂遮点仍在。
    expect_point(63, 0, "bench", False)
    expect_point(63, 0, "factory", True, action="mask")
    # 出厂移除：出厂层记录消失，采样点不出现在稀疏列表。
    expect_point(0, 63, "factory", False)
    expect_point(32, 32, "factory", True, action="mask")
    point00 = next(p for p in window["points"] if p["x"] == 0 and p["y"] == 0)
    checks.append({"x": 0, "y": 0, "plane": "composite", "ok": point00["masked"] is False
                   and point00["source"] == "bench", "observed": {"source": point00["source"],
                                                                   "masked": point00["masked"]}})
    point63 = next(p for p in window["points"] if p["x"] == 63 and p["y"] == 0)
    checks.append({"x": 63, "y": 0, "plane": "composite", "ok": point63["masked"] is True
                   and point63["source"] == "factory", "observed": {"source": point63["source"],
                                                                     "masked": point63["masked"]}})
    return {"seq": window["seq"], "counts": counts, "expected_counts": expected,
            "expected_adjusted": expected_adjusted,
            "extra_masked": extra_masked, "count_ok": count_ok,
            "checks": checks, "ok": count_ok and all(item["ok"] for item in checks)}
