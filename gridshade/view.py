from heapq import merge


class View:
    def __init__(self, seq, indexes):
        self.seq = seq
        self.indexes = indexes

    def get(self, key):
        versions = (index.at(key, self.seq) for index in self.indexes)
        row = max((item for item in versions if item is not None), key=lambda item: item.seq, default=None)
        return None if row is None else row.value

    def matching(self, prefix, start=None):
        streams = [index.keys_from(prefix, start) for index in self.indexes]
        previous = None
        for key in merge(*streams):
            if key == previous:
                continue
            previous = key
            if start is not None and key <= start:
                continue
            value = self.get(key)
            if value is not None:
                yield key, value
