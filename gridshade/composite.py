from collections import OrderedDict
from secrets import token_urlsafe

from .devices import require_device
from .errors import ServiceError
from .inputs import integer
from .keys import point_prefix
from .view import View
from .window import Window

PAGE_LIMIT = 256
RETAINED_PAGES = 2
WINDOW_FIELDS = ("x", "y", "w", "h")


def _coordinates(key):
    _, _, y, x, plane = key.split("/")
    return int(x), int(y), plane


def _compose(x, y, stack):
    plane = "bench" if "bench" in stack else "factory"
    top = stack[plane]
    return {"x": x, "y": y, "source": plane, "masked": top["action"] == "mask",
            "reason": top["reason"], "origin_revision": top["revision"],
            "layers": {name: dict(value) for name, value in stack.items()}}


def collect(view, device, window, start=None, limit=None):
    """Assemble marked coordinates above ``start`` in window order.

    Rows come from one immutable view, so every page observes the same cut.
    At most ``limit`` points are built; the returned cursor is the last row
    folded into the page, and ``more`` reports whether another point follows.
    """
    points = []
    cursor = start
    group = None
    more = False
    for key, value in view.matching(point_prefix(device), start):
        x, y, plane = _coordinates(key)
        if group is not None and (x, y) == (group[0], group[1]):
            group[2][plane] = value
            group[3] = key
            continue
        if group is not None:
            # Close the previous coordinate before starting the next one.  The
            # cursor only moves over coordinates fully folded into this page.
            if limit is not None and len(points) >= limit:
                more = True
                break
            points.append(_compose(group[0], group[1], group[2]))
            cursor = group[3]
            group = None
        if not window.contains(x, y):
            cursor = key
            continue
        group = [x, y, {plane: value}, key]
    else:
        if group is not None:
            if limit is not None and len(points) >= limit:
                more = True
            else:
                points.append(_compose(group[0], group[1], group[2]))
                cursor = group[3]
    return points, cursor, more


class Traversal:
    """One ordered read of a rectangle, pinned to the cut of its first page."""

    def __init__(self, record, window, seq, revision, indexes, limit, pin):
        self.device = record["device"]
        self.record = record
        self.window = window
        self.seq = seq
        self.revision = revision
        self.indexes = tuple(indexes)
        self.limit = limit
        self.pin = pin
        self.start = None
        self.next_token = None
        self.pages = 0
        self.marked = 0
        self.masked = 0
        self.explicit_pass = 0
        self.done = False
        self.cache = OrderedDict()

    def view(self):
        return View(self.seq, self.indexes)

    def retained_points(self):
        return sum(len(page["points"]) for page in self.cache.values())

    def summary(self):
        return {"device": self.device, "cut": self.seq, "revision": self.revision,
                "window": vars(self.window), "pages": self.pages, "done": self.done,
                "page_limit": self.limit, "retained_pages": len(self.cache),
                "retained_points": self.retained_points()}


class Traversals:
    """In-process continuation identities; nothing about them survives restart."""

    def __init__(self):
        self._states = []
        self._tokens = {}
        self.completed = 0

    def active(self):
        return [state for state in self._states if not state.done]

    def metrics(self):
        return {"active": len(self.active()), "total": self.completed + len(self._states),
                "retained_pages": sum(len(state.cache) for state in self._states),
                "retained_points": sum(state.retained_points() for state in self._states),
                "retained_pages_per_traversal": RETAINED_PAGES,
                "items": [state.summary() for state in self._states if not state.done]}

    def open(self, record, window, view, limit, pin):
        state = Traversal(record, window, view.seq, record["revision"], view.indexes, limit, pin)
        self.completed += sum(1 for old in self._states if old.done)
        self._states = [old for old in self._states if not old.done]
        self._states.append(state)
        return state

    def resume(self, token):
        state = self._tokens.get(token) if isinstance(token, str) else None
        if state is None:
            raise ServiceError(404, "cursor_missing", "续读标识无效、属于上一次运行或已被放弃")
        return state

    def issue(self, state):
        if state.done:
            # A finished traversal holds no assembled coordinates and accepts
            # no further continuation identities; its page tokens are retired.
            self.finish(state)
            return None
        token = token_urlsafe(18)
        state.next_token = token
        self._tokens[token] = state
        return token

    def finish(self, state):
        for token in [token for token, owner in self._tokens.items() if owner is state]:
            del self._tokens[token]
        state.cache.clear()
        state.next_token = None

    def discard(self, state):
        """Forget a traversal whose bound fixed cut has been released."""
        self.finish(state)
        state.done = True
        if state in self._states:
            self._states.remove(state)
            self.completed += 1

    def retain(self, state, consumed, page):
        if consumed is None or state.done:
            return
        state.cache[consumed] = page
        while len(state.cache) > RETAINED_PAGES:
            # Only the newest token plus the retained pages accept resumes.
            evicted, _ = state.cache.popitem(last=False)
            self._tokens.pop(evicted, None)

    def abandon_pin(self, pin):
        """A released fixed cut abandons every read that depended on it."""
        for state in [state for state in self._states if state.pin == pin]:
            self.discard(state)


def _page(state, points, more):
    state.pages += 1
    state.marked += len(points)
    masked = sum(point["masked"] for point in points)
    state.masked += masked
    state.explicit_pass += len(points) - masked
    state.done = not more
    page = {"device": state.record, "seq": state.seq, "cut": state.seq,
            "revision": state.revision, "window": vars(state.window),
            "points": points, "done": state.done,
            "page": {"number": state.pages, "returned": len(points), "limit": state.limit,
                     "has_more": more},
            "cumulative": {"pages": state.pages, "marked": state.marked,
                           "masked": state.masked, "explicit_pass": state.explicit_pass}}
    if state.done:
        area = state.window.width * state.window.height
        page["total"] = {"marked": state.marked, "masked": state.masked,
                         "explicit_pass": state.explicit_pass, "unmarked": area - state.marked}
    return page


def _next(engine, state, token):
    cached = state.cache.get(token)
    if cached is not None:
        return dict(cached)
    if state.done or state.next_token is None:
        raise ServiceError(409, "cursor_finished", "该续读已经完成")
    if token != state.next_token:
        raise ServiceError(409, "cursor_stale", "续读标识已被更新的批次取代")
    points, cursor, more = collect(state.view(), state.device, state.window, state.start, state.limit)
    page = _page(state, points, more)
    state.start = cursor
    engine.traversals.retain(state, token, page)
    page["cursor"] = engine.traversals.issue(state)
    return page


def _begin(engine, device, query, pin):
    with engine.view(pin) as view:
        record = require_device(view, device)
        window = Window.from_query(query, record)
        try:
            limit = int(query["limit"])
        except ValueError:
            limit = None
        limit = integer(limit, 1, PAGE_LIMIT, "每批坐标数")
        state = engine.traversals.open(record, window, view, limit, pin)
        points, cursor, more = collect(view, device, window, None, limit)
        page = _page(state, points, more)
        state.start = cursor
        page["cursor"] = engine.traversals.issue(state)
        return page


def _resume(engine, query, device, pin):
    token = query.get("cursor")
    if not isinstance(token, str):
        raise ServiceError(400, "invalid_input", "续读标识须为字符串")
    if "limit" in query:
        raise ServiceError(400, "invalid_input", "续读沿用首批确定的每批坐标数")
    state = engine.traversals.resume(token)
    if state.device != device:
        raise ServiceError(409, "cursor_mismatch", "续读标识绑定另一个探测器")
    if any(name in query for name in WINDOW_FIELDS):
        if Window.from_query(query, state.record) != state.window:
            raise ServiceError(409, "cursor_mismatch", "续读标识绑定另一个窗口")
    if pin != state.pin:
        raise ServiceError(409, "cursor_mismatch", "续读标识绑定另一个固定切面")
    if state.pin is not None:
        engine.pins.position(state.pin, engine.seq)
    return _next(engine, state, token)


def inspect(engine, device, query):
    pin = query.get("pin")
    if "cursor" in query:
        with engine.lock:
            return _resume(engine, query, device, pin)
    if "limit" in query:
        with engine.lock:
            return _begin(engine, device, query, pin)
    with engine.view(pin) as view:
        record = require_device(view, device)
        window = Window.from_query(query, record)
        points, _, _ = collect(view, device, window)
        points.sort(key=lambda point: (point["y"], point["x"]))
        masked = sum(point["masked"] for point in points)
        return {"device": record, "seq": view.seq, "window": vars(window), "points": points,
                "counts": {"masked": masked, "explicit_pass": len(points) - masked,
                           "unmarked": window.width * window.height - len(points)}}
