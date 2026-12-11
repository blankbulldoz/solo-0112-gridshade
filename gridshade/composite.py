from .devices import require_device
from .errors import ServiceError
from .keys import point_prefix, retention_key
from .window import Window


def inspect(engine, device, query):
    name = query.get("retain") or query.get("pin")
    with engine.held_view(query.get("pin") or name) as view:
        record = require_device(view, device)
        stored = view.get(retention_key(name)) if name is not None else None
        if name is not None and stored is not None and stored.get("device") not in (None, device):
            raise ServiceError(404, "retention_missing", "该留存项不属于此探测器")
        window = Window.from_query(replay_query(query, stored or {}), record)
        return render(view, record, window, stored)


def replay_query(query, stored):
    """Explicit rectangle parameters win; otherwise replay the captured window."""
    captured = stored.get("window")
    if not captured or any(axis in query for axis in ("x", "y", "w", "h")):
        return query
    return dict(captured)


def render(view, record, window, stored=None):
    stacks = {}
    for key, value in view.matching(point_prefix(record["device"])):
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
    masked = sum(point["masked"] for point in points)
    result = {"device": record, "seq": view.seq, "window": vars(window), "points": points,
              "counts": {"masked": masked, "explicit_pass": len(points) - masked,
                         "unmarked": window.width * window.height - len(points)}}
    if stored is not None:
        result["retained"] = stored
    return result
