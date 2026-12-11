"""Run bounded examples against the actual local HTTP service and volume."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .client import service, spawn

DETECTOR = "ridge-chip"
ROOT = f"detectors/{DETECTOR}"


def point(x=2, y=1, plane="factory", action="mask", reason="晶格亮点"):
    return {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}


def register(client, width=40, height=36):
    return client.call("detectors", {"device": DETECTOR, "label": "棱片探测器", "width": width, "height": height}, status=201)


def change(client, revision, request, *edits, status=201):
    return client.call(f"{ROOT}/edits", {"request": request, "expected": revision, "edits": list(edits)}, status=status)


def window(client, query="", status=200):
    return client.call(f"{ROOT}/window{query}", status=status)


def pin(client):
    return client.call("pins", {}, status=201)["token"]


def panel_batches(client, device, revision, edits, prefix):
    """Seed bench state through the ordinary 128-point entry, one batch at a time."""
    for start in range(0, len(edits), 128):
        batch = client.call(f"detectors/{device}/edits",
                            {"request": f"{prefix}-{start}", "expected": revision, "edits": edits[start:start + 128]},
                            status=201)
        revision = batch["revision"]
    return revision


def bench_digest(client, device, x, y, w, h):
    return client.call(f"detectors/{device}/window?x={x}&y={y}&w={w}&h={h}")


def bench_marks(rows, columns=64, action="mask", reason="台架复测"):
    return [{"x": column, "y": row, "plane": "bench", "action": action, "reason": reason}
            for row in range(rows) for column in range(columns)]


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


def live_examples(client, case):
    registered = register(client)
    if case == "register":
        assert client.call("detectors")["devices"][0]["width"] == 40
        assert client.call("detectors", registered, status=409)["code"] == "device_exists"
        return registered
    if case == "oversize":
        edits = [point(i % 40, i // 40) for i in range(129)]
        refused = change(client, 0, "entire", *edits, status=400)
        for i in range(2):
            change(client, i, f"slice-{i}", *edits[i * 128:(i + 1) * 128])
            assert window(client)["counts"]["masked"] == min(129, (i + 1) * 128)
        return {"large": refused["code"], "partial": 128, "final": 129}
    first = change(client, 0, "first", point(), point(3, 1))
    if case == "receipt":
        replay = change(client, 0, "first", point(3, 1), point(), status=200)
        assert replay["seq"] == first["seq"] and replay["replayed"]
        assert change(client, 0, "first", point(), status=409)["code"] == "request_reused"
        assert client.call(f"{ROOT}/receipts/first")["sha256"] == first["sha256"]
        return {"first": first["seq"], "retry": replay["seq"], "replay": replay["replayed"]}
    if case == "conflict":
        with ThreadPoolExecutor(max_workers=2) as threads:
            def writer(request, x):
                body = {"request": request, "expected": 1, "edits": [point(x, 2)]}
                try:
                    return client.call(f"{ROOT}/edits", body, status=201)["revision"]
                except AssertionError as exc:
                    result = exc.args[0]
                    assert result[2] == 409 and result[3]["code"] == "stale_revision", result
                    return 409
            a = threads.submit(writer, "left", 4)
            b = threads.submit(writer, "right", 5)
            outcomes = sorted([a.result(), b.result()])
        assert outcomes == [2, 409] and window(client)["counts"]["masked"] == 3
        change(client, 2, "aba-set", point(6, 2))
        change(client, 3, "aba-remove", point(6, 2, action="remove"))
        aba = change(client, 2, "aba-stale", point(6, 2), status=409)
        assert aba["code"] == "stale_revision"
        return {"parallel": outcomes, "aba": aba["code"], "masked": 3}
    handle = pin(client)
    change(client, 1, "override", point(plane="bench", action="pass", reason="台架复测合格"),
           point(3, 1, plane="bench", reason="台架观察"))
    old = window(client, f"?pin={handle}")
    overridden = window(client)
    if case == "overlay":
        assert overridden["counts"] == {"masked": 1, "explicit_pass": 1, "unmarked": 1438}
        assert old["counts"]["masked"] == 2 and old["points"][1]["source"] == "factory"
        assert overridden["points"][1]["source"] == "bench" and overridden["points"][1]["masked"]
        return {"old": old["points"], "new": overridden["points"]}
    change(client, 2, "uncover", point(plane="bench", action="remove"))
    if case == "withdraw":
        exposed = window(client)["points"][0]
        assert overridden["points"][0]["masked"] is False and exposed["source"] == "factory" and exposed["masked"] is True
        return {"while_overridden": overridden["points"][0], "after_removal": exposed}
    if case == "window":
        left = window(client, f"?x=2&y=1&w=1&h=1&pin={handle}")
        right = window(client, f"?x=3&y=1&w=1&h=1&pin={handle}")
        assert left["points"][0]["x"] == 2 and right["points"][0]["x"] == 3
        assert window(client, "?x=40", status=400)["code"] == "invalid_input"
        assert left["seq"] == right["seq"]
        return {"left": left["points"][0], "right": right["points"][0], "full_counts": old["counts"]}
    if case == "pin":
        assert old["device"]["revision"] == 1 and window(client)["device"]["revision"] == 3
        tokens = [pin(client) for _ in range(31)]
        assert client.call("pins", {}, status=409)["code"] == "pin_limit"
        for token in [handle, *tokens]:
            client.call(f"pins/{token}", method="DELETE")
        assert window(client, f"?pin={handle}", status=404)["code"] == "pin_missing"
        return {"old": old["seq"], "live": window(client)["seq"], "released": 32}
    flushed = maintenance(client, "flush")
    assert flushed["result"]["checkpoint"] == window(client)["seq"]
    assert window(client, f"?pin={handle}") == old
    if case == "flush":
        return {"publication": flushed, "volume": client.call("volume")}
    change(client, 3, "erase", point(3, 1, plane="bench", action="remove"))
    maintenance(client, "flush")
    with ThreadPoolExecutor(max_workers=1) as threads:
        task = threads.submit(maintenance, client, "compact")
        assert window(client, f"?pin={handle}") == old
        concurrent = change(client, 4, "mid-run", point(5, 3))
        first_pass = task.result()
    client.call(f"pins/{handle}", method="DELETE")
    second_pass = maintenance(client, "compact")
    assert second_pass["result"]["removed_rows"] > 0
    assert window(client)["points"][-1]["x"] == 5
    return {"pinned": first_pass, "released": second_pass, "concurrent_seq": concurrent["seq"]}


def recovered(volume, case):
    with service(volume) as (client, process):
        register(client)
        change(client, 0, "persisted", point(), point(3, 1))
        maintenance(client, "flush")
        handle = pin(client)
        tail = change(client, 1, "tail", point(plane="bench", action="pass", reason="短次曝光复核"))
        expected = window(client)
        if case == "lease":
            with spawn(volume) as other:
                output, error = other.communicate(timeout=5)
                assert not output and "占用" in error and other.returncode == 2
            assert window(client) == expected
            return {"competing_open": "refused", "owner_seq": expected["seq"]}
        process.kill()
        process.wait(timeout=5)
    newest = sorted(volume.glob("journal-*.wal"))[-1]
    if case == "torn-tail":
        with newest.open("ab") as stream:
            stream.write(b"GSW1\x00\x00\x00\x08\x00\x00\x00\x00[{")
    if case == "damaged":
        data = newest.read_bytes()
        newest.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with spawn(volume) as rejected:
            output, error = rejected.communicate(timeout=5)
            assert not output and "校验失败" in error and rejected.returncode == 2
        return {"damaged": "refused", "preserved_bytes": newest.stat().st_size}
    timings = []
    for attempt in range(2):
        with service(volume) as (client, _):
            status = client.call("volume")
            assert window(client) == expected and status["recovery"]["replayed"] == 1
            assert client.call(f"{ROOT}/receipts/tail")["seq"] == tail["seq"]
            assert window(client, f"?pin={handle}", status=404)["code"] == "pin_missing"
            trimmed = 14 if case == "torn-tail" and attempt == 0 else 0
            assert status["recovery"]["trimmed_bytes"] == trimmed, status
            timings.append(status["recovery"])
    return {"seq": tail["seq"], "recoveries": timings, "prior_pin": "missing"}


def reopened_swap(volume):
    """Confirm a whole-window swap, kill the process, and read the same window back."""
    device = "panel-nine"
    root = f"detectors/{device}"
    with service(volume) as (client, process):
        client.call("detectors", {"device": device, "label": "九宫格面板", "width": 512, "height": 512}, status=201)
        revision = panel_batches(client, device, 0,
                                 bench_marks(8) + [{"x": 64, "y": 64, "plane": "bench", "action": "mask",
                                                    "reason": "右下方格外旧点"}], "seed")
        revision = panel_batches(client, device, revision,
                                 [{"x": column, "y": row, "plane": "factory", "action": "mask", "reason": "出厂暗点"}
                                  for row in range(8) for column in range(0, 64, 8)], "factory")
        before = bench_digest(client, device, 0, 0, 64, 64)
        maya = bench_marks(9) + [{"x": column, "y": 9, "plane": "bench", "action": "mask", "reason": "台架复测"}
                                 for column in range(600 - 576)]
        maya = maya[:600]
        maya[0] = {"x": 0, "y": 0, "plane": "bench", "action": "pass", "reason": "台架复测放行"}
        started = monotonic()
        receipt = client.call(f"{root}/swap", {
            "request": "maya", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64, "marks": maya,
        }, status=201)
        confirmed = client.call(f"{root}/receipts/maya")
        elapsed_ms = (monotonic() - started) * 1000
        assert confirmed["seq"] == receipt["seq"] and confirmed["bench_digest"] == receipt["bench_digest"]
        assert elapsed_ms <= 2000, elapsed_ms
        expected = bench_digest(client, device, 0, 0, 64, 64)
        assert expected["bench_digest"] == receipt["bench_digest"]
        outside = client.call(f"{root}/window?x=64&y=64&w=1&h=1")["points"]
        assert outside and outside[0]["source"] == "bench"
        process.kill()
        process.wait(timeout=5)
    with service(volume) as (client, _):
        status = client.call("volume")
        restored = bench_digest(client, device, 0, 0, 64, 64)
        stored = client.call(f"{root}/receipts/maya")
        assert status["recovery"]["replayed"] >= 1, status
        assert restored["points"] == expected["points"] and restored["counts"] == expected["counts"]
        assert stored["bench_digest"] == receipt["bench_digest"] and stored["cleared"] == receipt["cleared"]
        assert client.call(f"{root}/window?x=64&y=64&w=1&h=1")["points"] == outside
    return {"seq": receipt["seq"], "cleared": receipt["cleared"], "written": receipt["written"],
            "confirm_ms": round(elapsed_ms, 2), "replayed": status["recovery"]["replayed"],
            "window": "unchanged after kill"}


def swap_examples(client, case):
    """A 64×64 retest window over a 512-start-mark bench, replaced as one face."""
    device = "panel-nine"
    root = f"detectors/{device}"
    client.call("detectors", {"device": device, "label": "九宫格面板", "width": 512, "height": 512}, status=201)
    old = bench_marks(8, reason="旧台架复测")                       # 512 marks, rows 0..7
    old += [{"x": column, "y": 8, "plane": "bench", "action": "mask", "reason": "旧台架复测"}
            for column in range(64)]                                 # row 8, 64 marks at x=0..63
    old += [{"x": 64, "y": 64, "plane": "bench", "action": "mask", "reason": "右下方格外旧点"}]
    factory = [{"x": column, "y": row, "plane": "factory", "action": "mask", "reason": "出厂暗点"}
               for row in range(9) for column in range(0, 64, 8)]
    revision = panel_batches(client, device, 0, old, "seed")
    revision = panel_batches(client, device, revision, factory, "factory")
    revision = panel_batches(client, device, revision,
                             [{"x": 0, "y": 0, "plane": "bench", "action": "pass", "reason": "台架临时放行"}],
                             "grant")
    assert revision == 7
    before = bench_digest(client, device, 0, 0, 64, 64)
    outside = client.call(f"{root}/window?x=64&y=64&w=1&h=1")["points"]
    assert outside and outside[0]["source"] == "bench"

    maya = bench_marks(9, reason="复测保留")                        # rows 0..8, 576 marks
    maya += [{"x": column, "y": 9, "plane": "bench", "action": "mask", "reason": "复测保留"}
             for column in range(24)]                              # row 9, 24 marks → 600
    # The retest record revokes the bench pass at (0, 0), drops two old masked
    # points, and adds three fresh points at row 16 so the record stays at 600.
    maya = [mark for mark in maya if (mark["x"], mark["y"]) not in {(0, 0), (6, 3), (7, 4)}]
    maya += [{"x": column, "y": 16, "plane": "bench", "action": "mask", "reason": "复测保留"}
             for column in (40, 41, 42)]
    listed = {(mark["x"], mark["y"]) for mark in maya}
    old_bench = {(point["x"], point["y"]) for point in before["points"] if "bench" in point["layers"]}
    expected_cleared = len(old_bench - listed)
    if case == "swap":
        assert len(maya) == 600 and expected_cleared == 3
        result = client.call(f"{root}/swap", {
            "request": "maya", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64, "marks": maya,
        }, status=201)
        assert result["cleared"] == expected_cleared and result["written"] == 600
        after = bench_digest(client, device, 0, 0, 64, 64)
        assert after["seq"] == before["seq"] + 1, "old and new window must not mix cuts"
        assert after["bench_digest"] == result["bench_digest"]
        bench_now = {(point["x"], point["y"]) for point in after["points"] if "bench" in point["layers"]}
        assert bench_now == listed
        revealed = next(point for point in after["points"] if (point["x"], point["y"]) == (0, 0))
        assert revealed["source"] == "factory" and revealed["masked"], "revoked bench pass must expose the factory mask"
        # 600 bench masks + one factory point revealed under the revoked pass;
        # the other factory marks sit under surviving bench masks.
        assert after["counts"] == {"masked": 601, "explicit_pass": 0, "unmarked": 64 * 64 - 601}
        replay = client.call(f"{root}/swap", {
            "request": "maya", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64,
            "marks": list(reversed(maya)),
        }, status=200)
        assert replay["replayed"] and replay["seq"] == result["seq"]
        stale = client.call(f"{root}/swap", {
            "request": "maya-2", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64, "marks": maya[:1],
        }, status=409)
        assert stale["code"] == "window_changed"
        assert bench_digest(client, device, 64, 64, 1, 1)["points"] == outside, "outside marks keep working"
        receipt = client.call(f"{root}/receipts/maya")
        assert receipt["kind"] == "swap" and receipt["cleared"] == expected_cleared
        return {"cleared": expected_cleared, "written": 600, "counts": after["counts"],
                "revealed": revealed["layers"]["factory"]["reason"], "stale": stale["code"],
                "seq_before": before["seq"], "seq_after": after["seq"]}
    if case == "swap-empty":
        result = client.call(f"{root}/swap", {
            "request": "empty", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64, "marks": [],
        }, status=201)
        assert result["cleared"] == len(old_bench) and result["written"] == 0
        after = bench_digest(client, device, 0, 0, 64, 64)
        assert not [point for point in after["points"] if "bench" in point["layers"]]
        assert all(point["source"] == "factory" for point in after["points"])
        assert len(after["points"]) == 72 and after["counts"]["masked"] == 72, "factory masks stay in the window"
        assert bench_digest(client, device, 64, 64, 1, 1)["points"] == outside, "outside marks keep working"
        return {"cleared": result["cleared"], "factory_masked": after["counts"]["masked"], "outside": "bench"}
    if case == "swap-conflict":
        with ThreadPoolExecutor(max_workers=1) as threads:
            task = threads.submit(client.call, f"{root}/swap", {
                "request": "raced", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64, "marks": maya,
            }, status=201)
            try:
                touched = (None, client.call(f"{root}/edits", {
                    "request": "touch", "expected": before["device"]["revision"],
                    "edits": [{"x": 3, "y": 3, "plane": "bench", "action": "remove", "reason": None}],
                }, status=201))
            except AssertionError as exc:
                touched = exc.args[0]
            try:
                raced = task.result()
            except AssertionError as exc:
                raced = exc.args[0]
        if isinstance(raced, tuple):
            assert touched[0] is None and touched[1] is not None or touched[2] == 201, "the edit won, so the swap must lose"
            assert raced[2] == 409 and raced[3]["code"] == "window_changed", raced
            after = bench_digest(client, device, 0, 0, 64, 64)
            assert after["bench_digest"] != before["bench_digest"]
            assert client.call(f"{root}/receipts/raced", status=404)["code"] == "receipt_missing"
            return {"swap": "refused", "window": "untouched by swap", "receipt": "missing"}
        after = bench_digest(client, device, 0, 0, 64, 64)
        assert after["bench_digest"] == raced["bench_digest"], "the swap won and the edit saw its base change"
        assert client.call(f"{root}/receipts/touch", status=404)["code"] == "receipt_missing"
        return {"swap": "confirmed", "edit": "stale"}
    if case == "swap-writer":
        # A separate client, holding a stale revision, edits a point inside the
        # window: the swap must not land, and the inner edit must not silently
        # vanish. Later reads see the edit's mark and no swap receipt.
        def editor():
            try:
                return client.call(f"{root}/edits", {
                    "request": "inner", "expected": before["device"]["revision"],
                    "edits": [{"x": 12, "y": 12, "plane": "bench", "action": "mask", "reason": "窗内追加"}],
                }, status=201)
            except AssertionError as exc:
                return exc.args[0]
        with ThreadPoolExecutor(max_workers=2) as threads:
            early = threads.submit(editor)
            late = threads.submit(client.call, f"{root}/swap", {
                "request": "inner-swap", "base": before["bench_digest"], "x": 0, "y": 0, "w": 64, "h": 64,
                "marks": maya,
            }, status=201)
            try:
                edited = early.result()
            except AssertionError as exc:
                edited = exc.args[0]
            try:
                switched = late.result()
            except AssertionError as exc:
                switched = exc.args[0]
        after = bench_digest(client, device, 0, 0, 64, 64)
        winner = "edit" if isinstance(switched, tuple) else "swap"
        if winner == "edit":
            assert edited.get("seq") or edited.get("revision"), edited
            assert switched[2] == 409, (edited, switched)
            assert switched[3]["code"] == "window_changed"
            assert (12, 12) in {(point["x"], point["y"]) for point in after["points"] if "bench" in point["layers"]}
            assert client.call(f"{root}/receipts/inner-swap", status=404)["code"] == "receipt_missing"
        else:
            assert switched["written"] == 600
            assert edited[2] == 409 and edited[3]["code"] == "stale_revision", edited
            assert client.call(f"{root}/receipts/inner", status=404)["code"] == "receipt_missing"
        return {"winner": winner, "window_consistent": True,
                "receipt": "missing for the losing writer"}
    if case == "swap-window":
        narrow = bench_digest(client, device, 0, 0, 32, 16)
        narrow_bench = {(point["x"], point["y"]) for point in narrow["points"] if "bench" in point["layers"]}
        result = client.call(f"{root}/swap", {
            "request": "partial", "base": narrow["bench_digest"], "x": 0, "y": 0, "w": 32, "h": 16, "marks": [],
        }, status=201)
        after = bench_digest(client, device, 0, 0, 64, 64)
        inside = [point for point in after["points"] if "bench" in point["layers"] and point["x"] < 32 and point["y"] < 16]
        assert not inside and result["cleared"] == len(narrow_bench)
        kept = {(point["x"], point["y"]) for point in after["points"] if "bench" in point["layers"]}
        expected_kept = {(x, row) for x in range(32, 64) for row in range(9)}
        assert kept == expected_kept, "marks outside the rectangle survive"
        # An edit outside the rectangle and a factory edit inside it do not
        # belong to the window's bench digest, so a swap read before them still
        # lands after them. (Ordinary edits share the device revision and so
        # still serialize against each other, unrelated to the swap base.)
        base = after["bench_digest"]
        outside_result = client.call(f"{root}/edits", {
            "request": "outside", "expected": after["device"]["revision"],
            "edits": [{"x": 100, "y": 100, "plane": "bench", "action": "mask", "reason": "窗外复核"}],
        }, status=201)
        factory_result = client.call(f"{root}/edits", {
            "request": "factory", "expected": outside_result["revision"],
            "edits": [{"x": 2, "y": 2, "plane": "factory", "action": "mask", "reason": "窗内出厂复核"}],
        }, status=201)
        cloned = client.call(f"{root}/swap", {
            "request": "narrow", "base": base, "x": 0, "y": 0, "w": 64, "h": 64,
            "marks": [{"x": 1, "y": 1, "action": "pass", "reason": "窄窗放行"}],
        }, status=201)
        assert cloned["written"] == 1 and cloned["cleared"] == len(kept), "outside edits did not disturb the swap base"
        final = bench_digest(client, device, 0, 0, 64, 64)
        assert final["bench_digest"] == cloned["bench_digest"]
        assert (100, 100) in {(point["x"], point["y"]) for point in
                              client.call(f"{root}/window?x=100&y=100&w=1&h=1")["points"]}
        assert (2, 2) in {(point["x"], point["y"]) for point in final["points"] if "factory" in point["layers"]}
        return {"window_cleared": result["cleared"], "kept_outside": len(kept),
                "outside_edits": [outside_result["revision"], factory_result["revision"]],
                "swap_after_outside_edits": "confirmed"}
    raise AssertionError(case)


CASES = ("register", "oversize", "receipt", "conflict", "overlay", "withdraw", "window", "pin", "flush", "compact",
         "swap", "swap-empty", "swap-conflict", "swap-writer", "swap-window", "swap-reopen", "reopen", "torn-tail", "damaged", "lease")


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        elif args.case == "swap-reopen":
            result = reopened_swap(root)
        elif args.case.startswith("swap"):
            with service(root) as (client, _):
                result = swap_examples(client, args.case)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
