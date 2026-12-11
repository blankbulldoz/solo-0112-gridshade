#!/usr/bin/env python3
"""栅影 v1 → v2 持久格式迁移的一键兼容验证。

用法：
    python3 migration_tests/run_all.py

依次执行单元测试、端到端迁移剧本与切换后持久化专项；全部通过时
退出码为 0，并打印各阶段耗时与启动预算核对结果。仅使用标准库，
所有卷都在系统临时目录中从零构建，可无限次重跑。
"""

import sys
import time
import unittest

if __package__ in (None, ""):
    sys.path.insert(0, __file__.rsplit("/", 1)[0].rsplit("/", 1)[0])

from migration_tests import test_frames_and_switch, test_migration_scenario, test_post_switch  # noqa: E402

MODULES = (
    ("帧信封与切换状态机单元测试", test_frames_and_switch),
    ("端到端迁移剧本（160 批/3 旧段/急停/接管/回退/中断/确认）", test_migration_scenario),
    ("切换后 GSW2 持久化与旧版零改写专项", test_post_switch),
)


def main():
    started = time.monotonic()
    fail_count = 0
    for title, module in MODULES:
        print(f"\n=== {title} ===", flush=True)
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        fail_count += len(result.failures) + len(result.errors)
    elapsed = time.monotonic() - started
    print(f"\n总耗时 {elapsed:.1f}s；启动到首笔编辑预算 2.0s（见迁移剧本汇总）")
    if fail_count:
        print(f"存在 {fail_count} 个失败")
        return 1
    print("全部迁移兼容验证通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
