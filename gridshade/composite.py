from .devices import require_device
from .keys import point_prefix
from .window import Window


def collect(view, device, window):
    stacks = {}
    for key, value in view.matching(point_prefix(device)):
        _, _, y, x, plane = key.split("/")
        x, y = int(x), int(y)
        if window.contains(x, y):
            stacks.setdefault((x, y), {})[plane] = value
    points = []
    for x, y in sorted(stacks, key=lambda cell: (cell[1], cell[0])):
        stack = stacks[(x, y)]
        plane = "bench" if "bench" in stack else "factory"
        top = stack[plane]
        points.append({
            "x": x, "y": y, "source": plane, "masked": top["action"] == "mask", "action": top["action"],
            "reason": top["reason"], "origin_revision": top["revision"], "layers": stack,
        })
    masked = sum(point["masked"] for point in points)
    counts = {"masked": masked, "explicit_pass": len(points) - masked,
              "unmarked": window.width * window.height - len(points)}
    return points, counts


def inspect(engine, device, query):
    with engine.view(query.get("pin")) as view:
        record = require_device(view, device)
        window = Window.from_query(query, record)
        points, counts = collect(view, device, window)
        return {"device": record, "seq": view.seq, "window": window.wire(), "points": points, "counts": counts}
