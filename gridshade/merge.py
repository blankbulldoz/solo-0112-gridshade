from itertools import groupby

from .rows import order


def compact_rows(segments, horizon):
    # Keep one predecessor at the floor and all versions that later cuts may see.
    ordered = sorted((row for segment in segments for row in segment.index.rows()), key=order)
    for _, chain in groupby(ordered, key=lambda row: row.key):
        predecessor = None
        for row in chain:
            if row.seq <= horizon:
                predecessor = row
            else:
                if predecessor is not None and predecessor.value is not None:
                    yield predecessor
                predecessor = None
                yield row
        if predecessor is not None and predecessor.value is not None:
            yield predecessor
