"""v2 刷段与后台压实。

临界区结构与 v1 一致：锁内换下一代日志并冻结内存层，锁外排序生成不可变
段，清单原子发布后才回收已覆盖日志。差异有两处：

1. 写日志使用 :class:`gridshade2.journal.Journal2`，帧信封跟随卷状态；
2. 确认切换后的清单以 ``format: 2`` 发布，接管期保持 ``format: 1``。
"""

from gridshade.index import VersionIndex
from gridshade.merge import compact_rows
from gridshade.recovery import discard_obsolete
from gridshade.segments import write_segment

from .journal import Journal2, create_log
from .manifest import CURRENT_FORMAT, LEGACY_FORMAT, Manifest2
from .switchmark import TAKEOVER


def flush(engine):
    with engine.lock:
        if engine.blocked:
            raise OSError("卷出现未确认写入")
        if not engine.active.count:
            return {"written_rows": 0}
        generation = engine.journal.generation
        high = engine.seq
        next_magic = engine.journal.frame_magic
        create_log(engine.root, generation + 1)
        replacement = Journal2(engine.root, generation + 1, next_magic)
        previous = engine.journal
        engine.journal = replacement
        previous.close()
        engine.frozen = engine.active
        engine.active = VersionIndex()
    segment = write_segment(engine.root, engine.frozen.rows())
    catalog_format = LEGACY_FORMAT if engine.marker.state == TAKEOVER else CURRENT_FORMAT
    new = Manifest2(generation, high, engine.manifest.refs + (segment.ref,), catalog_format)
    new.publish(engine.root)
    with engine.lock:
        engine.manifest = new
        engine.segments.append(segment)
        engine.frozen = None
    discard_obsolete(engine.root, new)
    return {"written_rows": segment.index.count, "checkpoint": high, "catalog_format": catalog_format}


def compact(engine):
    with engine.lock:
        if not engine.segments:
            return {"removed_rows": 0}
        runs = tuple(engine.segments)
        horizon = engine.pins.horizon(engine.seq)
    segment = write_segment(engine.root, compact_rows(runs, horizon))
    refs = (segment.ref,) if segment.index.count else ()
    catalog_format = LEGACY_FORMAT if engine.marker.state == TAKEOVER else CURRENT_FORMAT
    new = Manifest2(engine.manifest.cutoff, engine.manifest.high, refs, catalog_format)
    new.publish(engine.root)
    with engine.lock:
        engine.manifest = new
        engine.segments = [segment] if refs else []
    discard_obsolete(engine.root, new)
    return {
        "removed_rows": sum(run.index.count for run in runs) - segment.index.count,
        "horizon": horizon, "catalog_format": catalog_format,
    }
