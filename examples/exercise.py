"""Run bounded examples against the actual local HTTP service and volume."""
import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, sleep

from .client import service, spawn

DETECTOR = "ridge-chip"
ROOT = f"detectors/{DETECTOR}"
SOAK = "soak-grid"


def point(x=2, y=1, plane="factory", action="mask", reason="晶格亮点"):
    return {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}


def merge_examples(client):
    """Same-base edits combine when they touch no layer and coordinate in common."""
    root = "detectors/merge-chip"
    grid = 64

    def change(revision, request, edits, status=201):
        return client.call(f"{root}/edits", {"request": request, "expected": revision, "edits": edits}, status=status)

    def positions():
        points = client.call(f"{root}/window?x=0&y=0&w={grid}&h={grid}")["points"]
        return {(item["x"], item["y"]) for item in points}

    client.call("detectors", {"device": "merge-chip", "label": "合并探测器", "width": grid, "height": grid}, status=201)
    change(0, "base", [point(1, 1, reason="基准点")])
    left = change(1, "left", [point(2, 2), point(3, 2)])
    right = change(1, "right", [point(12, 12), point(13, 12)])
    assert (left["revision"], right["revision"]) == (2, 3)
    assert {(2, 2), (3, 2), (12, 12), (13, 12)} <= positions()

    change(3, "first", [point(20, 20), point(21, 20)])
    denied = change(3, "second", [point(21, 20), point(22, 20)], status=409)
    assert denied["code"] == "stale_revision"
    assert [(item["x"], item["y"], item["plane"], item["revision"]) for item in denied["conflicts"]] == [(21, 20, "factory", 4)]
    assert (22, 20) not in positions()

    change(4, "cycle-mask", [point(30, 30)])
    change(5, "cycle-clear", [point(30, 30, action="remove")])
    aba = change(4, "cycle-stale", [point(31, 30), point(30, 30)], status=409)
    assert aba["conflicts"] == [{"x": 30, "y": 30, "plane": "factory", "expected": 4,
                                 "revision": 6, "action": None, "reason": None}], aba
    assert not {(30, 30), (31, 30)} & positions()

    change(6, "plane-factory", [point(40, 40)])
    bench = change(6, "plane-bench", [point(40, 40, plane="bench", action="pass", reason="台架放行")])
    assert bench["revision"] == 8
    same = change(6, "plane-factory-stale", [point(40, 40)], status=409)
    assert [(item["x"], item["y"], item["plane"]) for item in same["conflicts"]] == [(40, 40, "factory")]
    overlay = client.call(f"{root}/window?x=40&y=40&w=1&h=1")["points"][0]
    assert overlay["source"] == "bench" and overlay["masked"] is False
    assert set(overlay["layers"]) == {"factory", "bench"}
    return {"disjoint": [left["revision"], right["revision"]], "overlap": denied["conflicts"],
            "aba": aba["conflicts"], "other_plane": {"revision": bench["revision"], "source": overlay["source"]}}


def paired(client, path, left, right):
    """Send two requests together and time from both dispatched until both answered."""
    gate = Barrier(2)

    def send(body):
        gate.wait()
        started = monotonic()
        code, result = client.attempt(path, body)
        return code, result, started, monotonic()

    with ThreadPoolExecutor(max_workers=2) as pool:
        finished = [future.result() for future in (pool.submit(send, left), pool.submit(send, right))]
    dispatched = max(item[2] for item in finished)
    answered = max(item[3] for item in finished)
    return [(item[0], item[1]) for item in finished], (answered - dispatched) * 1000


def soak_examples(client, collected=None):
    """32 paired submissions of 16 points each on a 256 x 256 detector."""
    width = height = 256
    root = f"detectors/{SOAK}/edits"
    client.call("detectors", {"device": SOAK, "label": "浸泡阵列", "width": width, "height": height}, status=201)
    revision, latencies, report = 0, [], []
    schedule = {5: "flush", 9: "compact", 13: "flush", 17: "compact", 21: "flush", 25: "compact", 28: "flush"}
    for pair in range(32):
        base = pair * 32
        def batch(offset):
            return [{"x": (base + offset + i) % width, "y": (base + offset + i) // width,
                     "plane": "factory" if i % 2 == 0 else "bench", "action": "mask",
                     "reason": f"第 {pair + 1} 组成对遮点"} for i in range(16)]
        left = {"request": f"soak-{pair:02d}-a", "expected": revision, "edits": batch(0)}
        right = {"request": f"soak-{pair:02d}-b", "expected": revision, "edits": batch(16)}
        results, elapsed = paired(client, root, left, right)
        for code, result in results:
            assert code == 201, (code, result)
        latencies.append(elapsed)
        report.append({"pair": pair + 1, "seqs": [result["seq"] for _, result in results], "ms": round(elapsed, 2)})
        revision += 2
        if collected is not None:
            collected.extend((left, right))
        if pair in schedule:
            maintenance(client, schedule.pop(pair))
    ordered = sorted(latencies)
    p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    assert revision == 64
    assert p95 <= 450, {"p95_ms": p95, "latencies": report}
    state = client.call("volume")
    return {"revision": revision, "pair_latencies": report, "p95_ms": round(p95, 2),
            "checkpoint": state["checkpoint"], "seq": state["seq"]}


def register(client, width=40, height=36):
    return client.call("detectors", {"device": DETECTOR, "label": "棱片探测器", "width": width, "height": height}, status=201)


def change(client, revision, request, *edits, status=201):
    return client.call(f"{ROOT}/edits", {"request": request, "expected": revision, "edits": list(edits)}, status=status)


def window(client, query="", status=200):
    return client.call(f"{ROOT}/window{query}", status=status)


def pin(client):
    return client.call("pins", {}, status=201)["token"]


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
    if case == "merge":
        return merge_examples(client)
    if case == "soak":
        return soak_examples(client)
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
            def writer(request, edits):
                body = {"request": request, "expected": 1, "edits": edits}
                code, result = client.attempt(f"{ROOT}/edits", body)
                return code, result
            a = threads.submit(writer, "left", [point(4, 2), point(5, 2)])
            b = threads.submit(writer, "right", [point(5, 2), point(6, 2)])
            results = sorted([a.result(), b.result()], key=lambda item: item[0])
        accepted, refused = results
        assert accepted[0] == 201 and refused[0] == 409, results
        assert refused[1]["code"] == "stale_revision"
        assert [(item["x"], item["y"], item["plane"]) for item in refused[1]["conflicts"]] == [(5, 2, "factory")]
        points = window(client)["points"]
        winner = accepted[1]["request"]
        other = {"x": 4, "y": 2} if winner == "right" else {"x": 6, "y": 2}
        assert not any((item["x"], item["y"]) == (other["x"], other["y"]) for item in points)
        assert window(client)["counts"]["masked"] == 4

        disjoint = change(client, 1, "disjoint", point(9, 2), point(10, 2))
        assert disjoint["revision"] == 3 and window(client)["counts"]["masked"] == 6
        blocked = change(client, 1, "overlap", point(9, 2), point(11, 2), status=409)
        assert [(item["x"], item["y"]) for item in blocked["conflicts"]] == [(9, 2)]
        assert window(client)["counts"]["masked"] == 6

        change(client, 3, "aba-set", point(6, 2))
        change(client, 4, "aba-remove", point(6, 2, action="remove"))
        aba = change(client, 3, "aba-stale", point(6, 2), status=409)
        assert aba["conflicts"] == [{"x": 6, "y": 2, "plane": "factory", "expected": 3,
                                     "revision": 5, "action": None, "reason": None}], aba
        return {"parallel": [accepted[0], refused[0]], "winner": winner, "overlap": blocked["conflicts"],
                "aba": aba["conflicts"], "masked": 6}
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


def reopen_merge(volume):
    """Seed a volume through merge + soak, reopen it twice and check receipts."""
    with service(volume) as (client, process):
        merge = merge_examples(client)
        bodies = []
        soak = soak_examples(client, bodies)
        expected = client.call(f"detectors/{SOAK}/window?x=0&y=0&w=256&h=256")
        receipts = {body["request"]: client.call(f"detectors/{SOAK}/receipts/{body['request']}")
                    for body in bodies}
        process.kill()
        process.wait(timeout=5)
    replayed = []
    for attempt in range(2):
        with service(volume) as (client, _):
            status = client.call("volume")
            assert status["recovery"]["replayed"] > 0
            current = client.call(f"detectors/{SOAK}/window?x=0&y=0&w=256&h=256")
            assert current == expected
            for request, receipt in receipts.items():
                assert client.call(f"detectors/{SOAK}/receipts/{request}") == receipt
            before = status["seq"]
            retried = 0
            for body in bodies:
                code, result = client.attempt(f"detectors/{SOAK}/edits", body)
                assert code == 200 and result["replayed"], (code, result)
                retried += 1
            assert client.call("volume")["seq"] == before
            replayed.append({"seq": before, "receipts": retried, "recovery": status["recovery"],
                             "replayed_unchanged": client.call("volume")["seq"] == before})
    return {"merge": merge, "soak_p95_ms": soak["p95_ms"], "reopens": replayed}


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


CASES = ("register", "oversize", "receipt", "conflict", "merge", "soak", "overlay", "withdraw", "window", "pin",
         "flush", "compact", "reopen", "reopen-merge", "torn-tail", "damaged", "lease")


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case == "reopen-merge":
            result = reopen_merge(root)
        elif args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
