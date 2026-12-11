from dataclasses import dataclass
from uuid import uuid4

from .disk import atomic_write
from .encoding import decode, digest, encode
from .errors import VolumeError
from .index import VersionIndex
from .rows import Row, order


@dataclass(frozen=True)
class Segment:
    ref: dict
    index: VersionIndex


def write_segment(root, rows):
    ordered = sorted(rows, key=order)
    data = encode([row.wire() for row in ordered])
    name = f"run-{uuid4().hex}.seg"
    atomic_write(root / name, data)
    return Segment({"name": name, "sha256": digest(data), "rows": len(ordered)}, VersionIndex(ordered))


def open_segment(root, ref, high):
    try:
        data = (root / ref["name"]).read_bytes()
        if digest(data) != ref["sha256"]:
            raise ValueError("摘要不符")
        rows = [Row.parse(item) for item in decode(data)]
        if len(rows) != ref["rows"] or any(row.seq > high for row in rows):
            raise ValueError("版本边界不符")
        if any(order(left) >= order(right) for left, right in zip(rows, rows[1:])):
            raise ValueError("行顺序异常")
        return Segment(ref, VersionIndex(rows))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise VolumeError(f"不可变段无效：{ref['name']}") from exc
