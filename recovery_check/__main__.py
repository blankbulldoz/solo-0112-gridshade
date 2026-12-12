"""恢复验证命令行入口。

用法：
    python3 -m recovery_check                 # 全量六场景，临时卷，30 秒内
    python3 -m recovery_check --repeat 3      # 重复执行，校验判定一致
    python3 -m recovery_check --only torn-tail
    python3 -m recovery_check --workdir ./out --keep
"""
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from .dataset import build_dataset
from .scenarios import SCENARIOS

ALLOW_REOPEN = {"flush-pre-publish", "compact-published", "torn-tail"}
MUST_REFUSE = {"swapped-frames", "corrupt-frame", "corrupt-segment"}


def _verdict_key(report):
    verdict = report["verdict"]
    return json.dumps(verdict, sort_keys=True, ensure_ascii=False)


def _run_once(workdir, names):
    results = []
    for name in names:
        started = time.monotonic()
        report = SCENARIOS[name](workdir)
        report["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        results.append(report)
    return results


def _summarize(reports):
    lines = []
    for report in reports:
        verdict = report["verdict"]
        if report["name_scenario"] in ALLOW_REOPEN:
            ok = verdict.get("allow_reopen") is True
            head = "允许恢复"
        else:
            ok = verdict.get("must_refuse") is True
            head = "拒绝开启"
        lines.append({
            "scenario": report["name_scenario"],
            "classification": report["classification"],
            "head": head,
            "ok": ok,
            "checks": verdict["checks"],
            "elapsed_ms": report["elapsed_ms"],
        })
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description="栅影卷崩溃恢复验证（真实 HTTP 入口、隔离卷）")
    parser.add_argument("--workdir", type=Path, default=None, help="证据与账本输出目录，默认临时目录")
    parser.add_argument("--repeat", type=int, default=1, help="整套重复执行次数，校验判定一致性")
    parser.add_argument("--only", choices=sorted(SCENARIOS), default=None)
    parser.add_argument("--keep", action="store_true", help="保留隔离卷（默认随临时目录清理）")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat 必须 >= 1")

    names = [args.only] if args.only else list(SCENARIOS)
    dataset = build_dataset()
    assert dataset.coordinates_touched >= 4096, dataset.coordinates_touched

    own_temp = args.workdir is None
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="gridshade-recovery-"))
    workdir.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    all_runs = []
    consistency = {}
    exit_code = 0
    try:
        for iteration in range(args.repeat):
            run_dir = workdir / f"run-{iteration + 1}"
            run_dir.mkdir()
            reports = _run_once(run_dir, names)
            for report in reports:
                report["name_scenario"] = report["scenario"]
            all_runs.append(reports)
            (run_dir / "report.json").write_text(
                json.dumps(reports, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

        for name in names:
            keys = {_verdict_key(next(r for r in run if r["scenario"] == name)) for run in all_runs}
            consistency[name] = {"stable": len(keys) == 1, "distinct_verdicts": len(keys)}
            if len(keys) != 1:
                exit_code = 3

        for reports in all_runs:
            for report in reports:
                verdict = report["verdict"]
                if report["scenario"] in ALLOW_REOPEN and not verdict.get("allow_reopen"):
                    exit_code = 1
                if report["scenario"] in MUST_REFUSE and not verdict.get("must_refuse"):
                    exit_code = 1

        elapsed = round(time.monotonic() - started, 2)
        summary = {
            "dataset": {"coordinates_touched": dataset.coordinates_touched,
                        "commits": len(dataset.commits),
                        "width": dataset.width, "height": dataset.height},
            "scenarios": names, "repeat": args.repeat,
            "consistency": consistency, "elapsed_seconds": elapsed,
            "within_30s": elapsed <= 30, "exit_code": exit_code,
            "last_run": _summarize(all_runs[-1]),
            "workdir": str(workdir),
        }
        (workdir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")

        print("=" * 72)
        print("栅影卷恢复验证 · 真实 HTTP 入口 · 隔离卷")
        print("=" * 72)
        print(f"输入：{dataset.width}×{dataset.height} = {dataset.coordinates_touched} 个坐标，"
              f"{len(dataset.commits)} 笔提交；重复 {args.repeat} 轮；总耗时 {elapsed}s")
        for item in summary["last_run"]:
            mark = "PASS" if item["ok"] else "FAIL"
            print(f"[{mark}] {item['scenario']:<19} {item['head']}｜{item['classification']}"
                  f"（{item['elapsed_ms']} ms）")
            for check, ok in item["checks"].items():
                print(f"        - {'✓' if ok else '✗'} {check}")
        print("-" * 72)
        stable = all(value["stable"] for value in consistency.values())
        print(f"重复判定一致性：{'一致' if stable else '不一致'}；30 秒时限：{'满足' if summary['within_30s'] else '超限'}")
        print(f"证据目录：{workdir}")
        return exit_code
    finally:
        # 自建临时目录默认清理；--keep 或用户显式 --workdir 的证据一律保留。
        if own_temp and not args.keep:
            import shutil
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
