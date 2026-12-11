"""v2 HTTP 路由。

业务契约与 v1 完全一致（同一路径前缀、同一收据语义），仅卷状态接口
额外暴露格式代次，并新增只读的切换状态查询。
"""

from gridshade.composite import inspect
from gridshade.devices import list_devices, register
from gridshade.errors import ServiceError
from gridshade.inputs import ident
from gridshade.receipts import find_receipt
from gridshade.routes import PREFIX
from gridshade.submission import submit

from .switchmark import read_marker


def route_request(engine, maintenance, method, path, query, body):
    if path.startswith(PREFIX):
        match method, path[len(PREFIX):].split("/"):
            case "GET", ["volume"]:
                return 200, {**engine.status(), "maintenance": maintenance.status()}
            case "GET", ["switch"]:
                marker = read_marker(engine.root)
                return 200, {
                    "switch_state": marker.state if marker else "legacy",
                    "marker": marker.wire() if marker else None,
                    "frame_magic": engine.journal.frame_magic.decode(),
                }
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
                return 200, find_receipt(engine, ident(device, "探测器编号"),
                                         ident(request, "请求号"))
            case "POST", ["pins"]:
                with engine.lock:
                    return 201, engine.pins.open(engine.seq)
            case "DELETE", ["pins", token]:
                with engine.lock:
                    return 200, engine.pins.release(token)
    raise ServiceError(404, "route_missing", "未找到入口")
