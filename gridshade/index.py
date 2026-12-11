from bisect import bisect_left, bisect_right


class VersionIndex:
    def __init__(self, rows=()):
        self._chains = {}
        self.count = 0
        self.add(rows)
        self._sorted = None

    def add(self, rows):
        for row in rows:
            self._chains.setdefault(row.key, []).append(row)
            self.count += 1
        self._sorted = None

    def at(self, key, seq):
        chain = self._chains.get(key, [])
        index = bisect_right(chain, seq, key=lambda row: row.seq)
        return chain[index - 1] if index else None

    def keys_from(self, prefix, start=None):
        if self._sorted is None:
            self._sorted = sorted(self._chains)
        if start is None:
            index = bisect_left(self._sorted, prefix)
        else:
            index = bisect_right(self._sorted, start)
        while index < len(self._sorted) and self._sorted[index].startswith(prefix):
            yield self._sorted[index]
            index += 1

    def rows(self):
        for chain in self._chains.values():
            yield from chain
