from .composite import inspect
from .devices import list_devices, register
from .errors import ServiceError
from .inputs import ident, text
from .pins import MISSING
from .receipts import find_receipt
from .retention import (
    create as retain, destroy as release_retention, find as find_retention,
    names as retained_names, records as retained_records,
)
from .submission import submit

PREFIX = "/gridshade/v1/"


def _open_pin(engine, body):
    """An unnamed pin lives in this process; a named pin is durable in the journal."""
    if body.get("name") is not None:
        result = retain(engine, body)
        return {**result, "token": result["name"]}
    with engine.lock:
        return engine.pins.open(engine.seq)


def _release(engine, token):
    """An unnamed token releases this process; a name deletes the durable view."""
    with engine.lock:
        live = engine.pins.lookup(token) is not MISSING
    try:
        if live:
            with engine.lock:
                return engine.pins.release(token)
        return release_retention(engine, text(token, "留存名字", 48))
    except ServiceError as exc:
        if exc.status == 404:
            raise ServiceError(404, "pin_missing", "固定复核已释放或属于上一次运行") from exc
        raise


def route_request(engine, maintenance, method, path, query, body):
    if path.startswith(PREFIX):
        match method, path[len(PREFIX):].split("/"):
            case "GET", ["volume"]:
                return 200, {**engine.status(), "maintenance": maintenance.status()}
            case "POST", ["maintenance"]:
                return 202, maintenance.request(body.get("kind"))
            case "GET", ["detectors"]:
                return 200, list_devices(engine, query.get("pin"))
            case "POST", ["detectors"]:
                return 201, register(engine, body)
            case "GET", ["detectors", device, "window"]:
                return 200, inspect(engine, ident(device, "探测器编号"), query)
            case "POST", ["detectors", device, "edits"]:
                result = submit(engine, ident(device, "探测器编号"), body)
                return (200 if result["replayed"] else 201), result
            case "GET", ["detectors", device, "receipts", request]:
                return 200, find_receipt(engine, ident(device, "探测器编号"), ident(request, "请求号"))
            case "POST", ["pins"]:
                return 201, _open_pin(engine, body)
            case "DELETE", ["pins", token]:
                return 200, _release(engine, token)
            case "GET", ["retentions"]:
                with engine.view() as view:
                    return 200, {"seq": view.seq, "retained": retained_records(view), "names": retained_names(view)}
            case "POST", ["retentions"]:
                return 201, retain(engine, body)
            case "GET", ["retentions", name]:
                return 200, find_retention(engine, text(name, "留存名字", 48))
            case "DELETE", ["retentions", name]:
                return 200, release_retention(engine, text(name, "留存名字", 48))
    raise ServiceError(404, "route_missing", "未找到入口")
