"""迟到使用记录追溯的端到端复演（真实 HTTP 入口 + 隔离卷）。

场景：某坐标的台架临时放行（pass）被采样程序实际使用后又遮回（mask），
一份覆盖 64 批的探测器使用记录迟到送达。复演用相同坐标、相同当前遮挡做两次
追溯，只改变迟到记录归属的班次（原批准覆盖的临时放行班次 / 后一班遮回班次）：

* 第一轮只对确实落在临时放行区间内的恢复批准重新送审，给出可继续使用的子单；
* 第二轮撤回第一轮受影响的子单，其他已有批准继续用，找不到实际引用的留待核；
* 后台刷段/压实并开新切面后，原样重投仍能找回原决定和证据；
* 从送达迟到记录到出可复查工单，本机耗时不超过 2 秒。
"""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .client import service

DEVICE = "late-trace-chip"
ROOT = f"detectors/{DEVICE}"
BATCHES = 64
BUDGET_SECONDS = 2.0

# 每个语义桶在 128×128 窗口内取若干坐标，64 批轮流覆盖这些坐标。
PASS_POINTS = [(10, 10), (11, 12), (12, 14), (13, 16), (14, 18)]      # 临时放行后遮回 -> resubmit
MASK_POINTS = [(30, 20), (31, 22), (32, 24)]                          # 采样时仍遮挡 -> continue
FACTORY_POINTS = [(50, 30), (51, 32)]                                 # 只有出厂遮点 -> unverified
UNMARKED_POINT = (70, 40)                                             # 无标记 -> unverified
TRACE_POINTS = PASS_POINTS + MASK_POINTS + FACTORY_POINTS + [UNMARKED_POINT]


def edit(client, revision, request, edits):
    return client.call(f"{ROOT}/edits", {"request": request, "expected": revision, "edits": edits}, status=201)


def maintenance(client, kind):
    job = client.call("maintenance", {"kind": kind}, status=202)
    deadline = monotonic() + 8
    while monotonic() < deadline:
        status = client.call("volume")["maintenance"]
        if status["id"] == job["id"] and status["state"] == "done":
            return status
        assert status["state"] != "failed", status
        sleep(0.01)
    raise RuntimeError("维护超时")


def build_history(client):
    """登记 128×128 探测器并制造 遮点 -> 放行 -> 遮回 的完整版本链。"""
    client.call("detectors", {"device": DEVICE, "label": "迟到追溯试片",
                              "width": 128, "height": 128}, status=201)
    factory_edits = [{"x": x, "y": y, "plane": "factory", "action": "mask", "reason": "出厂暗点"}
                     for x, y in PASS_POINTS + MASK_POINTS + FACTORY_POINTS]
    edit(client, 0, "factory-mask", factory_edits)                                   # rev 1
    # 第一班：台架对 PASS_POINTS 临时放行；MASK_POINTS 直接台架遮挡。
    pass_edits = [{"x": x, "y": y, "plane": "bench", "action": "pass", "reason": "临时放行复测"}
                  for x, y in PASS_POINTS]
    mask_edits = [{"x": x, "y": y, "plane": "bench", "action": "mask", "reason": "台架恢复批准"}
                  for x, y in MASK_POINTS]
    edit(client, 1, "bench-pass-and-mask", pass_edits + mask_edits)                  # rev 2
    # 登记临时放行班次（cut 钉在放行可见的切面）。
    pass_shift = client.call(f"{ROOT}/shifts", {"shift": "pass-shift",
                                                "note": "原批准覆盖的临时放行班次"}, status=201)
    # 后一班：把临时放行的点全部遮回（恢复批准），再登记后一班切面。
    recover_edits = [{"x": x, "y": y, "plane": "bench", "action": "mask", "reason": "暗点复位遮回"}
                     for x, y in PASS_POINTS]
    recover_receipt = edit(client, 2, "bench-recover", recover_edits)                # rev 3
    mask_shift = client.call(f"{ROOT}/shifts", {"shift": "mask-shift",
                                                "note": "遮回后的后一班"}, status=201)
    return pass_shift, mask_shift, recover_receipt


def deliver_late_records(client, shift, prefix):
    """送达 64 批迟到使用记录，每批引用一个 128×128 批准窗口和语义坐标。"""
    timing = []
    for batch in range(BATCHES):
        coords = [TRACE_POINTS[(batch + i) % len(TRACE_POINTS)]
                  for i in range(6)]
        body = {"record": f"{prefix}-{batch:02d}", "shift": shift,
                "sampled_at": f"2026-12-10T22:{batch % 60:02d}:00+08:00",
                "x": 0, "y": 0, "w": 128, "h": 128,
                "coordinates": [{"x": x, "y": y} for x, y in coords]}
        started = monotonic()
        result = client.call(f"{ROOT}/usage", body, status=201)
        timing.append(monotonic() - started)
        assert result["record"] == f"{prefix}-{batch:02d}" and result["replayed"] is False
    return timing


def check_decision_evidence(order):
    for decision in order["resubmit"]:
        evidence = decision["evidence"]
        assert evidence["used_effective"]["action"] == "pass"
        assert evidence["current_state"]["action"] == "mask"
        assert evidence["mask_revision"] == evidence["approval_revision"]
        assert evidence["used_cut"] < evidence["mask_seq"]
        assert evidence["pass_intervals"] and evidence["approval_sha256"]
        # 每个决定都能独立对回采样时间、用过的切面和原批准范围。
        assert decision["sampled_at"] and decision["used_cut"] == evidence["used_cut"]
        assert evidence["window"] == order["window"]
    for decision in order["continue"]:
        evidence = decision["evidence"]
        assert evidence["used_effective"]["action"] == "mask"
        assert evidence["current_matches_approval"] is True
    for decision in order["unverified"]:
        assert decision["reason"] in {"not_passed", "mark_missing", "shift_missing",
                                      "recover_missing", "approval_missing",
                                      "mask_not_current", "approval_superseded"}


def run_case(client):
    pass_shift, mask_shift, recover_receipt = build_history(client)

    # 第一轮：迟到记录归属临时放行班次（原批准覆盖的放行区间）。
    started = monotonic()
    deliver_late_records(client, "pass-shift", "late")
    first_records = [f"late-{i:02d}" for i in range(BATCHES)]
    first = client.call(f"{ROOT}/traces", {
        "order": "trace-pass", "records": first_records,
        "note": "第一轮：临时放行班次追溯"}, status=201)
    elapsed_pass = monotonic() - started
    assert first["state"] == "ready"
    assert first["summary"]["resubmit"] >= len(PASS_POINTS)
    assert first["summary"]["continue"] >= len(MASK_POINTS)
    assert first["summary"]["unverified"] >= len(FACTORY_POINTS) + 1
    assert all(not item.get("withdrawn") for item in first["resubmit"])
    check_decision_evidence(first)
    resubmit_keys = {(d["x"], d["y"]) for d in first["resubmit"]}
    assert set(PASS_POINTS).issubset(resubmit_keys)
    # 重新送审的子单必须指向遮回那笔恢复批准。
    assert {d["approval_request"] for d in first["resubmit"]} == {"bench-recover"}
    assert recover_receipt["seq"] == first["resubmit"][0]["evidence"]["approval_seq"]

    # 第二轮：相同坐标、相同当前遮挡，只把迟到记录改挂后一班（遮回之后）。
    started = monotonic()
    deliver_late_records(client, "mask-shift", "later")
    second_records = [f"later-{i:02d}" for i in range(BATCHES)]
    second = client.call(f"{ROOT}/traces", {
        "order": "trace-mask", "records": second_records,
        "withdraw_order": "trace-pass", "note": "第二轮：后一班追溯并撤回前一轮子单"}, status=201)
    elapsed_mask = monotonic() - started
    # 后一班采样时坐标已遮回：放行点转入 continue，第一轮的 resubmit 子单全部撤回。
    assert {(d["x"], d["y"]) for d in second["continue"]} >= set(PASS_POINTS) | set(MASK_POINTS)
    assert second["summary"]["resubmit"] == 0 and not second["resubmit"]
    withdrawn_points = {(d["x"], d["y"]) for d in second["withdrawn"]}
    assert set(PASS_POINTS).issubset(withdrawn_points)
    assert {(w["x"], w["y"]) for w in second["withdrawals"]} == withdrawn_points
    assert all(item["state"] == "withdrawn" for item in second["withdrawn"])
    # 第一轮工单读回时保留原决定；撤回事实由第二轮工单承载，其他批准未被改动。
    first_reread = client.call(f"{ROOT}/traces/trace-pass")
    assert first_reread["summary"] == first["summary"]
    check_decision_evidence(first_reread)
    live = client.call(f"{ROOT}/window?x=10&y=10&w=5&h=9")
    assert live["points"][0]["source"] == "bench" and live["points"][0]["masked"] is True

    # 找不到实际引用的坐标留下待核记录，且待核原因可机读。
    reasons = {d["reason"] for d in second["unverified"]}
    assert "not_passed" in reasons and "mark_missing" in reasons

    # 后台刷段、压实并开新切面；原样重投迟到记录与追溯请求，仍找回原决定和证据。
    maintenance(client, "flush")
    maintenance(client, "compact")
    edit(client, live["device"]["revision"], "after-compact-edit",
         [{"x": 5, "y": 5, "plane": "factory", "action": "mask", "reason": "压实后新切面提交"}])
    replay_usage = client.call(f"{ROOT}/usage", {
        "record": "late-00", "shift": "pass-shift",
        "sampled_at": "2026-12-10T22:00:00+08:00", "x": 0, "y": 0, "w": 128, "h": 128,
        "coordinates": [{"x": x, "y": y} for x, y in
                        [TRACE_POINTS[i % len(TRACE_POINTS)] for i in range(6)]]}, status=200)
    assert replay_usage["replayed"] is True
    replay_trace = client.call(f"{ROOT}/traces", {
        "order": "trace-pass", "records": first_records,
        "note": "第一轮：临时放行班次追溯"}, status=200)
    assert replay_trace["replayed"] is True
    assert replay_trace["summary"] == first["summary"]
    check_decision_evidence(replay_trace)

    orders = client.call(f"{ROOT}/traces")["orders"]
    assert {item["order"] for item in orders} == {"trace-pass", "trace-mask"}
    assert client.call(f"{ROOT}/usage/later-01")["shift"] == "mask-shift"

    return {
        "batches": BATCHES, "window": "128x128",
        "first_round": first["summary"], "second_round": second["summary"],
        "withdrawn_sub_orders": len(second["withdrawn"]),
        "elapsed_seconds": {"pass_shift_round": round(elapsed_pass, 4),
                            "mask_shift_round": round(elapsed_mask, 4)},
        "budget_seconds": BUDGET_SECONDS,
        "within_budget": elapsed_pass <= BUDGET_SECONDS and elapsed_mask <= BUDGET_SECONDS,
    }


def main():
    parser = argparse.ArgumentParser(description="迟到记录追溯端到端复演")
    parser.add_argument("--root", type=Path, default=None, help="复用指定卷目录（默认临时隔离卷）")
    args = parser.parse_args()
    if args.root is None:
        with TemporaryDirectory(prefix="gridshade-retrace-") as scratch:
            with service(Path(scratch) / "volume") as (client, _):
                result = run_case(client)
    else:
        with service(args.root) as (client, _):
            result = run_case(client)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    assert result["within_budget"], result


if __name__ == "__main__":
    main()
