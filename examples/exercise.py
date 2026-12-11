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


def retained_example(volume):
    device = "night-grid"
    root = f"detectors/{device}"
    total = 256

    def call(path, body=None, status=200):
        return client.call(path, body, status=status)

    def read(pin_name=None):
        query = f"?pin={pin_name}" if pin_name else ""
        return client.call(f"{root}/window{query}")

    def retain(name):
        return client.call("pins", {"name": name, "device": device}, status=201)

    def compare(left, right):
        skip = ("seq", "retained")
        return {key: value for key, value in left.items() if key not in skip} == {
            key: value for key, value in right.items() if key not in skip}

    with service(volume) as (session, process):
        client = session
        client.call("detectors", {"device": device, "label": "夜班阵列", "width": total, "height": total}, status=201)
        for batch in range(160):
            edits = [point(n % total, (n // total) % total, "bench" if n % 5 == 0 else "factory")
                     for n in range(batch * 128, batch * 128 + 128)]
            client.call(f"{root}/edits", {"request": f"batch-{batch:03d}", "expected": batch, "edits": edits}, status=201)
        base = read()
        first = retain("night-a")
        assert compare(read("night-a"), base)
        client.call(f"{root}/edits", {"request": "bench-pass", "expected": 160, "edits": [
            point(0, 0, "bench", "pass", "台架放行覆盖出厂遮点")]}, status=201)
        second = retain("night-b")
        snapshot_b = read("night-b")
        assert snapshot_b["points"][0]["source"] == "bench" and not snapshot_b["points"][0]["masked"]
        for index in range(16):
            client.call(f"{root}/edits", {"request": f"late-{index:02d}", "expected": 161 + index, "edits": [
                point(index % total, 200 + index // total, "factory", "mask", "后续补点")]}, status=201)
        third = retain("night-c")
        snapshot_c = read("night-c")
        maintenance(client, "flush")
        maintenance(client, "compact")
        assert compare(read("night-a"), base) and compare(read("night-b"), snapshot_b) and compare(read("night-c"), snapshot_c)
        client.call("pins/night-a", method="DELETE")
        released = maintenance(client, "compact")
        missing = client.call(f"{root}/window?pin=night-a", status=404)["code"]
        assert missing == "pin_missing" and compare(read("night-b"), snapshot_b) and compare(read("night-c"), snapshot_c)
        late = [client.call(f"{root}/receipts/late-{index:02d}")["seq"] for index in range(16)]
        process.kill()
        process.wait(timeout=5)
    timings = []
    for _ in range(2):
        started = monotonic()
        with service(volume) as (client, _):
            status = client.call("volume")
            ready = round(monotonic() - started, 3)
            assert ready < 2, ready
            assert compare(read("night-b"), snapshot_b) and compare(read("night-c"), snapshot_c)
            assert client.call(f"{root}/window?pin=night-a", status=404)["code"] == "pin_missing"
            assert [client.call(f"{root}/receipts/late-{index:02d}")["seq"] for index in range(16)] == late
            timings.append({"ready_s": ready, "open_ms": status["recovery"]["open_ms"], "replayed": status["recovery"]["replayed"]})
    return {"retained": [first["name"], second["name"], third["name"]], "removed_rows": released["result"]["removed_rows"],
            "reopened": timings, "late_receipts": len(late)}


CASES = ("register", "oversize", "receipt", "conflict", "overlay", "withdraw", "window", "pin", "flush", "compact", "retention", "reopen", "torn-tail", "damaged", "lease")


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case == "retention":
            result = retained_example(root)
        elif args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
