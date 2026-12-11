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


def approve(client, request, expected, window, base=None, status=201):
    body = {"request": request, "expected": expected, "window": window}
    if base is not None:
        body["base"] = base
    return client.call(f"{ROOT}/approvals", body, status=status)


def enable(client, request, approval, expected, status=201):
    return client.call(f"{ROOT}/enablements", {"request": request, "approval": approval, "expected": expected}, status=status)


def live_examples(client, case):
    if case == "enable-load":
        return load_examples(client)
    if case in {"approve", "handover", "enable-race", "enable-replay"}:
        return approval_examples(client, case)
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


def restarted(volume, case):
    with service(volume) as (client, process):
        register(client, 128, 128)
        seeded = change(client, 0, "seed", point(2, 1), point(5, 5, plane="bench", action="pass", reason="台架放行"))
        whole = {"x": 0, "y": 0, "w": 128, "h": 128}
        approved = approve(client, "whole", seeded["revision"], whole)
        enabled = enable(client, "pin-on", "whole", 0)
        current = client.call(f"{ROOT}/enablement")
        change(client, seeded["revision"], "late", point(9, 9))
        process.kill()
        process.wait(timeout=5)
    with service(volume) as (client, _):
        again = client.call(f"{ROOT}/enablement")
        assert again["points"] == enabled["points"] == current["points"]
        assert again["device"]["revision"] == enabled["revision"] != client.call(f"{ROOT}/window")["device"]["revision"]
        replay = enable(client, "pin-on", "whole", 0, status=200)
        assert replay["replayed"] and replay["seq"] == enabled["seq"] and replay["points"] == enabled["points"]
        approval = client.call(f"{ROOT}/approvals/whole")
        assert approval["snapshot_seq"] == approved["snapshot_seq"] and approval["points_sha256"] == approved["points_sha256"]
        return {"generation": again["generation"], "replayed_seq": replay["seq"],
                "revision": again["revision"], "live_revision": client.call(f"{ROOT}/window")["device"]["revision"]}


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


CASES = ("register", "oversize", "receipt", "conflict", "overlay", "withdraw", "window", "pin", "flush", "compact", "reopen", "torn-tail", "damaged", "lease",
         "approve", "handover", "enable-race", "enable-replay", "enable-restart", "enable-load")


def approval_examples(client, case):
    register(client, 128, 128)
    seed = change(client, 0, "seed", point(2, 1), point(5, 5, plane="bench", action="pass", reason="台架复测放行"))
    revision = seed["revision"]
    whole = {"x": 0, "y": 0, "w": 128, "h": 128}
    first = approve(client, "whole", revision, whole)
    assert first["points"] == 2 and first["counts"]["explicit_pass"] == 1
    if case == "approve":
        assert client.call(f"{ROOT}/approvals/whole")["points_sha256"] == first["points_sha256"]
        assert client.call(f"{ROOT}/approvals")["approvals"][0]["request"] == "whole"
        replay = approve(client, "whole", revision, whole, status=200)
        assert replay["replayed"] and replay["seq"] == first["seq"]
        assert approve(client, "whole", revision, {"x": 0, "y": 0, "w": 10, "h": 10}, status=409)["code"] == "request_reused"
        stale = approve(client, "stale", revision - 1, whole, status=409)
        assert stale["code"] == "stale_revision"
        assert enable(client, "early", "whole", 1, status=409)["code"] == "enablement_superseded"
        return {"approval": first["snapshot_seq"], "replay": replay["replayed"], "stale": stale["code"]}
    if case in {"handover", "enable-race"}:
        base = enable(client, "base", "whole", 0)
        assert base["generation"] == 1 and base["revision"] == revision
        left = approve(client, "left", revision, {"x": 0, "y": 0, "w": 64, "h": 64}, base="base")
        right = approve(client, "right", revision, {"x": 64, "y": 64, "w": 64, "h": 64}, base="base")
        assert left["snapshot_seq"] == right["snapshot_seq"] == base["snapshot_seq"]
        change(client, revision, "drop-pass", point(5, 5, plane="bench", action="remove"))
        assert client.call(f"{ROOT}/enablement")["counts"]["explicit_pass"] == 1
        if case == "handover":
            assert left["counts"]["explicit_pass"] == 1 and right["counts"]["explicit_pass"] == 0
            done = enable(client, "left-on", "left", 1)
            current = client.call(f"{ROOT}/enablement")
            assert current["generation"] == done["generation"] == 2 and current["request"] == "left-on"
            assert current["points"][1]["masked"] is False and current["points"][1]["source"] == "bench"
            return {"base": base["snapshot_seq"], "left": left["counts"], "right": right["counts"],
                    "current": current["generation"]}
        with ThreadPoolExecutor(max_workers=2) as threads:
            def racer(request, approval):
                status, body = client.raw(f"{ROOT}/enablements",
                                          {"request": request, "approval": approval, "expected": 1})
                return status, body
            one = threads.submit(racer, "enable-left", "left")
            two = threads.submit(racer, "enable-right", "right")
            outcomes = [one.result(), two.result()]
        winners = [body for status, body in outcomes if status == 201]
        losers = [body for status, body in outcomes if status == 409]
        assert len(winners) == 1 and len(losers) == 1
        assert losers[0]["code"] == "enablement_superseded"
        assert losers[0]["enabled"]["request"] == winners[0]["request"]
        assert losers[0]["enabled"]["generation"] == winners[0]["generation"] == 2
        current = client.call(f"{ROOT}/enablement")
        assert current["generation"] == 2 and current["request"] == winners[0]["request"]
        replay = enable(client, winners[0]["request"], winners[0]["approval"], 1, status=200)
        assert replay["replayed"] and replay["generation"] == 2
        return {"winners": len(winners), "loser": losers[0]["code"], "seen": losers[0]["enabled"]["generation"],
                "current": current["generation"]}
    if case == "enable-load":
        return load_examples(client)
    assert case == "enable-replay"
    enabled = enable(client, "pin-on", "whole", 0)
    current = client.call(f"{ROOT}/enablement")
    assert current["generation"] == enabled["generation"] == 1
    assert current["points"] == enabled["points"] == client.call(f"{ROOT}/enablements/pin-on")["points"]
    change(client, revision, "after-enable", point(9, 9))
    assert client.call(f"{ROOT}/enablement")["points"] == enabled["points"]
    replay = enable(client, "pin-on", "whole", 0, status=200)
    assert replay["replayed"] and replay["seq"] == enabled["seq"] and replay["points"] == enabled["points"]
    return {"enabled": enabled["generation"], "replay": replay["replayed"], "stable": enabled["points"] == current["points"]}


def load_examples(client):
    from statistics import median

    register(client, 128, 128)
    revision = 0
    bulk = [point(index % 128, index // 128) for index in range(128 * 128)]
    for offset in range(0, len(bulk), 128):
        revision = change(client, revision, f"bulk-{offset // 128}", *bulk[offset:offset + 128])["revision"]
    seeded = approve(client, "bulk", revision, {"x": 0, "y": 0, "w": 128, "h": 128})
    assert seeded["counts"] == {"masked": 128 * 128, "explicit_pass": 0, "unmarked": 0}
    enabled = enable(client, "bulk-on", "bulk", 0)

    def editor(index):
        expected = revision
        for _ in range(500):
            status, body = client.raw(f"{ROOT}/edits", {
                "request": f"load-{index}", "expected": expected,
                "edits": [point(index % 128, (index * 7) % 128, plane="bench", reason="并发标记")],
            })
            if status == 201:
                return body["revision"]
            assert status == 409 and body["code"] == "stale_revision", body
            expected = body["actual"]
        raise RuntimeError("并发编辑未能前进")

    def compact_after_settle():
        sleep(0.3)
        job = client.call("maintenance", {"kind": "compact"}, status=202)
        deadline = monotonic() + 8
        while monotonic() < deadline:
            status = client.call("volume")["maintenance"]
            if status["id"] == job["id"] and status["state"] == "done":
                return status["state"]
            assert status["state"] != "failed", status
            sleep(0.01)
        raise RuntimeError("压实超时")

    latencies = []
    with ThreadPoolExecutor(max_workers=17) as workers:
        compaction = workers.submit(compact_after_settle)
        edits = [workers.submit(editor, index) for index in range(16)]
        sleep(0.05)
        for _ in range(25):
            started = monotonic()
            frozen = client.call(f"{ROOT}/enablement")
            latencies.append((monotonic() - started) * 1000)
            assert frozen["generation"] == enabled["generation"]
            assert frozen["points"] == enabled["points"]
            assert frozen["counts"] == enabled["counts"] and frozen["sha256"] == enabled["sha256"]
        assert all(edit.result() > revision for edit in edits)
        state = compaction.result()
    latencies.sort()
    p95 = latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))]
    assert p95 <= 350, p95
    return {"reads": len(latencies), "p95_ms": round(p95, 2), "max_ms": round(latencies[-1], 2),
            "median_ms": round(median(latencies), 2), "points": len(enabled["points"]),
            "compaction": state}


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        elif args.case == "enable-restart":
            result = restarted(root, args.case)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
