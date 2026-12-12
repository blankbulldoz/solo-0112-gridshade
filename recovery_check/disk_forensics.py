"""卷上证据采集：不经过服务，直接读取 POSIX 卷文件。

值班员据此区分“发布前/发布后”急停：
- catalog.json 的 high/cutoff/runs 是唯一的发布检查点；
- journal-*.wal 的代数与帧（含短帧）是日志侧证据；
- run-*.seg 是锁外生成的不可变段（发布前可能已存在但未被清单引用）。
"""
import hashlib
import json
import zlib
from pathlib import Path

from gridshade.frames import HEADER, MAGIC
from gridshade.encoding import decode
from gridshade.rows import Row

JOURNAL_GLOB = "journal-*.wal"
SEGMENT_GLOB = "run-*.seg"


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_journal(path):
    """逐帧解析一份日志，短帧与校验坏帧单独标记而不是抛出（取证只读）。"""
    path = Path(path)
    raw = path.read_bytes()
    frames = []
    offset = 0
    index = 0
    while offset < len(raw):
        start = offset
        if len(raw) - offset < HEADER.size:
            frames.append({"kind": "short", "start": start, "bytes": len(raw) - start, "seq": None})
            break
        magic, length, checksum = HEADER.unpack(raw[offset:offset + HEADER.size])
        header_ok = magic == MAGIC and 0 < length <= 256 * 1024
        if not header_ok:
            frames.append({"kind": "bad-header", "start": start, "bytes": len(raw) - start, "seq": None})
            break
        frame_end = offset + HEADER.size + length
        if frame_end > len(raw):
            frames.append({"kind": "short", "start": start, "bytes": len(raw) - start,
                           "declared_length": length, "seq": None})
            break
        payload = raw[offset + HEADER.size:frame_end]
        crc_ok = zlib.crc32(payload) == checksum
        seq = None
        rows = None
        if crc_ok:
            try:
                parsed = [Row.parse(item) for item in decode(payload)]
                seq = parsed[0].seq if parsed else None
                rows = len(parsed)
            except (TypeError, ValueError, UnicodeError):
                crc_ok = False
        frames.append({"kind": "complete" if crc_ok else "checksum-bad", "start": start,
                       "bytes": frame_end - start, "seq": seq,
                       "crc_ok": crc_ok, "rows": rows})
        offset = frame_end
        index += 1
    seqs = [frame["seq"] for frame in frames if frame["kind"] == "complete" and frame["seq"] is not None]
    return {
        "name": path.name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        "frames": frames, "complete_seqs": seqs,
        "parsed_transactions": len(seqs),
    }


def read_catalog(volume):
    path = Path(volume) / "catalog.json"
    if not path.exists():
        return None
    return decode(path.read_bytes())


def list_segments(volume):
    result = []
    for path in sorted(Path(volume).glob(SEGMENT_GLOB)):
        data = path.read_bytes()
        result.append({"name": path.name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return result


def snapshot(volume):
    volume = Path(volume)
    files = {}
    for path in sorted(volume.iterdir()):
        if path.is_file():
            files[path.name] = {"size": path.stat().st_size, "sha256": _sha256(path)}
    journals = [parse_journal(path) for path in sorted(volume.glob(JOURNAL_GLOB))]
    return {
        "files": files,
        "catalog": read_catalog(volume),
        "segments": list_segments(volume),
        "journals": journals,
        "crash_markers": sorted(p.name for p in volume.glob("crash-*.json")),
    }


def materialized_rows(volume):
    """按事务序号汇总卷上全部可读行（完整 WAL 帧 + 不可变段），取证只读。

    返回 {seq: [Row, ...]}；短帧/坏帧不产出任何行，与服务端恢复语义一致。
    """
    from gridshade.rows import Row
    volume = Path(volume)
    grouped = {}

    def absorb(rows):
        for row in rows:
            grouped.setdefault(row.seq, []).append(row)

    for journal in sorted(volume.glob(JOURNAL_GLOB)):
        raw = journal.read_bytes()
        offset = 0
        while offset < len(raw):
            if len(raw) - offset < HEADER.size:
                break
            magic, length, checksum = HEADER.unpack(raw[offset:offset + HEADER.size])
            if magic != MAGIC or not 0 < length <= 256 * 1024:
                break
            frame_end = offset + HEADER.size + length
            if frame_end > len(raw):
                break
            payload = raw[offset + HEADER.size:frame_end]
            if zlib.crc32(payload) == checksum:
                try:
                    absorb(Row.parse(item) for item in decode(payload))
                except (TypeError, ValueError, UnicodeError):
                    pass
            offset = frame_end

    for segment in sorted(volume.glob(SEGMENT_GLOB)):
        try:
            absorb(Row.parse(item) for item in decode(segment.read_bytes()))
        except (TypeError, ValueError, UnicodeError):
            pass
    return grouped

