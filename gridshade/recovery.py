from dataclasses import dataclass
from time import monotonic

from .errors import VolumeError
from .index import VersionIndex
from .journal import LOG_NAME, create_log, generations, log_path, scan, truncate_tail
from .manifest import NAME, SEGMENT_NAME, Manifest, open_manifest
from .segments import open_segment


@dataclass(frozen=True)
class Opened:
    manifest: Manifest
    segments: list
    active: VersionIndex
    generation: int
    high: int
    report: dict


def discard_obsolete(root, manifest):
    names = {ref["name"] for ref in manifest.refs}
    for entry in root.iterdir():
        name = entry.name
        log = LOG_NAME.fullmatch(name)
        before_checkpoint = log and int(log[1]) <= manifest.cutoff
        orphan = SEGMENT_NAME.fullmatch(name) and name not in names
        temporary = name == NAME + ".partial" or name.endswith(".partial") and SEGMENT_NAME.fullmatch(name[:-8])
        if before_checkpoint or orphan or temporary:
            entry.unlink(missing_ok=True)


def load_volume(root, repair=True, create=None):
    """Scan a volume; only a repairing writer may create or trim."""
    started = monotonic()
    if create is None:
        create = repair
    if not (root / NAME).exists():
        artifacts = {entry.name for entry in root.iterdir()} - {
            "owner.lock", "owner.note", NAME + ".partial", "journal-000000000001.wal"}
        initial_log = root / "journal-000000000001.wal"
        if artifacts or (initial_log.exists() and initial_log.stat().st_size):
            raise VolumeError("清单缺失，卷包含已存在的数据")
        if not create:
            raise VolumeError("清单尚未建立")
        if not initial_log.exists():
            create_log(root, 1)
        Manifest().publish(root)
    manifest = open_manifest(root)
    segments = [open_segment(root, ref, manifest.high) for ref in manifest.refs]
    logs = generations(root, manifest.cutoff)
    active = VersionIndex()
    high = manifest.high
    repaired = 0
    pending = 0
    for generation in logs:
        reader = scan(root, generation, generation == logs[-1])
        try:
            while True:
                rows = next(reader)
                if rows[0].seq != high + 1:
                    raise VolumeError("日志事务序号不连续")
                active.add(rows)
                high += 1
        except StopIteration as end:
            if end.value is not None:
                pending = log_path(root, generation).stat().st_size - end.value
                if repair:
                    repaired = truncate_tail(root, generation, end.value)
        finally:
            reader.close()
    if repair:
        discard_obsolete(root, manifest)
    return Opened(manifest, segments, active, logs[-1], high, {
        "checkpoint": manifest.high, "replayed": high - manifest.high,
        "trimmed_bytes": repaired, "short_tail_bytes": pending,
        "open_ms": round((monotonic() - started) * 1000, 2),
    })


def open_volume(root):
    """Open and repair a volume for writing."""
    return load_volume(root, repair=True)
