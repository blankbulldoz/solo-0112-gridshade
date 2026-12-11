from secrets import token_urlsafe

from .errors import ServiceError

MISSING = object()


class Pins:
    """Process-local review tokens; released or lost on the next process."""

    limit = 32

    def __init__(self):
        self._positions = {}

    def open(self, seq):
        if len(self._positions) >= self.limit:
            raise ServiceError(409, "pin_limit", "固定复核位已满，请先释放旧视图")
        token = token_urlsafe(20)
        self._positions[token] = seq
        return {"token": token, "seq": seq}

    def resolve(self, token, current):
        if token is None:
            return current
        if token not in self._positions:
            raise ServiceError(404, "pin_missing", "固定复核已释放或属于上一次运行")
        return self._positions[token]

    def lookup(self, token, current=MISSING):
        if token is None:
            return current
        return self._positions.get(token, MISSING)

    def release(self, token):
        seq = self.resolve(token, None)
        del self._positions[token]
        return {"seq": seq, "released": True}

    def horizon(self, current):
        return min(self._positions.values(), default=current)

    def entries(self):
        return sorted(self._positions.values())
