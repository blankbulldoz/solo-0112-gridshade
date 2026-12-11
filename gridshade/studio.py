"""Whole-window bench replacement.

A bench retest hands back one rectangle's worth of bench marks. Instead of
pushing those edits through the 128-point batch entry (which would let readers
observe a half-old, half-new window for a while), this module replaces the
whole window in a single journal transaction:

* every old bench mark inside the rectangle that the new record does not list
  is removed;
* every listed mark is written as the window's bench state;
* factory marks are never touched, so they keep participating in the window's
  composite decision (a removed bench pass can reveal a factory mask);
* bench marks outside the rectangle are untouched.

The transaction's precondition is a digest of the window's effective bench
state (returned as ``bench_digest`` by the window read entry). If that state
changed between the read and the commit, the swap is refused as a whole and
nothing is written. Because the precondition is scoped to the rectangle, an
independent edit outside the window neither blocks nor is blocked by the swap.
"""
import re

from .devices import require_device
from .encoding import digest, encode
from .errors import ServiceError
from .inputs import ident, integer, invalid, text
from .keys import device_key, point_key, point_prefix, receipt_key
from .receipts import retry
from .window import Window

# The largest detector is 512 × 512, but one request also has to fit the HTTP
# body limit and one durable frame. A 64 × 64 window can be listed completely.
MAX_MARKS = 4096
HEX = re.compile(r"[a-f0-9]{64}\Z")


def bench_state(view, device, window):
    """Effective bench marks inside ``window`` as of the view's cut."""
    state = []
    for key, row in view.latest_matching(point_prefix(device)):
        _, _, y, x, plane = key.split("/")
        x, y = int(x), int(y)
        if plane == "bench" and row.value is not None and window.contains(x, y):
            state.append({"x": x, "y": y, "action": row.value["action"], "reason": row.value["reason"]})
    return state


def state_digest(device, window, state):
    """Canonical digest of a window's bench state.

    Only the bench layer and the rectangle belong to the digest: factory marks
    and bench marks outside the window do not take part, so their edits never
    conflict with a whole-window swap. The order of ``state`` does not matter.
    """
    ordered = sorted(state, key=lambda mark: (mark["y"], mark["x"]))
    return digest(encode({
        "device": device,
        "x": window.x, "y": window.y, "width": window.width, "height": window.height,
        "bench": [[mark["y"], mark["x"], mark["action"], mark["reason"]] for mark in ordered],
    }))


def _window(body, device):
    for name in ("x", "y", "w", "h"):
        if name not in body:
            invalid("整窗换面须给出 x、y、w、h")
    x = integer(body.get("x"), 0, device["width"] - 1, "横坐标")
    y = integer(body.get("y"), 0, device["height"] - 1, "纵坐标")
    width = integer(body.get("w"), 1, device["width"] - x, "窗口宽度")
    height = integer(body.get("h"), 1, device["height"] - y, "窗口高度")
    return Window(x, y, width, height)


def normalize_marks(marks, window, device):
    """The new record lists the bench marks that must remain in the window."""
    if not isinstance(marks, list) or len(marks) > MAX_MARKS:
        invalid(f"换面记录须为 0 至 {MAX_MARKS} 个窗内台架标记")
    points = {}
    for mark in marks:
        if not isinstance(mark, dict):
            invalid("换面标记格式无效")
        x = integer(mark.get("x"), 0, device["width"] - 1, "横坐标")
        y = integer(mark.get("y"), 0, device["height"] - 1, "纵坐标")
        if not window.contains(x, y):
            invalid("换面标记须落在换面窗口内")
        if mark.get("plane", "bench") != "bench":
            invalid("整窗换面只登记台架层标记")
        action = mark.get("action")
        if action not in ("mask", "pass"):
            invalid("换面标记只可遮点或显式放行")
        if (y, x) in points:
            invalid("同一坐标在一次换面中只能出现一次")
        points[(y, x)] = {"x": x, "y": y, "plane": "bench", "action": action,
                          "reason": text(mark.get("reason"), "原因", 72)}
    return [points[key] for key in sorted(points)]


def swap(engine, device, body):
    request = ident(body.get("request"), "请求号")
    base = body.get("base")
    if not isinstance(base, str) or not HEX.fullmatch(base):
        invalid("基准摘要须为读取窗口时返回的 64 位 bench_digest")

    def prepare(view, seq):
        current = require_device(view, device)
        window = _window(body, current)
        marks = normalize_marks(body.get("marks"), window, current)
        binding = encode({
            "kind": "swap", "request": request, "base": base,
            "window": [window.x, window.y, window.width, window.height],
            "marks": [[mark["y"], mark["x"], mark["action"], mark["reason"]] for mark in marks],
        })
        signature = digest(binding)
        key = receipt_key(device, request)
        replay = retry(view, key, signature)
        if replay is not None:
            return {}, replay

        state = bench_state(view, device, window)
        current_base = state_digest(device, window, state)
        if current_base != base:
            raise ServiceError(
                409, "window_changed",
                "窗内台架状态在读取后已变动，整次换面未生效",
                {"base": current_base, "bench_points": len(state), "window": vars(window)},
            )

        revision = current["revision"] + 1
        listed = {(mark["y"], mark["x"]) for mark in marks}
        changes = {}
        cleared = 0
        for mark in state:
            if (mark["y"], mark["x"]) not in listed:
                changes[point_key(device, mark["x"], mark["y"], "bench")] = None
                cleared += 1
        for mark in marks:
            changes[point_key(device, mark["x"], mark["y"], "bench")] = {
                "action": mark["action"], "reason": mark["reason"], "revision": revision,
            }
        receipt = {
            "request": request, "kind": "swap", "revision": revision, "seq": seq,
            "changes": cleared + len(marks), "cleared": cleared, "written": len(marks),
            "window": vars(window), "base": base,
            "bench_digest": state_digest(device, window, marks), "sha256": signature,
        }
        changes[device_key(device)] = {**current, "revision": revision}
        changes[key] = receipt
        return changes, {**receipt, "replayed": False}

    return engine.write(prepare)
