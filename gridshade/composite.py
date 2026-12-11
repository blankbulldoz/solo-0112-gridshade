from .devices import require_device
from .keys import point_prefix
from .studio import state_digest
from .window import Window


def inspect(engine, device, query):
    with engine.view(query.get("pin")) as view:
        record = require_device(view, device)
        window = Window.from_query(query, record)
        stacks = {}
        for key, value in view.matching(point_prefix(device)):
            _, _, y, x, plane = key.split("/")
            x, y = int(x), int(y)
            if window.contains(x, y):
                stacks.setdefault((x, y), {})[plane] = value
        points = []
        for (x, y), stack in stacks.items():
            plane = "bench" if "bench" in stack else "factory"
            top = stack[plane]
            points.append({"x": x, "y": y, "source": plane, "masked": top["action"] == "mask",
                           "reason": top["reason"], "origin_revision": top["revision"], "layers": stack})
        points.sort(key=lambda point: (point["y"], point["x"]))
        bench = [{"x": point["x"], "y": point["y"], "action": point["layers"]["bench"]["action"],
                  "reason": point["layers"]["bench"]["reason"]}
                 for point in points if "bench" in point["layers"]]
        masked = sum(point["masked"] for point in points)
        return {"device": record, "seq": view.seq, "window": vars(window), "points": points,
                "bench_digest": state_digest(device, window, bench),
                "counts": {"masked": masked, "explicit_pass": len(points) - masked,
                           "unmarked": window.width * window.height - len(points)}}
