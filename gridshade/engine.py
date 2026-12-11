from contextlib import contextmanager
from threading import RLock

from .errors import ServiceError
from .journal import Journal
from .keys import approval_scope
from .lease import VolumeLease
from .pins import Pins
from .recovery import open_volume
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
        self.pins = Pins()

    def close(self):
        try:
            self.journal.close()
        finally:
            self.lease.close()

    @contextmanager
    def view(self, token=None):
        with self.lock:
            seq = self.pins.position(token, self.seq)
            yield View(seq, self._indexes())

    @contextmanager
    def at(self, seq):
        """Read a historical cut that a durable approval still refers to."""
        with self.lock:
            yield View(min(seq, self.seq), self._indexes())

    def _indexes(self):
        indexes = [self.active] + [segment.index for segment in self.segments]
        if self.frozen is not None:
            indexes.append(self.frozen)
        return indexes

    def retention(self):
        """Oldest cut that must survive compaction: pins plus every approval."""
        horizon = self.pins.horizon(self.seq)
        view = View(self.seq, self._indexes())
        for _, value in view.matching(approval_scope()):
            horizon = min(horizon, value["snapshot_seq"])
        return horizon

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
                "pins": self.pins.entries(), "write_blocked": self.blocked, "recovery": self.recovery,
            }
