"""Operator entry for taking a persistent volume over between processes.

All observations here are read-only. A probe never takes the write lease, never
trims a short tail, and never publishes a manifest, so a refused volume cannot
be mistaken for one that is ready to accept writes.
"""
import argparse
import json
import sys
from pathlib import Path
from time import monotonic, sleep

from .errors import VolumeError
from .lease import observe
from .recovery import load_volume


def handover_report(engine):
    """Attached to a serving process: proves who writes and whether it can write."""
    status = engine.status()
    return {
        "writer": status["writer"], "opened_at": status["opened_at"],
        "seq": status["seq"], "checkpoint": status["checkpoint"],
        "generation": status["generation"], "write_blocked": status["write_blocked"],
        "recovery": status["recovery"], "accepting_writes": not status["write_blocked"],
    }


def inspect_volume(path):
    """One read-only look at a volume that no process is expected to own."""
    root = Path(path).resolve()
    lease = observe(root)
    report = {"volume": str(root), "lease": lease}
    if not root.exists():
        report.update(state="new", ready=True, can_write=not lease["held"],
                      detail="卷目录不存在；服务启动时会新建")
        return report
    artifacts = {entry.name for entry in root.iterdir()} - {"owner.lock", "owner.note"}
    if not (root / "catalog.json").exists() and not artifacts:
        report.update(state="new", ready=True, can_write=not lease["held"],
                      detail="空卷目录；服务启动时会建立清单")
        return report
    try:
        opened = load_volume(root, repair=False, create=False)
    except (VolumeError, OSError) as exc:
        report.update(state="refused", ready=False, can_write=False,
                      detail=f"卷拒绝打开：{exc}")
        return report
    if lease["held"]:
        state, detail = "held", "仍有进程持有卷；接管者会等待"
    elif lease.get("served_after_stop"):
        state, detail = "recovering", "上一个写者没有留下正常停止记录；接管者会先判定日志完整性"
    else:
        state, detail = "ready", "无人持有，可由下一进程接管"
    report.update(
        state=state, ready=True, can_write=not lease["held"],
        manifest={"cutoff": opened.manifest.cutoff, "high": opened.manifest.high,
                  "runs": len(opened.manifest.refs)},
        active={"generation": opened.generation, "high": opened.high,
                "uncheckpointed": opened.high - opened.manifest.high},
        recovery=opened.report, detail=detail,
    )
    return report


def _print(report):
    print(json.dumps(report, ensure_ascii=False, sort_keys=True), flush=True)


def probe(path):
    report = inspect_volume(path)
    _print(report)
    if not report["ready"]:
        return 2
    return 75 if report["lease"]["held"] else 0


def await_clear(path, timeout):
    deadline = monotonic() + timeout
    while True:
        report = inspect_volume(path)
        if not report["lease"]["held"]:
            _print(report)
            return 0 if report["ready"] else 2
        if monotonic() >= deadline:
            report.update(state="contended", can_write=False,
                          detail=f"{timeout:g} 秒内旧写者仍未退出")
            _print(report)
            return 75
        sleep(0.05)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gridshade.handover", description="栅影卷交接观察与接管入口")
    parser.add_argument("volume", nargs="?", type=Path, default=Path(".gridshade-volume"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="只读探测一次并退出")
    mode.add_argument("--await", dest="wait_for", type=float, metavar="秒", help="等待旧写者退出，最长指定秒数")
    args = parser.parse_args(argv)
    if args.wait_for is not None:
        if args.wait_for < 0:
            parser.error("等待时长不能为负")
        return await_clear(args.volume, args.wait_for)
    return probe(args.volume)


if __name__ == "__main__":
    sys.exit(main())
