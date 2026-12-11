"""v2 后台维护线程，行为与 gridshade.maintenance 一致，仅换用 v2 布局操作。"""

from threading import Condition, Thread
from time import monotonic
from uuid import uuid4

from gridshade.errors import ServiceError

from .layout import compact, flush


class Maintenance2:
    operations = {"flush": flush, "compact": compact}

    def __init__(self, engine, auto_rows):
        self.engine = engine
        self.auto_rows = auto_rows
        self.condition = Condition()
        self.job = None
        self.stopping = False
        self.thread = Thread(target=self._run, name="gridshade2-layout")
        self.thread.start()

    def request(self, kind):
        if not isinstance(kind, str) or kind not in self.operations:
            raise ServiceError(400, "invalid_job", "只能刷段或压实")
        with self.condition:
            if self.engine.status()["write_blocked"]:
                raise ServiceError(503, "write_blocked", "卷需重启核对")
            if self.job and self.job["state"] in {"queued", "running"}:
                raise ServiceError(409, "maintenance_busy", "卷已有维护任务")
            self.job = {"id": uuid4().hex, "kind": kind, "state": "queued"}
            self.condition.notify()
            return dict(self.job)

    def status(self):
        with self.condition:
            return dict(self.job) if self.job else None

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        self.thread.join()

    def _run(self):
        while True:
            with self.condition:
                if self.stopping:
                    return
                if not self.job or self.job["state"] != "queued":
                    self.condition.wait(timeout=0.15)
                    if self.stopping:
                        return
                    if not self.job or self.job["state"] != "queued":
                        status = self.engine.status()
                        if status["write_blocked"] or not self.auto_rows or status["active_rows"] < self.auto_rows:
                            continue
                        self.job = {"id": uuid4().hex, "kind": "flush", "state": "queued"}
                self.job["state"] = "running"
                kind = self.job["kind"]
            started = monotonic()
            try:
                with self.engine.lock:
                    if self.engine.blocked:
                        raise OSError("卷出现未确认写入")
                result = self.operations[kind](self.engine)
                report = {"state": "done", "result": result}
            except (OSError, ValueError) as exc:
                with self.engine.lock:
                    self.engine.blocked = True
                report = {"state": "failed", "error": str(exc)}
            with self.condition:
                self.job.update(report, elapsed_ms=round((monotonic() - started) * 1000, 2))
