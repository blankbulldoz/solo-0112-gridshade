"""经真实 HTTP 入口驱动流量：登记、串行批量提交、维护期间并发提交。"""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from .dataset import DEVICE, build_dataset


def register_and_fill(client, ledger, *, phase_prefix):
    """登记探测器并串行提交固定数据集，返回提交后的探测器修订。"""
    code, body = client.call("detectors", {
        "device": DEVICE, "label": "棱片探测器-恢复验证",
        "width": build_dataset().width, "height": build_dataset().height,
    })
    assert code == 201, body
    ledger.record(request="<register>", revision=0, seq=body["seq"], changes=1,
                  sha256=None, replayed=False, body=body, phase=f"{phase_prefix}/register")

    dataset = build_dataset()
    for commit in dataset.commits:
        code, body = client.call(
            f"detectors/{DEVICE}/edits",
            {"request": commit.request, "expected": commit.expected, "edits": commit.edits},
        )
        assert code == 201, (commit.request, code, body)
        ledger.record(request=commit.request, revision=body["revision"], seq=body["seq"],
                      changes=body["changes"], sha256=body["sha256"], replayed=False,
                      body={"request": commit.request, "expected": commit.expected,
                            "edits": commit.edits},
                      phase=f"{phase_prefix}/{commit.note}")
    return dataset, body["revision"]


def full_window(client, pin=None):
    query = "?x=0&y=0&w=64&h=64" + (f"&pin={pin}" if pin else "")
    code, body = client.call(f"detectors/{DEVICE}/window{query}")
    assert code == 200, body
    return body


def point_lookup(window, x, y, plane):
    for point in window["points"]:
        if point["x"] == x and point["y"] == y:
            return point["layers"].get(plane)
    return None


def wait_job(client, job_id, timeout=10.0):
    deadline = monotonic() + timeout
    last = None
    while monotonic() < deadline:
        code, body = client.call("volume")
        assert code == 200, body
        job = body["maintenance"]
        last = job
        if job and job["id"] == job_id and job["state"] in {"done", "failed"}:
            return job
        sleep(0.005)
    raise RuntimeError(f"维护任务未结束: {last}")


def concurrent_writers_during(client, ledger, revision_start, *, count, phase, job_starter):
    """在维护任务运行期间并发提交 count 笔，链式修订避免前置冲突。

    每笔请求号独立、各写不同坐标；一个赢、其余应得 409 stale_revision，
    赢家之后冲突方以最新修订串行重提到各自独立坐标，
    因此 count 个坐标最终全部落库，终态新增遮点数恒为 count。
    """
    from .dataset import concurrent_point, edit

    results = {"won": [], "stale": []}

    def one(serial):
        body = {
            "request": f"{phase}-parallel-{serial:02d}",
            "expected": revision_start,
            "edits": [edit(*concurrent_point(serial), "bench", "mask", f"并发写入 {serial}")],
        }
        return serial, body, client.call(f"detectors/{DEVICE}/edits", body)

    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(one, serial) for serial in range(count)]
        job_id = job_starter()
        settled = [future.result() for future in futures]

    revision = revision_start
    won_revision = revision_start
    bodies = {}
    for serial, request_body, (code, body) in settled:
        bodies[serial] = request_body
        if code == 201:
            results["won"].append(serial)
            ledger.record(request=request_body["request"], revision=body["revision"],
                          seq=body["seq"], changes=body["changes"], sha256=body["sha256"],
                          replayed=False, body=request_body, phase=f"{phase}/concurrent-won")
            revision = body["revision"]
            won_revision = body["revision"]
        elif code is None:
            # 急停发生在 fsync 之后、回复到达之前：事务可能已生效，
            # 不记入客户账本，恢复后凭请求号重投核对（规格允许的唯一歧义面）。
            results.setdefault("lost_reply", []).append(serial)
        else:
            assert code == 409 and body["code"] == "stale_revision", (serial, code, body)
            results["stale"].append(serial)
    assert len(results["won"]) + len(results.get("lost_reply", [])) >= 1, results
    results["bodies"] = bodies
    return results, revision, won_revision


def retry_stale_writers(client, ledger, revision_start, stale_serials, *, phase):
    """冲突方在恢复后以最新修订串行重提到各自独立坐标。"""
    from .dataset import concurrent_point, edit
    revision = revision_start
    for serial in stale_serials:
        body = {
            "request": f"{phase}-retry-{serial:02d}",
            "expected": revision,
            "edits": [edit(*concurrent_point(serial), "bench", "mask", f"并发冲突后重提 {serial}")],
        }
        code, reply = client.call(f"detectors/{DEVICE}/edits", body)
        assert code == 201, (serial, code, reply)
        ledger.record(request=body["request"], revision=reply["revision"], seq=reply["seq"],
                      changes=reply["changes"], sha256=reply["sha256"], replayed=False,
                      body=body, phase=f"{phase}/concurrent-retry")
        revision = reply["revision"]
    return revision
