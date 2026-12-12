"""六个恢复验证场景的编排。

两个急停场景使用故障注入启动器在真实发布边界 SIGKILL；三个破坏场景直接在
卷文件上制造物理异常，再用原服务入口尝试开启。所有卷均为独立临时目录。
"""
import json
import os
from pathlib import Path

from . import disk_forensics as disk
from .dataset import DEVICE, edit
from .ledger import Ledger
from .service import expect_refused, service, wait_exit
from .traffic import (concurrent_writers_during, full_window,
                      register_and_fill, retry_stale_writers, wait_job)
from .verify import (multi_edit_atomicity, reconcile_ledger,
                     replay_idempotency, semantic_state)

CRASH_STAGE_TEXT = {
    "flush-before-manifest": "刷段：不可变段已落盘，清单项（catalog.json）替换前急停",
    "compact-after-manifest": "压实：清单项已原子替换并目录同步，发布完成后急停",
}


def _read_marker(volume):
    markers = sorted(Path(volume).glob("crash-*.json"))
    if not markers:
        return None
    return json.loads(markers[-1].read_text(encoding="utf-8"))


def _hash_tree(volume):
    return {name: meta["sha256"] for name, meta in disk.snapshot(volume)["files"].items()}


def _maintenance(client, kind):
    code, job = client.call("maintenance", {"kind": kind})
    assert code == 202, (kind, code, job)
    return job["id"]


# ---------------------------------------------------------------- flush 发布前

def scenario_flush_pre_publish(workdir):
    volume = workdir / "volume-flush"
    ledger_path = workdir / "client-receipts-flush.jsonl"
    ledger = Ledger(ledger_path)
    report = {"scenario": "flush-pre-publish", "classification": "发布前急停",
              "stage_description": CRASH_STAGE_TEXT["flush-before-manifest"]}
    try:
        with service(volume, fault="flush-before-manifest") as (client, process):
            dataset, revision = register_and_fill(client, ledger, phase_prefix="flush")
            pin_code, pin_body = client.call("pins", {})
            pin = pin_body["token"]
            old_snapshot = full_window(client, pin)

            def start_flush():
                return _maintenance(client, "flush")

            # 并发提交与刷段同时进行；只有赢家的那一笔可能在急停前落盘。
            concurrent, revision, _won_revision = concurrent_writers_during(
                client, ledger, revision, count=4, phase="flush", job_starter=start_flush)
            # 故障在维护线程的发布边界 SIGKILL；在途 HTTP 请求只会经历连接断开。
            code, stdout, stderr = wait_exit(process)
            report["process"] = {"returncode": code, "stderr_tail": stderr[-200:]}

        report["crash_marker"] = _read_marker(volume)
        report["evidence_at_halt"] = disk.snapshot(volume)
        report["concurrent"] = concurrent

        with service(volume) as (client, _):
            volume_status = client.call("volume")[1]
            report["recovery"] = volume_status["recovery"]
            report["volume_after_reopen"] = {
                "seq": volume_status["seq"], "checkpoint": volume_status["checkpoint"],
                "generation": volume_status["generation"], "runs": volume_status["runs"],
            }
            # 恢复后并发期各方凭原请求体核对：赢家幂等重投、失回复者查明生效与否、
            # 冲突方以最新修订串行重提。原请求体逐字节复用以保证摘要一致。
            uncertain = concurrent["won"] + concurrent.get("lost_reply", [])
            post_reopen = {}
            for serial in uncertain:
                request_body = concurrent["bodies"][serial]
                request = request_body["request"]
                code, reply = client.call(f"detectors/{DEVICE}/edits", request_body)
                if code == 200 and reply.get("replayed"):
                    post_reopen[request] = "durable-replayed"
                    if request not in ledger.by_request():
                        ledger.record(request=request, revision=reply["revision"], seq=reply["seq"],
                                      changes=reply["changes"], sha256=reply["sha256"],
                                      replayed=True, body=request_body,
                                      phase="flush/concurrent-durable-replayed")
                elif code == 409 and reply.get("code") == "request_reused":
                    code2, receipt = client.call(f"detectors/{DEVICE}/receipts/{request}")
                    assert code2 == 200, receipt
                    ledger.record(request=request, revision=receipt["revision"], seq=receipt["seq"],
                                  changes=receipt["changes"], sha256=receipt["sha256"],
                                  replayed=True, body=request_body,
                                  phase="flush/concurrent-durable-receipt-confirmed")
                    post_reopen[request] = "durable-receipt-confirmed"
                else:
                    assert code == 201, reply
                    ledger.record(request=request, revision=reply["revision"], seq=reply["seq"],
                                  changes=reply["changes"], sha256=reply["sha256"],
                                  replayed=False, body=request_body,
                                  phase="flush/concurrent-committed-after-reopen")
                    post_reopen[request] = "committed-after-reopen"
            report["post_reopen"] = post_reopen
            current_revision = client.call("detectors")[1]["devices"][0]["revision"]
            retry_stale_writers(client, ledger, current_revision, concurrent["stale"], phase="flush")
            report["ledger_reconcile"] = reconcile_ledger(client, ledger)
            report["replay"] = replay_idempotency(client, ledger)
            report["semantics"] = semantic_state(client, dataset, extra_masked=4)
            report["atomicity"] = multi_edit_atomicity(client, dataset, ledger, volume=volume)
            pin_code, pin_body = client.call(f"detectors/{DEVICE}/window?pin={pin}")
            report["old_pin_after_restart"] = {"http": pin_code, "code": pin_body.get("code")}
            report["old_snapshot_retained_in_segment"] = {
                "points_before_crash": len(old_snapshot["points"]),
                "seq_before_crash": old_snapshot["seq"],
            }
            report["seq_after_first_session"] = client.call("volume")[1]["seq"]
        report["evidence_after_reopen"] = disk.snapshot(volume)
        # 第二次重开：同一卷再次恢复，客户账本须再次逐笔对上且可见序号不变。
        with service(volume) as (client, _):
            second_status = client.call("volume")[1]
            report["second_recovery"] = second_status["recovery"]
            report["second_reconcile"] = reconcile_ledger(client, ledger)
            report["second_seq_matches"] = second_status["seq"] == report["seq_after_first_session"]
        # 发布前：清单检查点仍为初始值，已确认事务全部由日志重放得到。
        halt_catalog = report["evidence_at_halt"]["catalog"]
        checkpoint_before = halt_catalog["high"] if halt_catalog else 0
        expect_replay = report["volume_after_reopen"]["seq"] - checkpoint_before
        report["publication_boundary"] = {
            "checkpoint_at_halt": checkpoint_before,
            "unreferenced_segments_at_halt": [
                seg["name"] for seg in report["evidence_at_halt"]["segments"]
                if seg["name"] not in {ref["name"] for ref in (halt_catalog or {}).get("runs", [])}
            ],
            "replayed_from_journal": expect_replay,
        }
        report["verdict"] = _verdict(report, expect_trim=0, expect_replay=expect_replay)
    finally:
        ledger.close()
    return report


def _verdict(report, *, expect_trim, expect_replay):
    marker_stage = (report.get("crash_marker") or {}).get("stage")
    expected_stage = report["scenario"].replace(
        "flush-pre-publish", "flush-before-manifest").replace(
        "compact-published", "compact-after-manifest")
    checks = {
        "process_killed": report.get("process", {}).get("returncode", 0) and report["process"]["returncode"] < 0,
        "marker_stage_matches": marker_stage == expected_stage,
        "recovery_trim": report["recovery"]["trimmed_bytes"] == expect_trim,
        "recovery_replayed": report["recovery"]["replayed"] == expect_replay,
        "ledger_ok": report["ledger_reconcile"]["ok"],
        "second_recovery_ledger_ok": report["second_reconcile"]["ok"],
        "second_recovery_stable": report["second_seq_matches"],
        "replay_ok": report["replay"]["ok"],
        "semantics_ok": report["semantics"]["ok"],
        "multi_edit_atomic": report["atomicity"]["ok"],
    }
    return {"allow_reopen": all(checks.values()), "checks": checks}


# ------------------------------------------------------------- compact 发布后

def scenario_compact_published(workdir):
    volume = workdir / "volume-compact"
    ledger = Ledger(workdir / "client-receipts-compact.jsonl")
    report = {"scenario": "compact-published", "classification": "发布后急停",
              "stage_description": CRASH_STAGE_TEXT["compact-after-manifest"]}
    try:
        with service(volume, fault="compact-after-manifest") as (client, process):
            dataset, revision = register_and_fill(client, ledger, phase_prefix="compact")
            flush_job = _maintenance(client, "flush")
            assert wait_job(client, flush_job)["state"] == "done"
            pin_code, pin_body = client.call("pins", {})
            pin = pin_body["token"]
            pinned_snapshot = full_window(client, pin)
            live_before = full_window(client)
            checkpoint_before = client.call("volume")[1]["checkpoint"]
            # 压实前固化帧证据：此刻全部已确认事务仍以完整 WAL 帧/刷段段存在，
            # 压实回收旧版本行之后只能凭这份证据核对整笔完整性。
            pre_compact_frames = disk.materialized_rows(volume)

            # 压实期间并发写入下一代日志；只有赢家一笔可能在急停前落盘。
            def start_compact():
                return _maintenance(client, "compact")

            concurrent, revision, _won_revision = concurrent_writers_during(
                client, ledger, revision, count=4, phase="compact", job_starter=start_compact)
            code, stdout, stderr = wait_exit(process)
            report["process"] = {"returncode": code, "stderr_tail": stderr[-200:]}

        report["crash_marker"] = _read_marker(volume)
        report["evidence_at_halt"] = disk.snapshot(volume)
        report["pre_crash_pinned_points"] = len(pinned_snapshot["points"])
        report["pre_crash_live_points"] = len(live_before["points"])
        report["concurrent"] = concurrent

        with service(volume) as (client, _):
            volume_status = client.call("volume")[1]
            report["recovery"] = volume_status["recovery"]
            report["volume_after_reopen"] = {
                "seq": volume_status["seq"], "checkpoint": volume_status["checkpoint"],
                "generation": volume_status["generation"], "runs": volume_status["runs"],
            }
            uncertain = concurrent["won"] + concurrent.get("lost_reply", [])
            post_reopen = {}
            for serial in uncertain:
                request_body = concurrent["bodies"][serial]
                request = request_body["request"]
                code, reply = client.call(f"detectors/{DEVICE}/edits", request_body)
                if code == 200 and reply.get("replayed"):
                    post_reopen[request] = "durable-replayed"
                    if request not in ledger.by_request():
                        ledger.record(request=request, revision=reply["revision"], seq=reply["seq"],
                                      changes=reply["changes"], sha256=reply["sha256"],
                                      replayed=True, body=request_body,
                                      phase="compact/concurrent-durable-replayed")
                elif code == 409 and reply.get("code") == "request_reused":
                    code2, receipt = client.call(f"detectors/{DEVICE}/receipts/{request}")
                    assert code2 == 200, receipt
                    ledger.record(request=request, revision=receipt["revision"], seq=receipt["seq"],
                                  changes=receipt["changes"], sha256=receipt["sha256"],
                                  replayed=True, body=request_body,
                                  phase="compact/concurrent-durable-receipt-confirmed")
                    post_reopen[request] = "durable-receipt-confirmed"
                else:
                    assert code == 201, reply
                    ledger.record(request=request, revision=reply["revision"], seq=reply["seq"],
                                  changes=reply["changes"], sha256=reply["sha256"],
                                  replayed=False, body=request_body,
                                  phase="compact/concurrent-committed-after-reopen")
                    post_reopen[request] = "committed-after-reopen"
            report["post_reopen"] = post_reopen
            current_revision = client.call("detectors")[1]["devices"][0]["revision"]
            retry_stale_writers(client, ledger, current_revision, concurrent["stale"], phase="compact")
            report["ledger_reconcile"] = reconcile_ledger(client, ledger)
            report["replay"] = replay_idempotency(client, ledger)
            report["semantics"] = semantic_state(client, dataset, extra_masked=4)
            # 压实前帧证据覆盖前 37 笔；急停后新增的并发/重提事务用当前卷上的
            # WAL 帧补齐，两份证据按序号合并后覆盖账本全部请求。
            post_rows = disk.materialized_rows(volume)
            merged_frames = {**post_rows, **pre_compact_frames}
            report["atomicity"] = multi_edit_atomicity(
                client, dataset, ledger, volume=volume, frame_evidence=merged_frames)
            pin_code, pin_body = client.call(f"detectors/{DEVICE}/window?pin={pin}")
            report["old_pin_after_restart"] = {"http": pin_code, "code": pin_body.get("code")}
            report["segment_rows_at_halt"] = [
                {"name": seg["name"], "size": seg["size"]} for seg in report["evidence_at_halt"]["segments"]
            ]
            report["seq_after_first_session"] = client.call("volume")[1]["seq"]
        report["evidence_after_reopen"] = disk.snapshot(volume)
        # 第二次重开：发布后急停的卷同样要能再次恢复，账本逐笔对上、序号不变。
        with service(volume) as (client, _):
            second_status = client.call("volume")[1]
            report["second_recovery"] = second_status["recovery"]
            report["second_reconcile"] = reconcile_ledger(client, ledger)
            report["second_seq_matches"] = second_status["seq"] == report["seq_after_first_session"]
        # 发布后：清单项已原子替换，段引用切换为压实结果，重放只覆盖清单项之后的日志。
        halt_catalog = report["evidence_at_halt"]["catalog"]
        checkpoint_at_halt = halt_catalog["high"]
        expect_replay = report["volume_after_reopen"]["seq"] - checkpoint_at_halt
        report["publication_boundary"] = {
            "checkpoint_before": checkpoint_before,
            "checkpoint_at_halt": checkpoint_at_halt,
            "catalog_runs_at_halt": [ref["name"] for ref in halt_catalog["runs"]],
            "replayed_from_journal": expect_replay,
        }
        report["verdict"] = _verdict(report, expect_trim=0, expect_replay=expect_replay)
    finally:
        ledger.close()
    return report


# 构建一个完整合法帧的原始字节，用于半帧场景（帧头声明的载荷比实际长）。
def _frame_bytes(rows):
    from gridshade.frames import pack
    return pack(rows)


def _make_tail_rows(seq):
    from gridshade.rows import Row
    from gridshade.keys import point_key
    return [Row(point_key(DEVICE, 7, 7, "bench"), seq,
                {"action": "pass", "reason": "不会到达的半帧事务", "revision": 999})]


# ----------------------------------------------------------------- 末帧写一半

def scenario_torn_tail(workdir):
    volume = workdir / "volume-torn"
    ledger = Ledger(workdir / "client-receipts-torn.jsonl")
    report = {"scenario": "torn-tail", "classification": "允许恢复（裁掉末端短帧）"}
    try:
        with service(volume) as (client, process):
            dataset, revision = register_and_fill(client, ledger, phase_prefix="torn")
            # 进程内固定切面：固定后再刷段、再写入，固定读必须保持同一序号与内容。
            pin_code, pin_body = client.call("pins", {})
            assert pin_code == 201, pin_body
            pin_token = pin_body["token"]
            pinned_before = full_window(client, pin_token)
            flush_job = _maintenance(client, "flush")
            wait_job(client, flush_job)
            pinned_after_flush = full_window(client, pin_token)
            for serial in range(2):
                request_body = {"request": f"torn-pin-probe-{serial}",
                                "expected": revision + serial,
                                "edits": [edit(4 + serial, dataset.height - 1, "bench", "mask",
                                               f"固定切面探针 {serial}")]}
                code, body = client.call(f"detectors/{DEVICE}/edits", request_body)
                assert code == 201, body
                ledger.record(request=request_body["request"], revision=body["revision"],
                              seq=body["seq"], changes=body["changes"], sha256=body["sha256"],
                              replayed=False, body=request_body, phase="torn/pin-probe")
            pinned_after_writes = full_window(client, pin_token)
            live = full_window(client)
            report["in_process_pin"] = {
                "stable_through_flush": pinned_after_flush == pinned_before,
                "stable_through_writes": pinned_after_writes == pinned_before,
                "pinned_seq": pinned_before["seq"], "live_seq": live["seq"],
                "live_advanced": live["seq"] > pinned_before["seq"],
            }
            status = client.call("volume")[1]
            tail_seq = status["seq"] + 1
            frame = _frame_bytes(_make_tail_rows(tail_seq))
            # 只写入帧头加半截载荷，模拟最后一帧写了一半。
            partial = frame[: len(frame) // 2]
            newest = sorted(volume.glob("journal-*.wal"))[-1]
            with newest.open("ab") as stream:
                stream.write(partial)
                stream.flush()
                os.fsync(stream.fileno())
            report["partial_frame"] = {"journal": newest.name, "written_bytes": len(partial),
                                       "full_frame_bytes": len(frame), "would_be_seq": tail_seq,
                                       "request": "torn-half-frame"}
            process.terminate()
            process.communicate(timeout=8)

        report["evidence_at_halt"] = disk.snapshot(volume)
        before = _hash_tree(volume)

        with service(volume) as (client, process):
            status = client.call("volume")[1]
            report["first_recovery"] = status["recovery"]
            report["ledger_reconcile"] = reconcile_ledger(
                client, ledger, expect_missing=("torn-half-frame",))
            report["replay"] = replay_idempotency(client, ledger)
            # 固定切面探针在两个原本无标记坐标上落库，终态遮点数 +2。
            report["semantics"] = semantic_state(client, dataset, extra_masked=2)
            report["atomicity"] = multi_edit_atomicity(client, dataset, ledger, volume=volume)
            missing_code, missing_body = client.call(
                f"detectors/{DEVICE}/receipts/torn-half-frame")
            report["half_transaction_absent"] = {"http": missing_code, "code": missing_body.get("code")}

        with service(volume) as (client, _):
            status = client.call("volume")[1]
            report["second_recovery"] = status["recovery"]
            # 第二次恢复同样用客户账本逐笔核对，半帧事务仍须查无此据。
            report["second_reconcile"] = reconcile_ledger(
                client, ledger, expect_missing=("torn-half-frame",))
        report["evidence_after_reopen"] = disk.snapshot(volume)
        after = _hash_tree(volume)
        report["evidence_preservation"] = {
            "files_before": sorted(before), "files_after": sorted(after),
            "trimmed_once": report["first_recovery"]["trimmed_bytes"] == len(partial)
            and report["second_recovery"]["trimmed_bytes"] == 0,
        }
        checks = {
            "half_transaction_absent": report["half_transaction_absent"]["http"] == 404,
            "trimmed_first_only": report["evidence_preservation"]["trimmed_once"],
            "ledger_ok": report["ledger_reconcile"]["ok"],
            "replay_ok": report["replay"]["ok"],
            "semantics_ok": report["semantics"]["ok"],
            "multi_edit_atomic": report["atomicity"]["ok"],
            "pin_stable_in_process": all(report["in_process_pin"].values()),
            "second_recovery_ledger_ok": report["second_reconcile"]["ok"],
            # 检查点之后只有两笔已确认的固定切面探针；首次开启重放 2 笔并裁掉半帧，
            # 再次开启时半帧已被物理裁除、无短帧可修（trimmed_bytes=0），
            # 但探针仍位于检查点之后的日志里，须再次重放得到同一可见结果。
            "replay_stable_across_reopens": (
                report["first_recovery"]["replayed"] == 2
                and report["second_recovery"]["replayed"] == 2
                and report["first_recovery"]["trimmed_bytes"] == report["partial_frame"]["written_bytes"]
                and report["second_recovery"]["trimmed_bytes"] == 0),
        }
        report["verdict"] = {"allow_reopen": all(checks.values()), "checks": checks}
    finally:
        ledger.close()
    return report


# ----------------------------------------------------- 调换两笔完整记录 / 破坏

def _refused_case(volume, ledger_setup, mutate, expected_message_fragment):
    report = {}
    with service(volume) as (client, process):
        dataset, revision = ledger_setup(client)
        flush_job = _maintenance(client, "flush")
        wait_job(client, flush_job)
        # 检查点之后再写两笔，保证最新一代日志里有至少两个完整帧。
        for serial in range(2):
            code, body = client.call(
                f"detectors/{DEVICE}/edits",
                {"request": f"refuse-tail-{serial}", "expected": revision + serial,
                 "edits": [edit(30 + serial, 50, "bench", "mask", f"破坏前完整事务 {serial}")]})
            assert code == 201, body
        process.terminate()
        process.communicate(timeout=8)
    # 先施加我方蓄意破坏，再固化“破坏后、拒绝开启前”的基线；
    # 要验证的是服务拒绝时不得自动修复或抹去任何卷上证据。
    mutation_report = mutate(volume)
    before = _hash_tree(volume)
    refused = expect_refused(volume)
    after = _hash_tree(volume)
    report["mutation"] = mutation_report
    report["refused_open"] = {
        "returncode": refused["returncode"],
        "message": refused["stderr"],
        "message_fragment_ok": expected_message_fragment in refused["stderr"],
    }
    report["evidence_untouched"] = {
        "identical_hashes": before == after,
        "before": before, "after": after,
    }
    checks = {
        "open_refused": refused["returncode"] == 2 and report["refused_open"]["message_fragment_ok"],
        "evidence_untouched": before == after,
    }
    report["verdict"] = {"must_refuse": all(checks.values()), "checks": checks}
    return report, dataset


def scenario_swapped_frames(workdir):
    volume = workdir / "volume-swap"
    ledger = Ledger(workdir / "client-receipts-swap.jsonl")

    def setup(client):
        dataset, revision = register_and_fill(client, ledger, phase_prefix="swap")
        return dataset, revision

    def mutate(volume):
        newest = sorted(volume.glob("journal-*.wal"))[-1]
        parsed = disk.parse_journal(newest)
        complete = [frame for frame in parsed["frames"] if frame["kind"] == "complete"]
        a, b = complete[-2], complete[-1]
        raw = newest.read_bytes()
        span_a = raw[a["start"]:a["start"] + a["bytes"]]
        span_b = raw[b["start"]:b["start"] + b["bytes"]]
        # 帧长可变：按帧重排整份日志，除两笔记录位置外不改动任何字节。
        rebuilt = (
            raw[:a["start"]] + span_b
            + raw[a["start"] + a["bytes"]:b["start"]] + span_a
            + raw[b["start"] + b["bytes"]:]
        )
        newest.write_bytes(rebuilt)
        return {"journal": newest.name, "swapped_frames": [
            {"start": a["start"], "seq": a["seq"], "bytes": a["bytes"]},
            {"start": b["start"], "seq": b["seq"], "bytes": b["bytes"]}],
            "rebuilt_size": len(rebuilt), "original_size": len(raw)}

    try:
        report, _ = _refused_case(volume, setup, mutate, "事务序号不连续")
        report["scenario"] = "swapped-frames"
        report["classification"] = "必须拒绝开启（完整事务被调换）"
        return report
    finally:
        ledger.close()


def scenario_corrupt_frame(workdir):
    volume = workdir / "volume-corrupt"
    ledger = Ledger(workdir / "client-receipts-corrupt.jsonl")

    def setup(client):
        dataset, revision = register_and_fill(client, ledger, phase_prefix="corrupt")
        return dataset, revision

    def mutate(volume):
        newest = sorted(volume.glob("journal-*.wal"))[-1]
        parsed = disk.parse_journal(newest)
        target = next(frame for frame in reversed(parsed["frames"]) if frame["kind"] == "complete")
        raw = bytearray(newest.read_bytes())
        # 翻转载荷中部一个字节，帧头长度不变而 CRC 必然不符。
        payload_offset = target["start"] + 12 + target["bytes"] // 2
        original = raw[payload_offset]
        raw[payload_offset] = original ^ 0xFF
        newest.write_bytes(bytes(raw))
        return {"journal": newest.name, "frame_start": target["start"], "seq": target["seq"],
                "byte_offset": payload_offset, "original": original, "flipped": raw[payload_offset]}

    try:
        report, _ = _refused_case(volume, setup, mutate, "校验失败")
        report["scenario"] = "corrupt-frame"
        report["classification"] = "必须拒绝开启（完整事务校验被破坏）"
        return report
    finally:
        ledger.close()


def scenario_corrupt_segment(workdir):
    volume = workdir / "volume-segcorrupt"
    ledger = Ledger(workdir / "client-receipts-segcorrupt.jsonl")

    def setup(client):
        dataset, revision = register_and_fill(client, ledger, phase_prefix="segcorrupt")
        return dataset, revision

    def mutate(volume):
        catalog = disk.read_catalog(volume)
        ref = catalog["runs"][0]
        path = volume / ref["name"]
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        path.write_bytes(bytes(raw))
        return {"segment": ref["name"], "catalog_sha256": ref["sha256"], "size": len(raw)}

    try:
        report, _ = _refused_case(volume, setup, mutate, "不可变段无效")
        report["scenario"] = "corrupt-segment"
        report["classification"] = "必须拒绝开启（已发布段摘要不符）"
        return report
    finally:
        ledger.close()


SCENARIOS = {
    "flush-pre-publish": scenario_flush_pre_publish,
    "compact-published": scenario_compact_published,
    "torn-tail": scenario_torn_tail,
    "swapped-frames": scenario_swapped_frames,
    "corrupt-frame": scenario_corrupt_frame,
    "corrupt-segment": scenario_corrupt_segment,
}
