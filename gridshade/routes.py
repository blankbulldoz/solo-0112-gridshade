from .approvals import approvals, approve, current, enable, read_approval, read_enablement
from .composite import inspect
from .devices import list_devices, register
from .errors import ServiceError
from .inputs import ident
from .receipts import find_receipt
from .submission import submit

PREFIX = "/gridshade/v1/"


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
            case "GET", ["detectors", device, "approvals"]:
                return 200, approvals(engine, ident(device, "探测器编号"), query.get("pin"))
            case "GET", ["detectors", device, "approvals", request]:
                return 200, read_approval(engine, ident(device, "探测器编号"), ident(request, "请求号"))
            case "POST", ["detectors", device, "approvals"]:
                result = approve(engine, ident(device, "探测器编号"), body)
                return (200 if result["replayed"] else 201), result
            case "GET", ["detectors", device, "enablement"]:
                return 200, current(engine, ident(device, "探测器编号"))
            case "POST", ["detectors", device, "enablements"]:
                result = enable(engine, ident(device, "探测器编号"), body)
                return (200 if result["replayed"] else 201), result
            case "GET", ["detectors", device, "enablements", request]:
                return 200, read_enablement(engine, ident(device, "探测器编号"), ident(request, "请求号"))
            case "POST", ["pins"]:
                with engine.lock:
                    return 201, engine.pins.open(engine.seq)
            case "DELETE", ["pins", token]:
                with engine.lock:
                    return 200, engine.pins.release(token)
    raise ServiceError(404, "route_missing", "未找到入口")
