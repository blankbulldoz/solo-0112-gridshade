from contextlib import contextmanager
from threading import RLock
from time import time
from uuid import uuid4

from .errors import ServiceError
from .journal import Journal
from .lease import VolumeLease
from .pins import Pins
from .recovery import open_volume
from .rows import Row
from .view import View


class Engine:
    def __init__(self, path, wait=0.0):
        self.lock = RLock()
        self.writer = uuid4().hex
        self.started = round(time(), 3)
        self.recovery = None
        self.lease = VolumeLease(path, wait=wait)
        self.root = self.lease.path
        self.lease.note("opening", writer=self.writer, started=self.started)
        try:
            opened = open_volume(self.root)
            self.journal = Journal(self.root, opened.generation)
        except BaseException as exc:
            try:
                self.lease.note("open-failed", writer=self.writer, started=self.started,
                                failure=type(exc).__name__, detail=str(exc)[:200])
            except OSError:
                pass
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
        self.lease.note("serving", writer=self.writer, started=self.started,
                        seq=self.seq, checkpoint=self.manifest.high,
                        generation=self.journal.generation)

    def close(self):
        try:
            try:
                self.journal.close()
                failure = None
            except OSError as exc:
                failure = str(exc)[:200]
            try:
                with self.lock:
                    self.lease.note("stopped" if failure is None else "stop-uncertain",
                                    writer=self.writer, started=self.started, seq=self.seq,
                                    checkpoint=self.manifest.high, generation=self.journal.generation,
                                    at=round(time(), 3), **({"detail": failure} if failure else {}))
            except OSError:
                pass
        finally:
            self.lease.close()

    @contextmanager
    def view(self, token=None):
        with self.lock:
            seq = self.pins.position(token, self.seq)
            indexes = [self.active] + [segment.index for segment in self.segments]
            if self.frozen is not None:
                indexes.append(self.frozen)
            yield View(seq, indexes)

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
                "writer": self.writer, "opened_at": self.started,
                "seq": self.seq, "checkpoint": self.manifest.high, "generation": self.journal.generation,
                "active_rows": self.active.count, "frozen_rows": self.frozen.count if self.frozen is not None else 0,
                "runs": len(self.segments), "run_rows": sum(s.index.count for s in self.segments),
                "pins": self.pins.entries(), "write_blocked": self.blocked, "recovery": self.recovery,
            }
