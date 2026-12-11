"""v2 写引擎。

与 v1 引擎同构（同样的锁、视图、写入即 fsync、出错即拒写），额外持有
格式标记并按标记状态选择日志帧信封。
"""

from contextlib import contextmanager
from threading import RLock

from gridshade.errors import ServiceError
from gridshade.lease import VolumeLease
from gridshade.pins import Pins
from gridshade.rows import Row
from gridshade.view import View

from .journal import Journal2
from .recovery import open_volume


class Engine2:
    def __init__(self, path, *, takeover=False):
        self.lock = RLock()
        self.lease = VolumeLease(path)
        self.root = self.lease.path
        try:
            opened = open_volume(self.root, takeover_requested=takeover)
            self.journal = Journal2(self.root, opened.generation, opened.frame_magic)
        except BaseException:
            self.lease.close()
            raise
        self.manifest = opened.manifest
        self.segments = opened.segments
        self.active = opened.active
        self.seq = opened.high
        self.recovery = opened.report
        self.marker = opened.marker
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
                "format": 2,
                "switch_state": self.marker.state,
                "seq": self.seq,
                "checkpoint": self.manifest.high,
                "generation": self.journal.generation,
                "frame_magic": self.journal.frame_magic.decode(),
                "active_rows": self.active.count,
                "frozen_rows": self.frozen.count if self.frozen is not None else 0,
                "runs": len(self.segments),
                "run_rows": sum(s.index.count for s in self.segments),
                "pins": self.pins.entries(),
                "write_blocked": self.blocked,
                "recovery": self.recovery,
            }
