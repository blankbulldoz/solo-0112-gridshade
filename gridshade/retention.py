from .encoding import digest, encode
from .errors import ServiceError
from .inputs import invalid, text
from .keys import retention_key, retention_prefix


# A retained view is a durable row in the same journal as every edit, so a reopen
# replays it together with the cuts it pins. It is independent of the process
# token and survives release of the review token, flushes and compaction, until
# its own deletion row is compacted away.

def records(view):
    return [value for _, value in view.matching(retention_prefix()) if value is not None]


def names(view):
    return sorted(value["name"] for value in records(view))


def validate(value):
    name = text(value, "留存名字", 48)
    if "/" in name:
        invalid("留存名字不能包含斜线")
    return name


def require(view, name):
    value = view.get(retention_key(name))
    if value is None:
        raise ServiceError(404, "retention_missing", "该留存项已删除或属于上一次运行")
    return value


def create(engine, body):
    name = validate(body.get("name"))
    device = body.get("device")
    if device is not None:
        device = validate(device)
    window = body.get("window")
    if window is not None:
        if not isinstance(window, dict):
            invalid("窗口参数无效")
        window = {axis: window.get(axis) for axis in ("x", "y", "w", "h")}
        if any(type(value) is not int for value in window.values()):
            invalid("窗口参数须为整数")

    def prepare(view, seq):
        if view.get(retention_key(name)) is not None:
            raise ServiceError(409, "retention_exists", "该留存名字已被使用")
        value = {"name": name, "seq": seq, "device": device, "window": window}
        return {retention_key(name): value}, {**value, "replayed": False}

    return engine.write(prepare)


def find(engine, name):
    with engine.view() as view:
        return require(view, name)


def destroy(engine, name):
    def prepare(view, seq):
        current = require(view, name)
        return {retention_key(name): None}, {**current, "released": True}

    return engine.write(prepare)


def horizon(values, current):
    """Oldest retained cut that compaction must keep readable."""
    return min((value["seq"] for value in values), default=current)
