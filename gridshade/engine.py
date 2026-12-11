from contextlib import contextmanager
from threading import RLock

from .errors import ServiceError
from .journal import Journal
from .keys import retention_key
from .lease import VolumeLease
from .pins import Pins
from .recovery import open_volume
from .retention import horizon as retention_horizon, records as retained_records
from .rows import Row
from .view import View


class Engine:
    def __init__(self, path):
        self.lock = RLock()
        self.lease = VolumeLease(path)
        self.root = self.lease.path
        try:
            opened = open_volume(self.root)
            self.journal = Journal(self.root, opened.generation)
        except BaseException:
            self.lease.close()
            raise
        self.manifest = opened.manifest
        self.segments = opened.segments
        self.active = opened.active
        self.seq = opened.high
        self.recovery = opened.report
        self.frozen = None
        self.blocked = False
        self.reads = []
        self.pins = Pins()

    def close(self):
        try:
            self.journal.close()
        finally:
            self.lease.close()

    def indexes(self, with_frozen=True):
        runs = [self.active] + [segment.index for segment in self.segments]
        if with_frozen and self.frozen is not None:
            runs.append(self.frozen)
        return runs

    @contextmanager
    def view(self, token=None):
        with self.lock:
            yield View(self.position(token), self.indexes())

    @contextmanager
    def held_view(self, token=None):
        """A view whose indexes stay alive through a completed read, even across a compaction."""
        with self.lock:
            seq = self.position(token)
            view = View(seq, self.indexes())
            self.reads.append(seq)
        try:
            yield view
        finally:
            with self.lock:
                self.reads.remove(seq)

    def position(self, token):
        """Resolve a read cut: a durable retained name wins over a live process token."""
        if token is None:
            return self.seq
        stored = View(self.seq, self.indexes()).get(retention_key(token))
        if stored is not None:
            return stored["seq"]
        return self.pins.resolve(token, self.seq)

    def retained_record(self, name):
        with self.lock:
            value = View(self.seq, self.indexes()).get(retention_key(name))
            if value is None:
                raise ServiceError(404, "retention_missing", "该留存名字不可读取")
            return value

    def retention_records(self):
        with self.lock:
            return retained_records(View(self.seq, self.indexes()))

    def compaction_horizon(self):
        """Oldest cut any live token or durable retained view still needs."""
        with self.lock:
            values = retained_records(View(self.seq, self.indexes()))
            floor = min(self.pins.horizon(self.seq), retention_horizon(values, self.seq))
            return min([floor, *self.reads])

    def write(self, prepare):
        with self.view() as view:
            changes, response = prepare(view, self.seq + 1)
            if not changes:
                return response
            if self.blocked:
                raise ServiceError(503, "write_blocked", "卷写入暂停，需要重启核对")
            rows = [Row(key, self.seq + 1, value) for key, value in changes.items()]
            try:
                self.journal.append(rows)
            except OSError as exc:
                self.blocked = True
                raise ServiceError(503, "write_uncertain", "持久提交未能确认，请重启后核对收据") from exc
            self.active.add(rows)
            self.seq += 1
            return response

    def status(self):
        with self.lock:
            return {
                "seq": self.seq, "checkpoint": self.manifest.high, "generation": self.journal.generation,
                "active_rows": self.active.count, "frozen_rows": self.frozen.count if self.frozen is not None else 0,
                "runs": len(self.segments), "run_rows": sum(s.index.count for s in self.segments),
                "pins": self.pins.entries(), "retained": self.retention_records(),
                "write_blocked": self.blocked, "recovery": self.recovery,
            }
