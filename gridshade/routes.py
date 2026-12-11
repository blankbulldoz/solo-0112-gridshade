from .composite import inspect
from .devices import list_devices, register
from .errors import ServiceError
from .inputs import ident
from .receipts import find_receipt
from .submission import submit
from .tracing import (get_order, get_usage, ingest_usage, list_orders, list_shifts,
                      list_usage, list_withdrawals, register_shift, trace)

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
            case "POST", ["detectors", device, "shifts"]:
                result = register_shift(engine, ident(device, "探测器编号"), body)
                return (200 if result.get("replayed") else 201), result
            case "GET", ["detectors", device, "shifts"]:
                return 200, list_shifts(engine, ident(device, "探测器编号"), query.get("pin"))
            case "POST", ["detectors", device, "usage"]:
                result = ingest_usage(engine, ident(device, "探测器编号"), body)
                return (200 if result["replayed"] else 201), result
            case "GET", ["detectors", device, "usage"]:
                return 200, list_usage(engine, ident(device, "探测器编号"), query.get("pin"))
            case "GET", ["detectors", device, "usage", record]:
                return 200, get_usage(engine, ident(device, "探测器编号"), ident(record, "使用记录号"),
                                      query.get("pin"))
            case "POST", ["detectors", device, "traces"]:
                result = trace(engine, ident(device, "探测器编号"), body)
                return (200 if result.get("replayed") else 201), result
            case "GET", ["detectors", device, "traces"]:
                return 200, list_orders(engine, ident(device, "探测器编号"), query.get("pin"))
            case "GET", ["detectors", device, "traces", order]:
                return 200, get_order(engine, ident(device, "探测器编号"), ident(order, "追溯工单号"),
                                      query.get("pin"))
            case "GET", ["detectors", device, "withdrawals"]:
                return 200, list_withdrawals(engine, ident(device, "探测器编号"), query.get("pin"))
            case "POST", ["pins"]:
                with engine.lock:
                    return 201, engine.pins.open(engine.seq)
            case "DELETE", ["pins", token]:
                with engine.lock:
                    return 200, engine.pins.release(token)
    raise ServiceError(404, "route_missing", "未找到入口")
