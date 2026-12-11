from .errors import ServiceError
from .inputs import ident, integer, text
from .keys import device_key


def require_device(view, device):
    record = view.get(device_key(device))
    if record is None:
        raise ServiceError(404, "device_missing", "该视图内没有此探测器")
    return record


def register(engine, body):
    device = ident(body.get("device"), "探测器编号")
    label = text(body.get("label"), "名称", 48)
    width = integer(body.get("width"), 1, 512, "宽度")
    height = integer(body.get("height"), 1, 512, "高度")

    def prepare(view, seq):
        key = device_key(device)
        record = {"device": device, "label": label, "width": width, "height": height, "revision": 0}
        if view.get(key) is not None:
            raise ServiceError(409, "device_exists", "该探测器编号已登记")
        return {key: record}, {**record, "seq": seq}

    return engine.write(prepare)


def list_devices(engine, token=None):
    with engine.view(token) as view:
        return {"seq": view.seq, "devices": [value for _, value in view.matching("device/")]}
