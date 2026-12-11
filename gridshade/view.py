class View:
    def __init__(self, seq, indexes):
        self.seq = seq
        self.indexes = indexes

    def row(self, key):
        versions = (index.at(key, self.seq) for index in self.indexes)
        return max((item for item in versions if item is not None), key=lambda item: item.seq, default=None)

    def get(self, key):
        row = self.row(key)
        return None if row is None else row.value

    def matching(self, prefix):
        keys = {key for index in self.indexes for key in index.keys_from(prefix)}
        for key in sorted(keys):
            value = self.get(key)
            if value is not None:
                yield key, value

    def latest_matching(self, prefix):
        """Yield the effective row of every key, including tombstones as None values."""
        keys = {key for index in self.indexes for key in index.keys_from(prefix)}
        for key in sorted(keys):
            row = self.row(key)
            if row is not None:
                yield key, row
