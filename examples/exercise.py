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


DENSE = 128
PAGE = 256
COLUMNS = DENSE - 3  # marked columns 1..125
ROWS = DENSE - 2  # marked rows 1..126
CELLS = COLUMNS * ROWS  # ~15,750 marked coordinates; rows 0 and 127 stay free for insertion
DENSE_WINDOW = f"?x=0&y=0&w={DENSE}&h={DENSE}"


def cell(index):
    """Dense lattice: rows 1..126, columns 1..125, one marked point per cell."""
    return 1 + index % COLUMNS, 1 + index // COLUMNS


def dense_edit(index, tag):
    x, y = cell(index)
    if index % 3 == 0:
        return point(x, y, plane="bench", reason=f"{tag}台架观察")
    if index % 3 == 1:
        return point(x, y, plane="factory", reason=f"{tag}出厂登记")
    return point(x, y, plane="bench", action="pass", reason=f"{tag}显式放行")


def seed(client, revision, tag):
    """Write one mark per lattice cell in batches of at most 128 edits."""
    for start in range(0, CELLS, 128):
        batch = [dense_edit(index, tag) for index in range(start, min(start + 128, CELLS))]
        revision = change(client, revision, f"{tag}-{start // 128}", *batch)["revision"]
    return revision


def build_dense(client):
    register(client, DENSE, DENSE)
    revision = seed(client, 0, "dense")
    whole = client.call(f"{ROOT}/window{DENSE_WINDOW}")
    assert whole["counts"]["unmarked"] == DENSE * DENSE - CELLS
    return revision


def traverse_all(client, window="?x=1&y=1&w=125&h=126", pin=None, limit=PAGE):
    collected = []
    query = window + (f"&pin={pin}" if pin else "") + f"&limit={limit}"
    page = window_read(client, query)
    cut = page["cut"]
    collected.extend(page["points"])
    while page["cursor"] is not None:
        page = window_read(client, window + (f"&pin={pin}" if pin else "") + f"&cursor={page['cursor']}")
        assert page["cut"] == cut
        collected.extend(page["points"])
    return cut, collected


def window_read(client, query):
    return client.call(f"{ROOT}/window{query}", status=200)


def whole_window(client, query=""):
    got = client.call(f"{ROOT}/window{query}")
    return got["seq"], got["points"]


def compare(left, right):
    keys = ("x", "y", "source", "masked", "reason", "origin_revision", "layers")
    assert len(left) == len(right), (len(left), len(right))
    for a, b in zip(left, right):
        assert {key: a[key] for key in keys} == {key: b[key] for key in keys}, (a, b)


def dense_examples(client, case):
    build_dense(client)
    if case == "traverse":
        return dense_traverse(client)
    return dense_review(client)


def dense_traverse(client):
    before_seq, before = whole_window(client, DENSE_WINDOW)
    assert len(before) == CELLS

    started = monotonic()
    cut, streamed = traverse_all(client, DENSE_WINDOW)
    elapsed = monotonic() - started
    assert cut == before_seq, (cut, before_seq)
    compare(streamed, before)
    assert len(streamed) == CELLS and elapsed < 10, (len(streamed), elapsed)
    pages = (len(streamed) + PAGE - 1) // PAGE

    # Half-read, then insert into an already-read block, delete a bench
    # override in a not-yet-read block, and compact.  Later pages of the same
    # traversal keep the first cut and its layer evidence.
    page = window_read(client, DENSE_WINDOW + "&limit=256")
    seen = list(page["points"])
    revision = page["device"]["revision"]
    for _ in range(4):
        page = window_read(client, DENSE_WINDOW + "&cursor=" + page["cursor"])
        seen.extend(page["points"])
    change(client, revision, "gap-new", point(0, 0, plane="bench", reason="已读区补点"))
    revision += 1
    x2, y2 = cell(CELLS - 1)
    change(client, revision, "late-remove", {"x": x2, "y": y2, "plane": "bench", "action": "remove"})
    revision += 1
    maintenance(client, "flush")
    while page["cursor"] is not None:
        page = window_read(client, DENSE_WINDOW + "&cursor=" + page["cursor"])
        assert page["cut"] == page["seq"] == before_seq
        seen.extend(page["points"])
    compare(seen, before)

    # The live window already reflects both edits; the resumed view does not.
    live = whole_window(client, DENSE_WINDOW)
    assert live[0] > before_seq
    assert point(0, 0, plane="bench", reason="已读区补点")["x"] == 0
    assert any(item["x"] == 0 and item["y"] == 0 and item["reason"] == "已读区补点" for item in live[1])
    assert not any(item["x"] == x2 and item["y"] == y2 for item in live[1])

    # A fixed cut may drive a traversal even while the live cut moves on.
    handle = pin(client)
    pinned_cut, pinned = traverse_all(client, DENSE_WINDOW, pin=handle)
    pinned_before = whole_window(client, DENSE_WINDOW + f"&pin={handle}")[1]
    compare(pinned, pinned_before)
    assert pinned_cut == client.call("volume")["pins"][-1]

    # Resume from a half-read live position across a compaction.
    page = window_read(client, DENSE_WINDOW + "&limit=256")
    resume_cut = page["cut"]
    resume_base = whole_window(client, DENSE_WINDOW)[1]
    seen = list(page["points"])
    pages_after = 1
    while page["cursor"] is not None:
        if pages_after == 20:
            maintenance(client, "compact")
        page = window_read(client, DENSE_WINDOW + "&cursor=" + page["cursor"])
        assert page["cut"] == page["seq"] == resume_cut
        seen.extend(page["points"])
        pages_after += 1
    compare(seen, resume_base)
    assert pages_after == pages

    # Continuations reject a different window, another cut and bad limits.
    first = window_read(client, DENSE_WINDOW + "&limit=256")
    other = window_read(client, DENSE_WINDOW + "&limit=256")
    assert client.call(f"{ROOT}/window?x=0&y=0&w=10&h=10&cursor={other['cursor']}",
                       status=409)["code"] == "cursor_mismatch"
    assert client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor={other['cursor']}&pin={handle}",
                       status=409)["code"] == "cursor_mismatch"
    client.call(f"{ROOT}/window{DENSE_WINDOW}&limit=257", status=400)
    client.call(f"{ROOT}/window{DENSE_WINDOW}&limit=0", status=400)
    client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor=garbage", status=404)
    client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor={other['cursor']}&limit=10", status=400)
    # Re-reading an already consumed page token returns the retained page once,
    # then further continuation rejects it rather than mixing cuts.
    repeated = window_read(client, DENSE_WINDOW + "&cursor=" + other["cursor"])
    assert repeated["page"]["number"] == 2
    got = window_read(client, DENSE_WINDOW + "&cursor=" + other["cursor"])
    assert got["cut"] == resume_cut and got["page"]["number"] == 2

    metrics = client.call("volume")["traversals"]
    assert metrics["retained_pages"] <= metrics["retained_pages_per_traversal"] * max(metrics["active"], 1)
    assert all(item["retained_pages"] <= 2 for item in metrics["items"])
    assert metrics["retained_points"] <= sum(item["page_limit"] * 2 for item in metrics["items"])
    return {"cut": cut, "points": len(streamed), "pages": pages, "elapsed_ms": round(elapsed * 1000, 1),
            "inserted_cut": live[0], "pinned_cut": pinned_cut, "pinned_points": len(pinned),
            "compacted_pages": pages_after, "retained_points": metrics["retained_points"],
            "active": metrics["active"]}


def dense_review(client):
    """Eight reviewers hold eight pinned cuts and eight distinct dense windows."""
    sealed = client.call("volume")["seq"]
    plans = []
    for index in range(8):
        handle = pin(client)
        width = 120 - index
        plans.append({"pin": handle, "window": f"?x={index}&y={index}&w={width}&h={width}",
                      "cut": sealed})
    # Every pinned cut predates these live edits, so interleaved reads must keep
    # returning the sealed layer evidence while the live revision advances.
    revision = client.call(f"{ROOT}/window?x=0&y=0&w=1&h=1")["device"]["revision"]
    for step in range(8):
        revision = change(client, revision, f"review-live-{step}",
                          point(60, 60, plane="bench", reason=f"复核旁路{step}"))["revision"]
    live = client.call("volume")["seq"]
    assert live > sealed
    for plan in plans:
        plan["expected"] = whole_window(client, plan["window"] + f"&pin={plan['pin']}")[1]
        plan["whole_counts"] = client.call(f"{ROOT}/window{plan['window']}&pin={plan['pin']}")["counts"]
        first = window_read(client, plan["window"] + f"&pin={plan['pin']}&limit=256")
        assert first["cut"] == plan["cut"] == sealed and first["seq"] == sealed
        plan["seen"] = list(first["points"])
        plan["cursor"] = first["cursor"]
        plan["pages"] = 1
    rounds = 0
    while any(plan["cursor"] for plan in plans):
        for plan in plans:
            if not plan["cursor"]:
                continue
            page = window_read(client, plan["window"] + f"&pin={plan['pin']}&cursor={plan['cursor']}")
            assert page["cut"] == plan["cut"] == sealed
            plan["seen"].extend(page["points"])
            plan["cursor"] = page["cursor"]
            plan["pages"] += 1
        rounds += 1
        if rounds == 2:
            maintenance(client, "flush")
        if rounds == 4:
            maintenance(client, "compact")
    for plan in plans:
        compare(plan["seen"], plan["expected"])
        assert plan["pages"] == (len(plan["expected"]) + PAGE - 1) // PAGE
    metrics = client.call("volume")["traversals"]
    assert metrics["active"] == 0 and metrics["retained_pages"] == 0
    assert metrics["retained_pages_per_traversal"] == 2

    # One reviewer walks away (its token is never continued); every other cut
    # still resumes from where it stopped and keeps its sealed-cut result.
    keeper = plans[0]
    window_read(client, keeper["window"] + f"&pin={keeper['pin']}&limit=256")
    held = window_read(client, plans[1]["window"] + f"&pin={plans[1]['pin']}&limit=256")
    client.call(f"{ROOT}/window{keeper['window']}&pin={keeper['pin']}&cursor=forged",
                status=404)
    page = window_read(client, plans[1]["window"] + f"&pin={plans[1]['pin']}&cursor=" + held["cursor"])
    assert page["cut"] == sealed and page["page"]["number"] == 2
    mid = client.call("volume")["traversals"]
    assert mid["active"] >= 1
    assert mid["retained_pages"] <= mid["retained_pages_per_traversal"] * mid["active"]
    assert mid["retained_points"] <= sum(item["page_limit"] * 2 for item in mid["items"])
    for handle in [plan["pin"] for plan in plans]:
        client.call(f"pins/{handle}", method="DELETE")
    # Releasing a pin abandons only reads bound to it; the live cut still
    # resumes from a half-read position and finishes whole.
    live_page = window_read(client, DENSE_WINDOW + "&limit=256")
    live_cut = live_page["cut"]
    live_expected = whole_window(client, DENSE_WINDOW)[1]
    live_points = list(live_page["points"])
    while live_page["cursor"]:
        live_page = window_read(client, DENSE_WINDOW + "&cursor=" + live_page["cursor"])
        assert live_page["cut"] == live_cut
        live_points.extend(live_page["points"])
    compare(live_points, live_expected)
    assert client.call("volume")["traversals"]["active"] <= 1
    return {"reviewers": len(plans), "rounds": rounds, "cuts": sorted({plan["cut"] for plan in plans}),
            "points_per_reviewer": [len(plan["seen"]) for plan in plans],
            "pages_per_reviewer": [plan["pages"] for plan in plans],
            "sealed": sealed, "live": live, "live_cut": live_cut, "live_points": len(live_points),
            "mid_retained": mid["retained_pages"]}


def resume_after_restart(root):
    """Continuation identities are process-scoped and never adopt a new cut."""
    with service(root) as (client, _):
        build_dense(client)
        page = window_read(client, DENSE_WINDOW + "&limit=256")
        token, cut = page["cursor"], page["cut"]
        revision = client.call(f"{ROOT}/window?x=0&y=0&w=1&h=1")["device"]["revision"]
        change(client, revision, "before-pin", point(0, 1, plane="bench", reason="固定前补点"))
        handle = pin(client)
        pinned = window_read(client, DENSE_WINDOW + f"&pin={handle}&limit=256")
        pinned_cut = pinned["cut"]
        assert pinned_cut > cut
        client.call(f"pins/{handle}", method="DELETE")
        released = client.call(f"{ROOT}/window{DENSE_WINDOW}&pin={handle}&cursor={pinned['cursor']}",
                               status=404)
        assert released["code"] == "cursor_missing"
        assert client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor={pinned['cursor']}",
                           status=404)["code"] == "cursor_missing"
        assert window_read(client, DENSE_WINDOW + f"&cursor={token}")["cut"] == cut
    with service(root) as (client, _):
        stale = client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor={token}", status=404)
        assert stale["code"] == "cursor_missing"
        assert client.call("volume")["traversals"]["total"] == 0
        revision = client.call(f"{ROOT}/window?x=0&y=0&w=1&h=1")["device"]["revision"]
        change(client, revision, "post-restart", point(0, 0, plane="bench", reason="重开补点"))
        live_seq, live = whole_window(client, DENSE_WINDOW)
        assert live_seq > cut and any(item["x"] == 0 and item["y"] == 0 for item in live)
        assert client.call(f"{ROOT}/window{DENSE_WINDOW}&cursor={token}", status=404)["code"] == "cursor_missing"
        fresh_cut, fresh = traverse_all(client, DENSE_WINDOW)
        assert fresh_cut == live_seq
        compare(fresh, live)
    return {"stale_token": stale["code"], "sealed_cut": cut, "live_cut": live_seq,
            "points": len(fresh), "traversals_after_restart": 0}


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


CASES = ("register", "oversize", "receipt", "conflict", "overlay", "withdraw", "window", "pin", "flush", "compact", "reopen", "torn-tail", "damaged", "lease", "traverse", "review", "resume-reopen")


def main():
    parser = argparse.ArgumentParser(description="在隔离卷演示栅影 HTTP 工作流")
    parser.add_argument("case", choices=CASES)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="gridshade-example-") as scratch:
        root = Path(scratch) / "volume"
        if args.case in {"reopen", "torn-tail", "damaged", "lease"}:
            result = recovered(root, args.case)
        elif args.case in {"traverse", "review"}:
            with service(root) as (client, _):
                result = dense_examples(client, args.case)
        elif args.case == "resume-reopen":
            result = resume_after_restart(root)
        else:
            with service(root) as (client, _):
                result = live_examples(client, args.case)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
