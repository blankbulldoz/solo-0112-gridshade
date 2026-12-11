import struct
import zlib

from .encoding import decode, encode
from .errors import VolumeError
from .rows import Row

MAGIC = b"GSW1"
HEADER = struct.Struct(">4sII")
# A whole-window replacement publishes its receipt, the region transition and up
# to 512 × 512 sparse marks (or their removals) in one frame, so the journal frame
# limit covers the largest registered geometry, not just one edit batch.
MAX_FRAME = 6 * 1024 * 1024


def pack(rows):
    payload = encode([row.wire() for row in rows])
    if not 0 < len(payload) <= MAX_FRAME:
        raise ValueError("提交帧超出上限")
    return HEADER.pack(MAGIC, len(payload), zlib.crc32(payload)) + payload


def transactions(stream, *, allow_short_tail):
    while True:
        start = stream.tell()
        header = stream.read(HEADER.size)
        if not header:
            return
        if len(header) == HEADER.size:
            magic, length, checksum = HEADER.unpack(header)
            if magic != MAGIC or not 0 < length <= MAX_FRAME:
                raise VolumeError("日志帧头无效")
            payload = stream.read(length)
            if len(payload) == length:
                if zlib.crc32(payload) != checksum:
                    raise VolumeError("日志帧校验失败")
                try:
                    rows = [Row.parse(item) for item in decode(payload)]
                    if not rows or len({row.seq for row in rows}) != 1 or len({row.key for row in rows}) != len(rows):
                        raise ValueError("提交帧序号或键无效")
                except (TypeError, ValueError, UnicodeError) as exc:
                    raise VolumeError("日志事务格式无效") from exc
                yield rows
                continue
        if not allow_short_tail:
            raise VolumeError("已轮换日志包含短帧")
        stream.seek(start)
        return
