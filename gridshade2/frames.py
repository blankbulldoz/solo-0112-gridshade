"""v2 持久帧信封与 v1 兼容帧解析。

两代帧共用同一种 JSON 行负载（:class:`gridshade.rows.Row` 的线格式），
区别只在信封：

* ``GSW1``（v1）：``>4sII``，CRC32 校验负载；
* ``GSW2``（v2）：``>4sIBB32s``，BLAKE2b-256 摘要 + 标志位 + 负载长度。

接管期（``switch.json`` 为 ``takeover``）只允许追加 GSW1 帧，旧版服务
因此仍可回读同一日志；确认切换后新一代日志才允许出现 GSW2 帧。
"""

import hashlib
import struct
import zlib

from gridshade.encoding import decode, encode
from gridshade.errors import VolumeError
from gridshade.rows import Row

LEGACY_MAGIC = b"GSW1"
V2_MAGIC = b"GSW2"
MAX_FRAME = 256 * 1024

LEGACY_HEADER = struct.Struct(">4sII")
V2_HEADER = struct.Struct(">4sIBB32s")
# 标志位：目前仅保留最低位表示「段边界帧」，其余位必须为零。
FLAG_SEGMENT_BOUNDARY = 0x01
KNOWN_FLAGS = FLAG_SEGMENT_BOUNDARY


def _parse_rows(payload):
    try:
        rows = [Row.parse(item) for item in decode(payload)]
        if not rows or len({row.seq for row in rows}) != 1 or len({row.key for row in rows}) != len(rows):
            raise ValueError("提交帧序号或键无效")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise VolumeError("日志事务格式无效") from exc
    return rows


def pack_legacy(rows):
    """与 gridshade.frames.pack 字节一致，接管期复用 v1 信封。"""
    payload = encode([row.wire() for row in rows])
    if not 0 < len(payload) <= MAX_FRAME:
        raise ValueError("提交帧超出上限")
    return LEGACY_HEADER.pack(LEGACY_MAGIC, len(payload), zlib.crc32(payload)) + payload


def pack_v2(rows, flags=0):
    payload = encode([row.wire() for row in rows])
    if not 0 < len(payload) <= MAX_FRAME:
        raise ValueError("提交帧超出上限")
    if flags & ~KNOWN_FLAGS:
        raise ValueError("未知帧标志位")
    digest = hashlib.blake2b(payload, digest_size=32).digest()
    return V2_HEADER.pack(V2_MAGIC, len(payload), flags, 0, digest) + payload


def iter_transactions(stream, *, allow_short_tail, allowed_magics):
    """顺序解析日志帧。

    与 v1 的短帧裁剪约定一致：仅最后一代日志的末端允许短帧，前代短帧、
    未知魔数、校验失败或结构非法都拒绝开启。短帧发生时生成器返回当前
    流位置（有效字节偏移），由恢复层据此裁剪。
    """
    while True:
        start = stream.tell()
        prefix = stream.read(LEGACY_HEADER.size)
        if not prefix:
            return
        if len(prefix) < LEGACY_HEADER.size:
            if not allow_short_tail:
                raise VolumeError("已轮换日志包含短帧")
            return start
        magic = prefix[:4]
        if magic not in allowed_magics:
            raise VolumeError("日志帧代次不被当前卷状态允许")
        if magic == LEGACY_MAGIC:
            _magic, length, checksum = LEGACY_HEADER.unpack(prefix)
            if not 0 < length <= MAX_FRAME:
                raise VolumeError("日志帧头无效")
            payload = stream.read(length)
            if len(payload) == length:
                if zlib.crc32(payload) != checksum:
                    raise VolumeError("日志帧校验失败")
                yield _parse_rows(payload)
                continue
        else:
            rest = stream.read(V2_HEADER.size - LEGACY_HEADER.size)
            if len(rest) < V2_HEADER.size - LEGACY_HEADER.size:
                if not allow_short_tail:
                    raise VolumeError("已轮换日志包含短帧")
                return start
            _magic, length, flags, reserved, digest = V2_HEADER.unpack(prefix + rest)
            if reserved != 0 or flags & ~KNOWN_FLAGS or not 0 < length <= MAX_FRAME:
                raise VolumeError("v2 日志帧头无效")
            payload = stream.read(length)
            if len(payload) == length:
                if hashlib.blake2b(payload, digest_size=32).digest() != digest:
                    raise VolumeError("v2 日志帧摘要不符")
                yield _parse_rows(payload)
                continue
        if not allow_short_tail:
            raise VolumeError("已轮换日志包含短帧或不支持的帧")
        return start
