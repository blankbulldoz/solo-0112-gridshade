"""故障注入启动器。

值班验证脚本以原服务二进制同样的方式拉起本模块；它只做装配，不复制任何
业务逻辑：导入原服务的 Engine/Maintenance/Server 与原始布局函数，仅在
清单项（catalog.json）原子替换的发布边界上按环境变量插入一次真实急停
（SIGKILL，语义等同进程崩溃，绕过 Python 清理与 finally）。

未设置 GRIDSHADE_FAULT 时，行为与 ``python3 -m gridshade`` 完全一致。

  GRIDSHADE_FAULT=flush-before-manifest   刷段：段文件已落盘、清单发布前
  GRIDSHADE_FAULT=compact-after-manifest  压实：清单替换并目录同步之后

急停现场以 ``crash-<阶段>.json`` 留在卷内（清单恢复逻辑不识别、不清理它），
供采集脚本核对“实际到达的发布阶段”。
"""
import json
import os
import signal
from contextlib import ExitStack, closing
from pathlib import Path

from gridshade import layout
from gridshade.__main__ import main as service_main
from gridshade.disk import atomic_write
from gridshade.engine import Engine
from gridshade.http import Server
from gridshade.maintenance import Maintenance

FAULT = os.environ.get("GRIDSHADE_FAULT", "")
FAULT_ROOT = Path(os.environ.get("GRIDSHADE_FAULT_DIR", "."))


def _halt(stage, detail):
    marker = FAULT_ROOT / f"crash-{stage}.json"
    payload = json.dumps({"stage": stage, **detail}, ensure_ascii=False, sort_keys=True).encode()
    atomic_write(marker, payload)
    os.sync()
    signal.raise_signal(signal.SIGKILL)
    raise SystemExit(2)  # 理论上不可达：SIGKILL 不可捕获


def _instrument():
    original_flush = layout.flush
    original_compact = layout.compact

    def flush_with_fault(engine):
        from gridshade.manifest import Manifest
        from gridshade.segments import write_segment
        from gridshade.recovery import discard_obsolete
        from gridshade.index import VersionIndex
        from gridshade.journal import Journal, create_log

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
        if FAULT == "flush-before-manifest":
            # 段已 fsync、下一代日志已建、旧内存层已冻结，唯清单项尚未替换。
            _halt("flush-before-manifest", {
                "generation": generation, "next_generation": generation + 1,
                "would_be_checkpoint": high, "segment": segment.ref,
                "manifest_on_disk": {"high": engine.manifest.high, "cutoff": engine.manifest.cutoff},
            })
        new.publish(engine.root)
        with engine.lock:
            engine.manifest = new
            engine.segments.append(segment)
            engine.frozen = None
        discard_obsolete(engine.root, new)
        return {"written_rows": segment.index.count, "checkpoint": high}

    def compact_with_fault(engine):
        from gridshade.manifest import Manifest
        from gridshade.merge import compact_rows
        from gridshade.recovery import discard_obsolete
        from gridshade.segments import write_segment

        with engine.lock:
            if not engine.segments:
                return {"removed_rows": 0}
            runs = tuple(engine.segments)
            horizon = engine.pins.horizon(engine.seq)
        segment = write_segment(engine.root, compact_rows(runs, horizon))
        refs = (segment.ref,) if segment.index.count else ()
        new = Manifest(engine.manifest.cutoff, engine.manifest.high, refs)
        new.publish(engine.root)  # os.replace + 目录 fsync，发布已落地
        if FAULT == "compact-after-manifest":
            _halt("compact-after-manifest", {
                "checkpoint": new.high, "cutoff": new.cutoff,
                "segment": segment.ref, "refs": list(refs), "horizon": horizon,
            })
        with engine.lock:
            engine.manifest = new
            engine.segments = [segment] if refs else []
        discard_obsolete(engine.root, new)
        return {"removed_rows": sum(run.index.count for run in runs) - segment.index.count, "horizon": horizon}

    if FAULT == "flush-before-manifest":
        layout.flush = flush_with_fault
        # 维护线程经类属性 operations 派发，必须同步替换，否则补丁不会生效。
        Maintenance.operations = {"flush": flush_with_fault, "compact": original_compact}
    elif FAULT == "compact-after-manifest":
        layout.compact = compact_with_fault
        Maintenance.operations = {"flush": original_flush, "compact": compact_with_fault}
    else:
        raise SystemExit(f"未知故障注入: {FAULT}")


def main():
    if not FAULT:
        service_main()
        return
    _instrument()
    # 复用原入口的 argparse/信号/退出码约定，只替换装配中的布局函数。
    import argparse
    from gridshade.errors import VolumeError

    parser = argparse.ArgumentParser(description="栅影遮点卷 HTTP 服务（故障注入）")
    parser.add_argument("--volume", type=Path, default=Path(".gridshade-volume"))
    parser.add_argument("--port", type=int, default=8743)
    parser.add_argument("--auto-rows", type=int, default=2_048)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or args.auto_rows < 0:
        parser.error("端口或刷段门槛无效")
    try:
        with ExitStack() as stack:
            engine = stack.enter_context(closing(Engine(args.volume)))
            maintenance = stack.enter_context(closing(Maintenance(engine, args.auto_rows)))
            server = stack.enter_context(Server(("127.0.0.1", args.port), engine, maintenance))
            server.timeout = 0.2
            print(f"栅影就绪 http://127.0.0.1:{server.server_port}", flush=True)
            while True:
                server.handle_request()
    except (VolumeError, OSError) as exc:
        parser.exit(2, f"卷没有开启：{exc}\n")


if __name__ == "__main__":
    main()
