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


def change(client, revision, request, *edits, status=201, source=None):
    body = {"request": request, "expected": revision, "edits": list(edits)}
    if source is not None:
        body["source"] = source
    return client.call(f"{ROOT}/edits", body, status=status)


def confirm(client, source, through, status=201):
    return client.call(f"{ROOT}/confirmations", {"source": source, "through": through}, status=status)


def receipt(client, request, source=None, status=200):
    suffix = "" if source is None else f"?source={source}"
    return client.call(f"{ROOT}/receipts/{request}{suffix}", status=status)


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
    if case in {"reconcile", "reconcile-gap"}:
        return reconcile(client, case)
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


def reopen_reconciled(volume):
    """Reclamation survives flush, compaction and a fresh process."""
    with service(volume) as (client, _):
        register(client)
        revision = 0
        for number in range(1, 41):
            revision = change(client, revision, str(number), point(number % 40, number // 40),
                              source="scope-a")["revision"]
        confirmed = confirm(client, "scope-a", 36)
        assert confirmed["reclaimed"] == 36
        assert receipt(client, 36, "scope-a", status=410)["retired"] is True
        assert receipt(client, 37, "scope-a")["request"] == "37"
        maintenance(client, "compact")
        expected = window(client)
    with service(volume) as (client, _):
        assert window(client)["counts"] == expected["counts"]
        assert receipt(client, 40, "scope-a")["request"] == "40"
        assert receipt(client, 1, "scope-a", status=410)["retired"] is True
        retired = change(client, 0, "5", point(4, 4), source="scope-a", status=409)
        assert retired["code"] == "request_retired"
        other = "cross-feed"
        client.call("detectors", {"device":other, "label":"另一录入", "width":40, "height":36}, status=201)
        body = {"source":"scope-b", "request":"5", "expected":0, "edits":[point(4, 4)]}
        assert client.call(f"detectors/{other}/edits", body, status=201)["source"] == "scope-b"
        assert client.call(f"detectors/{other}/receipts/5?source=scope-b")["request"] == "5"
        summary = client.call(f"{ROOT}/confirmations?source=scope-a")
        assert summary["through"] == 36 and summary["retained"] == [37, 38, 39, 40]
        return {"through": 36, "retained": summary["retained"], "retired": retired["code"]}


def reconcile(client, case):
    """Two intake endpoints sharing one detector, each numbering requests from 1."""
    revision = 0
    for number in range(1, 193):
        revision = change(client, revision, str(number), point(number % 40, number // 40),
                          source="scope-a", status=201)["revision"]
    for number in range(1, 33):
        revision = change(client, revision, str(number), point(number % 40, 20 + number // 40, plane="bench"),
                          source="scope-b", status=201)["revision"]
    if case == "reconcile-gap":
        return gap(client, revision)
    before = window(client)
    handle = pin(client)
    confirmed = confirm(client, "scope-a", 160)
    assert confirmed["previous"] == 0 and confirmed["reclaimed"] == 160
    assert [receipt(client, number, "scope-a", status=410)["retired"] for number in (1, 2, 80, 160)] == [True] * 4
    for number in range(161, 193):
        assert receipt(client, number, "scope-a")["request"] == str(number)
    for number in range(1, 33):
        assert receipt(client, number, "scope-b")["request"] == str(number)
    assert client.call(f"{ROOT}/receipts/999", status=404)["retired"] is False
    retired = change(client, 0, "1", point(9, 9), source="scope-a", status=409)
    assert retired["code"] == "request_retired" and retired["retired"] is True
    assert window(client)["counts"] == before["counts"]
    maintenance(client, "flush")
    maintenance(client, "compact")
    live = window(client)
    assert live["counts"] == before["counts"]
    summary = client.call(f"{ROOT}/confirmations?source=scope-a")
    assert summary["retained_total"] == 32 and summary["retained"] == list(range(161, 193))
    assert client.call(f"{ROOT}/confirmations?source=scope-b")["retained_total"] == 32
    concurrent = change(client, revision, "193", point(39, 35), source="scope-a")
    assert concurrent["source"] == "scope-a"
    live = window(client)
    assert live["counts"]["masked"] == before["counts"]["masked"] + 1
    assert window(client, f"?pin={handle}") == before
    assert receipt(client, 161, "scope-a")["request"] == "161"
    return {"kept": 32, "retired": retired["code"], "replayed": confirmed["replayed"],
            "other_endpoint": 32, "pinned": before["counts"]}


def gap(client, revision):
    """A skipped request number blocks reconciliation across the hole."""
    device = "gap-chip"
    root = f"detectors/{device}"
    client.call("detectors", {"device":device, "label":"缺口试片", "width":40, "height":36}, status=201)

    def send(number, expected):
        return client.call(f"{root}/edits", {"source":"scope-a", "request":str(number), "expected":expected,
                                             "edits":[point(number % 40, number // 40)]}, status=201)["revision"]

    def confirm_through(number, status=201):
        return client.call(f"{root}/confirmations", {"source":"scope-a", "through":number}, status=status)

    revision = send(1, 0)
    revision = send(2, revision)
    first = confirm_through(2)
    assert first["through"] == 2 and first["reclaimed"] == 2
    revision = send(4, revision)  # request 3 is skipped
    revision = send(5, revision)
    refused = confirm_through(5, status=409)
    assert refused["code"] == "ack_gap" and refused["missing"] == [3]
    unchanged = client.call(f"{root}/confirmations?source=scope-a")
    assert unchanged["through"] == 2 and unchanged["ack"]["seq"] == first["seq"]
    assert unchanged["retained"] == [4, 5]
    replay = confirm_through(2, status=200)
    assert replay["replayed"] is True and replay["seq"] == first["seq"]
    return {"missing": refused["missing"], "through": unchanged["through"], "retained": unchanged["retained"]}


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


CASES = ("register", "oversize", "receipt", "conflict", "overlay", "withdraw", "window", "pin", "flush", "compact",
         "reconcile", "reconcile-gap", "reconcile-reopen", "reopen", "torn-tail", "damaged", "lease")


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        elif args.case == "reconcile-reopen":
            result = reopen_reconciled(root)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
