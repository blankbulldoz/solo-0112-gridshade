"""Three-volume drill for taking a live persistent volume over between processes.

Each drill volume is prepared identically: a main detector with three published
segments and sixteen confirmed edits that are still only in the active journal,
plus a second detector that a 50 ms client keeps editing across the handover.
The same service address and the same request numbers are used before and after
the switch.

Scenarios:
  normal    successor waits on the lease, old writer stops, successor serves
  torn-tail old writer stops, a 14-byte short frame is appended, successor trims
  damaged   old writer stops, the last complete frame is corrupted, successor refuses

Only the drill itself writes to the volume. `gridshade.handover --probe` is
read-only, so a probe can never make a refused volume look writable.
"""
import argparse
import hashlib
import http.client
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from gridshade.encoding import decode, encode

MAIN = "ridge-chip"
PULSE = "pulse-bench"
BULK = 16
ROUNDS = 3
SHORT_TAIL = b"GSW1\x00\x00\x00\x08\x00\x00\x00\x00[{"
GAP_LIMIT = 3.0


class DrillError(RuntimeError):
    pass


def check(condition, message):
    if not condition:
        raise DrillError(message)


def point(x, y, plane="factory", action="mask", reason="演练遮点"):
    return {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}


class Driver:
    """HTTP client that keeps one address and returns the writer header."""

    def __init__(self, port):
        self.origin = f"http://127.0.0.1:{port}"
        self.port = port

    def call(self, path, body=None, *, method=None, timeout=2.0):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            data = None if body is None else encode(body)
            headers = {"Content-Type": "application/json"} if data is not None else {}
            connection.request(method or ("POST" if data is not None else "GET"),
                               "/gridshade/v1/" + path, body=data, headers=headers)
            response = connection.getresponse()
            payload = decode(response.read())
            return response.status, dict(response.getheaders()), payload
        finally:
            connection.close()

    def expect(self, path, body=None, *, method=None, status=200, timeout=2.0):
        code, headers, payload = self.call(path, body, method=method, timeout=timeout)
        check(code == status, f"{path} 期望 {status} 实得 {code}: {payload}")
        return headers, payload

    def send_and_forget(self, path, body):
        """Deliver a request, never read its reply: a durable reply the client missed."""
        data = encode(body)
        request = (
            f"POST /gridshade/v1/{path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(data)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode() + data
        with socket.create_connection(("127.0.0.1", self.port), timeout=2.0) as sock:
            sock.sendall(request)
            sock.shutdown(socket.SHUT_WR)
            time.sleep(0.08)
        return request  # reply intentionally unread


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Service:
    def __init__(self, volume, port, *extra):
        self.volume, self.port = Path(volume), port
        self.extra = extra
        self.process = None
        self.writer = None

    def command(self):
        return [sys.executable, "-m", "gridshade", "--volume", str(self.volume),
                "--port", str(self.port), "--auto-rows", "0", *self.extra]

    def launch(self):
        self.process = subprocess.Popen(self.command(), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
        return self.process

    def start(self, timeout=10.0):
        if self.process is None:
            self.launch()
        line = self.ready(timeout)
        self.writer = line.split("写者 ")[-1]
        return self.writer

    def ready(self, timeout):
        if not select.select([self.process.stdout], [], [], timeout)[0]:
            detail = ""
            if self.process.poll() is not None:
                detail = f"（退出码 {self.process.returncode}: {self.process.stderr.read().strip()}）"
            raise DrillError(f"服务未在 {timeout:g} 秒内就绪{detail}")
        line = self.process.stdout.readline()
        if not line:
            detail = self.process.stderr.read() if self.process.poll() is not None else ""
            raise DrillError(f"服务退出：{detail.strip()}")
        return line.strip()

    def stop(self, timeout=8.0):
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=timeout)
        return self.process.returncode


class LiveClient:
    """One request at a time, one every 50 ms, retried with the same request number."""

    def __init__(self, driver):
        self.driver = driver
        self.stop = threading.Event()
        self.events = []
        self.failures = []
        self.thread = threading.Thread(target=self._run, name="drill-live")
        self.revision = 0
        self.number = 0

    def start(self):
        self.thread.start()

    def halt(self):
        self.stop.set()
        self.thread.join(timeout=10)

    def _run(self):
        while not self.stop.is_set():
            self.number += 1
            request = f"pulse-{self.number:04d}"
            body = {"request": request, "expected": self.revision,
                    "edits": [point(self.number % 40, 20 + (self.number // 40) % 12)]}
            while not self.stop.is_set():
                try:
                    code, headers, payload = self.driver.call(
                        f"detectors/{PULSE}/edits", body, timeout=0.8)
                except (OSError, http.client.HTTPException) as exc:
                    self.failures.append(type(exc).__name__)
                    time.sleep(0.02)
                    continue
                check(code in (200, 201), f"流转请求失败 {code}: {payload}")
                self.revision = payload["revision"]
                self.events.append({
                    "at": time.monotonic(), "writer": headers.get("X-Gridshade-Writer"),
                    "request": request, "code": code, "seq": payload["seq"],
                    "revision": payload["revision"], "receipt": payload,
                })
                break
            time.sleep(0.05)


def probe(volume):
    result = subprocess.run([sys.executable, "-m", "gridshade.handover", str(volume), "--probe"],
                            capture_output=True, text=True, timeout=15)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    check(lines, f"探测没有输出：{result.stderr.strip()}")
    return result.returncode, json.loads(lines[-1])


def await_clear(volume, seconds):
    result = subprocess.run([sys.executable, "-m", "gridshade.handover", str(volume), "--await", str(seconds)],
                            capture_output=True, text=True, timeout=seconds + 15)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    check(lines, f"等待入口没有输出：{result.stderr.strip()}")
    return result.returncode, json.loads(lines[-1])


def maintenance(driver, kind):
    _, job = driver.expect("maintenance", {"kind": kind}, status=202)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        _, status = driver.expect("volume")
        current = status["maintenance"]
        if current["id"] == job["id"] and current["state"] == "done":
            return current
        check(current["state"] != "failed", f"维护失败：{current}")
        time.sleep(0.01)
    raise DrillError("维护超时")


def submit(driver, device, request, expected, edits):
    return driver.call(f"detectors/{device}/edits",
                       {"request": request, "expected": expected, "edits": edits})


def prepare(volume, port):
    """Three segments, then sixteen confirmed but unflushed edits on the main detector."""
    service = Service(volume, port)
    service.start()
    driver = Driver(port)
    driver.expect("detectors", {"device": MAIN, "label": "棱片探测器", "width": 40, "height": 36}, status=201)
    driver.expect("detectors", {"device": PULSE, "label": "流转探测器", "width": 40, "height": 36}, status=201)
    revision = 0
    for round_number in range(ROUNDS):
        _, receipt = driver.expect(f"detectors/{MAIN}/edits", {
            "request": f"round-{round_number}", "expected": revision,
            "edits": [point(round_number, 0), point(round_number, 1)]}, status=201)
        revision = receipt["revision"]
        job = maintenance(driver, "flush")
        check(job["result"]["checkpoint"] == driver.expect("volume")[1]["seq"],
              "刷段检查点与可见序号不一致")
    _, before = driver.expect("volume")
    check(before["runs"] >= ROUNDS, f"段数不足：{before['runs']}")
    check(before["active_rows"] == 0, "刷段后活动层应为空")

    bodies, receipts = {}, {}
    for number in range(BULK):
        request = f"bulk-{number:02d}"
        body = {"request": request, "expected": revision,
                "edits": [point(number, 10 + number // 40, reason=f"批量遮点 {number}")]}
        if number == BULK - 1:
            driver.send_and_forget(f"detectors/{MAIN}/edits", body)
        else:
            _, receipt = driver.expect(f"detectors/{MAIN}/edits", body, status=201)
            check(receipt["request"] == request, "收据请求号不符")
            receipts[request] = receipt
        bodies[request] = body
        revision += 1
    # The last reply is intentionally lost; the volume must still hold the receipt.
    deadline = time.monotonic() + 5
    while "bulk-15" not in receipts:
        try:
            _, receipts["bulk-15"] = driver.expect(f"detectors/{MAIN}/receipts/bulk-15")
        except DrillError:
            check(time.monotonic() < deadline, "第 16 笔未在时限内确认")
            time.sleep(0.02)
    _, after = driver.expect("volume")
    check(after["runs"] == before["runs"], "批量编辑期间段数不应变化")
    check(after["seq"] - after["checkpoint"] >= BULK, "确认编辑仍在活动日志中")
    for name, receipt in receipts.items():
        check(receipt["seq"] > after["checkpoint"], f"{name} 不应已刷段")
        check(receipt["revision"] == ROUNDS + 1 + int(name[-2:]), f"{name} 修订不符")
    check(revision == ROUNDS + BULK, f"主探测器修订应为 {ROUNDS + BULK}，实得 {revision}")
    _, window = driver.expect(f"detectors/{MAIN}/window")
    return service, driver, bodies, receipts, window, after


def reconcile(driver, bodies, receipts, window, expected_checkpoint, expected_runs):
    """Every confirmed receipt must match, and every duplicate retry must be inert."""
    _, live = driver.expect("volume")
    check(live["checkpoint"] == expected_checkpoint,
          f"检查点变化：{expected_checkpoint} -> {live['checkpoint']}")
    check(live["runs"] == expected_runs, f"段数变化：{expected_runs} -> {live['runs']}")
    _, after_window = driver.expect(f"detectors/{MAIN}/window")
    for field in ("device", "points", "counts", "window"):
        check(after_window[field] == window[field], f"交接后 {field} 不一致")
    for request, receipt in receipts.items():
        _, fetched = driver.expect(f"detectors/{MAIN}/receipts/{request}")
        for field in ("request", "revision", "seq", "sha256", "changes"):
            check(fetched[field] == receipt[field], f"收据 {request} 的 {field} 不一致")
    frozen = live["seq"]
    replayed = 0
    for request, body in bodies.items():
        _, payload = driver.expect(f"detectors/{MAIN}/edits", body, status=200)
        check(payload["replayed"] is True, f"{request} 重投未标记重放")
        check(payload["seq"] == receipts[request]["seq"], f"{request} 重投序号变化")
        replayed += 1
    _, settled = driver.expect("volume")
    check(settled["seq"] == frozen, f"重投改动了序号：{frozen} -> {settled['seq']}")
    check(settled["runs"] == expected_runs, "重投触发了刷段")
    return {"replayed": replayed, "seq": frozen, "checkpoint": live["checkpoint"],
            "runs": live["runs"], "receipts": len(receipts)}


def timing(events, old_writer, new_writer):
    ordered = sorted(events, key=lambda event: event["at"])
    times = [event["at"] for event in ordered]
    gaps = [right - left for left, right in zip(times, times[1:])]
    widest = max(gaps, default=0.0)
    check(widest <= GAP_LIMIT, f"相邻成功确认间隔 {widest:.3f}s 超过 {GAP_LIMIT:g}s")
    writers = [event["writer"] for event in ordered]
    check(set(writers) <= {old_writer, new_writer}, f"出现第三个写者：{set(writers)}")
    first_new = next((i for i, writer in enumerate(writers) if writer == new_writer), None)
    check(first_new is not None, "交接后没有新的确认")
    check(all(writer == new_writer for writer in writers[first_new:]), "旧写者在接任后仍有确认")
    old_events = [event for event in ordered if event["writer"] == old_writer]
    new_events = [event for event in ordered if event["writer"] == new_writer]
    check(old_events and new_events, "两种情况都应有确认")
    switch = new_events[0]["at"] - old_events[-1]["at"]
    check(switch <= GAP_LIMIT, f"换班间隔 {switch:.3f}s 超过 {GAP_LIMIT:g}s")
    check(len({event["request"] for event in ordered}) == len(ordered), "请求号重复确认")
    return {"successes": len(ordered), "widest_gap_s": round(widest, 3),
            "switch_gap_s": round(switch, 3), "writers": [old_writer, new_writer]}


def start_live(driver):
    live = LiveClient(driver)
    live.start()
    deadline = time.monotonic() + 5
    while len(live.events) < 4:
        check(time.monotonic() < deadline, "流转客户端没有确认")
        time.sleep(0.02)
    return live


def stop_live(live):
    live.halt()
    check(len(live.events) >= 4, "流转客户端确认过少")
    return live


def active_log(volume):
    return sorted(Path(volume).glob("journal-*.wal"))[-1]


def digest_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def scenario_normal(volume, port):
    service, driver, bodies, receipts, window, before = prepare(volume, port)
    try:
        live = start_live(driver)
        time.sleep(0.1)
        _, serving = driver.expect("handover")
        old_writer = serving["writer"]
        check(serving["accepting_writes"] is True, "旧进程不在接单")
        check(serving["seq"] == driver.expect("volume")[1]["seq"], "交接入口与卷状态序号不一致")
        successor = Service(volume, port, "--handover-wait", "10")
        successor.launch()
        time.sleep(0.4)
        check(successor.process.poll() is None, "接任者不应提前退出")
        check(not select.select([successor.process.stdout], [], [], 0.1)[0],
              "旧进程仍在服务时接任者不应就绪")
        code, held = probe(volume)
        check(code == 75 and held["state"] == "held" and held["can_write"] is False,
              f"占用中探测应拒绝写入：{code} {held['state']} {held['can_write']}")
        check(held["lease"]["owner"]["writer"] == old_writer, "探测到的写者不是旧进程")
        code, stopped = await_clear(volume, 0)
        check(code == 75 and stopped["can_write"] is False, "旧进程未退出时等待应返回占用")

        check(service.stop() == 0, "旧进程未正常退出")
        new_writer = successor.start(10)
        check(new_writer != old_writer, "接任者复用了旧写者标识")
        successor.driver = Driver(port)
        live.driver = successor.driver
        # Let the 50 ms client ride through the switch for a few confirmations.
        deadline = time.monotonic() + 5
        while len([e for e in live.events if e["writer"] == new_writer]) < 4:
            check(time.monotonic() < deadline, "接任后没有新确认")
            time.sleep(0.02)
        stop_live(live)
        result = reconcile(successor.driver, bodies, receipts, window,
                           before["checkpoint"], before["runs"])
        measured = timing([e for e in live.events if e["writer"] in {old_writer, new_writer}],
                          old_writer, new_writer)
        _, handover = successor.driver.expect("handover")
        check(handover["writer"] == new_writer and handover["accepting_writes"] is True,
              "接任者的交接入口未确认可写")
        check(handover["seq"] == result["seq"], "交接入口序号与重投后序号不一致")
        check(successor.stop() == 0, "接任者未正常退出")
        return {"scenario": "normal", "writer": [old_writer, new_writer],
                "contended_probe": {"exit": 75, "state": held["state"], "can_write": held["can_write"]},
                "timing": measured, "reconcile": result,
                "successor_recovery": handover["recovery"]}
    finally:
        if service.process.poll() is None:
            service.stop()


def scenario_torn(volume, port):
    service, driver, bodies, receipts, window, before = prepare(volume, port)
    try:
        live = start_live(driver)
        time.sleep(0.1)
        _, serving = driver.expect("handover")
        old_writer = serving["writer"]
        check(service.stop() == 0, "旧进程未正常退出")
        log = active_log(volume)
        size = log.stat().st_size
        with log.open("ab") as stream:
            stream.write(SHORT_TAIL)
            stream.flush()
            os.fsync(stream.fileno())
        check(log.stat().st_size == size + len(SHORT_TAIL), "短尾未写入")

        code, pending = probe(volume)
        check(code == 0 and pending["state"] == "ready" and pending["can_write"] is True,
              f"短尾卷应可由接任者恢复：{code} {pending['state']}")
        check(pending["recovery"]["short_tail_bytes"] == len(SHORT_TAIL),
              f"探测应看到待裁短尾：{pending['recovery']}")
        check(pending["recovery"]["trimmed_bytes"] == 0, "探测不得裁尾")
        check(log.stat().st_size == size + len(SHORT_TAIL), "探测改写了日志")

        successor = Service(volume, port)
        new_writer = successor.start(10)
        check(log.stat().st_size == size, "裁尾后日志大小不符")
        successor.driver = Driver(port)
        live.driver = successor.driver
        deadline = time.monotonic() + 5
        while len([e for e in live.events if e["writer"] == new_writer]) < 4:
            check(time.monotonic() < deadline, "裁尾后没有新确认")
            time.sleep(0.02)
        stop_live(live)
        _, status = successor.driver.expect("volume")
        check(status["recovery"]["trimmed_bytes"] == len(SHORT_TAIL),
              f"接任者应裁去 {len(SHORT_TAIL)} 字节：{status['recovery']}")
        check(status["recovery"]["short_tail_bytes"] == len(SHORT_TAIL),
              "裁尾前看到的短尾字节应留作证据")
        result = reconcile(successor.driver, bodies, receipts, window,
                           before["checkpoint"], before["runs"])
        measured = timing([e for e in live.events if e["writer"] in {old_writer, new_writer}],
                          old_writer, new_writer)
        check(successor.stop() == 0, "接任者未正常退出")
        return {"scenario": "torn-tail", "short_bytes": len(SHORT_TAIL),
                "probe": {"exit": 0, "state": pending["state"],
                          "pending_trim": pending["recovery"]["short_tail_bytes"],
                          "trimmed_by_probe": pending["recovery"]["trimmed_bytes"]},
                "successor_recovery": status["recovery"],
                "timing": measured, "reconcile": result}
    finally:
        if service.process.poll() is None:
            service.stop()


def scenario_damaged(volume, port):
    service, driver, bodies, receipts, window, before = prepare(volume, port)
    try:
        live = start_live(driver)
        time.sleep(0.1)
        check(service.stop() == 0, "旧进程未正常退出")
        stop_live(live)
        log = active_log(volume)
        original = log.read_bytes()
        damaged = original[:-1] + bytes([original[-1] ^ 1])
        log.write_bytes(damaged)
        damaged_digest = hashlib.sha256(damaged).hexdigest()
        check(digest_file(log) == damaged_digest, "坏帧未写入")

        code, refused = probe(volume)
        check(code == 2, f"坏帧卷探测应返回 2：{code}")
        check(refused["state"] == "refused", f"坏帧卷状态应拒绝：{refused['state']}")
        check(refused["ready"] is False and refused["can_write"] is False,
              "坏帧卷不得被标记为可写")
        check("校验失败" in refused["detail"], f"拒绝原因应指向校验：{refused['detail']}")
        code, again = probe(volume)
        check(code == 2 and again["can_write"] is False, "第二次探测不得改变结论")
        check(digest_file(log) == damaged_digest, "只读探测改写了坏帧卷")

        successor = Service(volume, port, "--handover-wait", "2")
        successor.launch()
        output, error = successor.process.communicate(timeout=15)
        check(output == "", f"坏帧卷不应就绪：{output!r}")
        check(successor.process.returncode == 2, f"接任者应返回 2：{successor.process.returncode}")
        check("校验失败" in error, f"接任者拒绝原因应指向校验：{error.strip()}")
        check(digest_file(log) == damaged_digest, "接任失败改写了坏帧卷")
        code, waited = await_clear(volume, 0.2)
        check(code == 2 and waited["can_write"] is False, "拒绝卷的等待入口应返回故障")
        code, final = probe(volume)
        check(code == 2 and final["can_write"] is False, "坏帧卷最终仍不得可写")
        return {"scenario": "damaged", "probe": {"exit": 2, "state": refused["state"],
                                                  "can_write": refused["can_write"],
                                                  "detail": refused["detail"]},
                "successor": {"exit": successor.process.returncode, "ready": False},
                "bytes_preserved": len(damaged), "sha256": damaged_digest}
    finally:
        if service.process.poll() is None:
            service.stop()


SCENARIOS = {"normal": scenario_normal, "torn-tail": scenario_torn, "damaged": scenario_damaged}


def main():
    parser = argparse.ArgumentParser(description="在三份隔离演练卷上演示进程交接")
    parser.add_argument("case", choices=tuple(SCENARIOS) + ("all",), nargs="?", default="all")
    args = parser.parse_args()
    cases = list(SCENARIOS) if args.case == "all" else [args.case]
    results = []
    with TemporaryDirectory(prefix="gridshade-handover-") as scratch:
        for case in cases:
            volume = Path(scratch) / f"volume-{case}"
            port = free_port()
            results.append(SCENARIOS[case](volume, port))
    print(json.dumps({"results": results}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
