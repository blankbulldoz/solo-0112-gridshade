"""Reconstruct per-coordinate effective state at any historical cut.

A trace must decide from evidence that stays recheckable after background
flush/compaction, so every helper here derives its answer from the version
chains visible in one stable View rather than from any mutable cache.
"""
from bisect import bisect_right

from .keys import point_key


def full_chain(view, device, x, y, plane):
    """All committed rows of one plane/coordinate, oldest first."""
    key = point_key(device, x, y, plane)
    rows = []
    for index in view.indexes:
        rows.extend(index.chain(key))
    rows.sort(key=lambda row: row.seq)
    return rows


def row_at(rows, cut):
    """The row visible at ``cut`` (None means no mark had landed yet)."""
    index = bisect_right(rows, cut, key=lambda row: row.seq)
    return rows[index - 1] if index else None


def effective(view, device, x, y, cut):
    """Overlay factory and bench marks into the effective state at a cut."""
    factory = row_at(full_chain(view, device, x, y, "factory"), cut)
    bench = row_at(full_chain(view, device, x, y, "bench"), cut)
    if bench is not None and bench.value is not None:
        return {"plane": "bench", "row": bench, "factory": factory}
    if factory is not None and factory.value is not None:
        return {"plane": "factory", "row": factory, "factory": factory}
    return None


def pass_intervals(rows):
    """Commit-seq intervals during which a bench chain explicitly passes.

    Each interval is ``[pass_seq, end_seq)`` where ``end_seq`` is the seq of
    the later mask/remove row (or None for an interval still open at the head.
    """
    opened = None
    for row in rows:
        if row.value is None:
            if opened is not None:
                yield (opened, row.seq)
                opened = None
        elif row.value["action"] == "pass":
            opened = row.seq
        else:  # bench mask ends a pass (re-mask)
            if opened is not None:
                yield (opened, row.seq)
                opened = None
    if opened is not None:
        yield (opened, None)
