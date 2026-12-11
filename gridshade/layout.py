from .index import VersionIndex
from .journal import Journal, create_log
from .manifest import Manifest
from .merge import compact_rows
from .recovery import discard_obsolete
from .segments import write_segment


def flush(engine):
    with engine.lock:
        if engine.blocked:
            raise OSError("卷出现未确认写入")
        if not engine.active.count:
            return {"written_rows": 0}
        generation = engine.journal.generation
        high = engine.seq
        create_log(engine.root, generation + 1)
        replacement = Journal(engine.root, generation + 1)
        previous = engine.journal
        engine.journal = replacement
        previous.close()
        engine.frozen = engine.active
        engine.active = VersionIndex()
    segment = write_segment(engine.root, engine.frozen.rows())
    new = Manifest(generation, high, engine.manifest.refs + (segment.ref,))
    new.publish(engine.root)
    with engine.lock:
        engine.manifest = new
        engine.segments.append(segment)
        engine.frozen = None
    discard_obsolete(engine.root, new)
    return {"written_rows": segment.index.count, "checkpoint": high}


def compact(engine):
    with engine.lock:
        if not engine.segments:
            return {"removed_rows": 0}
        runs = tuple(engine.segments)
        horizon = engine.pins.horizon(engine.seq)
    segment = write_segment(engine.root, compact_rows(runs, horizon))
    refs = (segment.ref,) if segment.index.count else ()
    new = Manifest(engine.manifest.cutoff, engine.manifest.high, refs)
    new.publish(engine.root)
    with engine.lock:
        engine.manifest = new
        engine.segments = [segment] if refs else []
    discard_obsolete(engine.root, new)
    return {"removed_rows": sum(run.index.count for run in runs) - segment.index.count, "horizon": horizon}
