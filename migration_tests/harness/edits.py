"""迁移验证剧本共享的编辑与快照辅助。"""

DEVICE = "ridge-chip"
ROOT = f"detectors/{DEVICE}"


def point(x, y, plane="factory", action="mask", reason="晶格亮点"):
    return {"x": x, "y": y, "plane": plane, "action": action, "reason": reason}


def register(client, width=64, height=48):
    return client.call("detectors",
                       {"device": DEVICE, "label": "棱片探测器",
                        "width": width, "height": height}, status=201)


def edit(client, revision, request, edits, *, status=201):
    return client.call(f"{ROOT}/edits",
                       {"request": request, "expected": revision,
                        "edits": edits}, status=status)


def window(client, query="", *, status=200):
    return client.call(f"{ROOT}/window{query}", status=status)


def receipt(client, request):
    return client.call(f"{ROOT}/receipts/{request}")


def maintenance_done(client, kind):
    job = client.call("maintenance", {"kind": kind}, status=202)
    import time
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = client.call("volume")["maintenance"]
        if status and status["id"] == job["id"] and status["state"] == "done":
            return status
        assert not status or status["state"] != "failed", status
        time.sleep(0.01)
    raise RuntimeError("维护任务超时")


def full_window_snapshot(client):
    """两层窗口快照：现行全窗口 + 一个固定切面，逐点保留层叠来源。"""
    pin = client.call("pins", {}, status=201)
    live = window(client)
    pinned = window(client, f"?pin={pin['token']}")
    client.call(f"pins/{pin['token']}", method="DELETE")
    return {
        "seq": live["seq"],
        "counts": live["counts"],
        "points": [(p["x"], p["y"], p["source"], p["masked"], p["reason"])
                   for p in live["points"]],
        "pinned_seq": pinned["seq"],
        "pinned_points": [(p["x"], p["y"], p["source"], p["masked"])
                          for p in pinned["points"]],
    }
