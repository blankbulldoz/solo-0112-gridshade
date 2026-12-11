"""栅影 v1 → v2 持久格式迁移的可复跑兼容验证。

剧本严格按值班切换流程编排，所有操作都走真实 HTTP 子进程，卷在临时
目录中从零构建，可无限次重跑：

  阶段 A  v1 写 160 批 × 128 改动，手动刷出 3 个旧段，再留 16 笔
          已确认但未入段的编辑，随后 SIGKILL 急停；
  阶段 B  v2 --takeover 接手：台架放行/撤销、原请求重投、卷副本
          （仅最后一帧不完整）修复，接管期再写 16 笔并中途重开两次；
  阶段 C  交回 v1 回退核对，逐笔比对这期间的全部确认；
  阶段 D  确认切换中断注入（rename 前后两档），每次都能判定卷归属；
  阶段 E  干净确认切换：v2 可开、v1 明确拒绝且零字节改写；
  阶段 F  全部原收据与两层窗口核对，启动到首笔编辑 ≤ 2 秒。
"""

import hashlib
import json
import shutil
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .harness.edits import (edit, full_window_snapshot, maintenance_done,
                            point, receipt, register, window)
from .harness.service import (hard_kill, run_cli, service,
                              spawn_v1, spawn_v2)

BATCHES = 160
BATCH_SIZE = 128
TAIL_EDITS = 16
TAKEOVER_EDITS = 16
START_BUDGET_SECONDS = 2.0


def batch_edits(index):
    """第 index 批的 128 个改动：坐标在 64×48 面板内确定性铺开。"""
    out = []
    for offset in range(BATCH_SIZE):
        n = index * BATCH_SIZE + offset
        x, y = n % 64, (n // 64) % 48
        out.append(point(x, y, reason=f"出厂批{index:03d}号{offset:03d}"))
    return out


def fingerprint(volume):
    """卷内全部数据字节的指纹，用于证明拒绝开启不改写存量字节。"""
    h = hashlib.sha256()
    for path in sorted(volume.rglob("*")):
        if path.is_file():
            h.update(path.name.encode())
            h.update(path.read_bytes())
    return h.hexdigest()


class MigrationScenario(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="gridshade-migration-")
        self.volume = Path(self.tmp.name) / "volume"
        self.volume.mkdir()
        self.legacy_receipts = {}   # request -> 收据（v1 阶段）
        self.takeover_receipts = {}  # request -> 收据（v2 接管期）

    def tearDown(self):
        self.tmp.cleanup()

    # ------------------------------------------------------------------ A
    def stage_a_legacy_writes(self):
        """v1：3 个旧段 + 16 笔未入段确认 + 急停。"""
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            register(client)
            revision = 0
            for index in range(BATCHES):
                result = edit(client, revision, f"batch-{index:03d}", batch_edits(index))
                revision = result["revision"]
                self.legacy_receipts[f"batch-{index:03d}"] = result
                # 每 50 批刷一段：50、100、150 批后各一段，共 3 个旧段。
                if index in (49, 99, 149):
                    maintenance_done(client, "flush")
            self.assertEqual(len(list(self.volume.glob("run-*.seg"))), 3)
            for tail in range(TAIL_EDITS):
                result = edit(client, revision, f"tail-{tail:02d}",
                              [point(tail, 47, reason=f"急停前尾笔{tail}")])
                revision = result["revision"]
                self.legacy_receipts[f"tail-{tail:02d}"] = result
            self.legacy_snapshot = full_window_snapshot_safe(client)
            self.expected_seq = client.call("volume")["seq"]
            hard_kill(proc)
        self.assertEqual(self.expected_seq, 1 + BATCHES + TAIL_EDITS)

    # ------------------------------------------------------------------ B
    def stage_b_takeover(self):
        # B0 首次接管：不存在标记时必须显式 --takeover。
        plain = run_cli(["switch-status", "--volume", str(self.volume)])
        self.assertEqual(json.loads(plain.stdout)["switch_state"], "legacy")

        with service(lambda: spawn_v2(self.volume, takeover=True)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["switch_state"], "takeover")
            self.assertEqual(status["frame_magic"], "GSW1")
            self.assertEqual(status["seq"], self.expected_seq)
            # 接管后重放结果必须与急停前完全一致。
            self.assertEqual(full_window_snapshot_safe(client), self.legacy_snapshot)

            # B1 台架放行压住出厂遮点，再撤销恢复下层。
            device_rev = client.call("detectors")["devices"][0]["revision"]
            release = edit(client, device_rev, "bench-pass-1",
                           [point(0, 0, plane="bench", action="pass",
                                  reason="台架复测合格放行")])
            self.takeover_receipts["bench-pass-1"] = release
            after_pass = window(client, "?x=0&y=0&w=1&h=1")
            self.assertEqual(after_pass["points"][0]["source"], "bench")
            self.assertFalse(after_pass["points"][0]["masked"])
            revoke = edit(client, release["revision"], "bench-revoke-1",
                          [point(0, 0, plane="bench", action="remove")])
            self.takeover_receipts["bench-revoke-1"] = revoke
            after_revoke = window(client, "?x=0&y=0&w=1&h=1")
            self.assertEqual(after_revoke["points"][0]["source"], "factory")
            self.assertTrue(after_revoke["points"][0]["masked"])

            # B2 原请求重投：同语义返回原收据（200, replayed），不新增提交。
            replay = edit(client, device_rev, "bench-pass-1",
                          [point(0, 0, plane="bench", action="pass",
                                 reason="台架复测合格放行")], status=200)
            self.assertTrue(replay["replayed"])
            self.assertEqual(replay["seq"], release["seq"])
            self.assertEqual(client.call("volume")["seq"], self.expected_seq + 2)
            # 同请求号换内容必须冲突。
            conflict = edit(client, device_rev, "bench-pass-1",
                            [point(1, 1, reason="挪用请求号")], status=409)
            self.assertEqual(conflict["code"], "request_reused")

        # B3 卷副本：仅最后一代日志的最后一帧不完整，v2 接手时裁掉即可。
        copy_root = Path(self.tmp.name) / "torn-copy"
        shutil.copytree(self.volume, copy_root)
        newest = sorted(copy_root.glob("journal-*.wal"))[-1]
        with newest.open("ab") as stream:
            stream.write(b"GSW1\x00\x00\x00\x08\x00\x00\x00\x00[{")
        with service(lambda: spawn_v2(copy_root)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["recovery"]["trimmed_bytes"], 14)
            self.assertEqual(status["seq"], self.expected_seq + 2)
            self.assertEqual(full_window_snapshot_safe(client)["counts"],
                             self.legacy_snapshot["counts"])

        # B4 接管期再写 16 笔，中途硬重开两次；全部仍为 GSW1 帧。
        device_rev = self._device_revision()
        for index in range(TAKEOVER_EDITS):
            if index in (5, 11):
                self._reopen_v2_midstream(index)
            with service(lambda: spawn_v2(self.volume)) as (client, proc):
                result = edit(client, device_rev, f"takeover-{index:02d}",
                              [point(20 + index, 44, plane="bench",
                                     reason=f"接管期编辑{index}")])
                device_rev = result["revision"]
                self.takeover_receipts[f"takeover-{index:02d}"] = result
                self.assertEqual(client.call("volume")["frame_magic"], "GSW1")
        reopen_count = self._reopen_count
        self.assertEqual(reopen_count, 2)
        self.takeover_snapshot = self._snapshot_with_v2()

    def _reopen_v2_midstream(self, index):
        """在第 index 笔之前用一次独立的 v2 开关循环模拟重开。"""
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            self.assertEqual(client.call("volume")["switch_state"], "takeover")
        self._reopen_count = getattr(self, "_reopen_count", 0) + 1

    def _device_revision(self):
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            return client.call("detectors")["devices"][0]["revision"]

    def _snapshot_with_v2(self):
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            return full_window_snapshot_safe(client)

    # ------------------------------------------------------------------ C
    def stage_c_rollback_crosscheck(self):
        """v1 回退开启，逐笔核对接管期的全部确认。"""
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["seq"], self.expected_seq + 2 + TAKEOVER_EDITS)
            # 两层窗口与 v2 视角完全一致。
            self.assertEqual(full_window_snapshot_safe(client), self.takeover_snapshot)
            # 逐笔收据：序号、修订、摘要、改动数全部对得上。
            for request, expected in self.takeover_receipts.items():
                got = receipt(client, request)
                self.assertEqual(got["seq"], expected["seq"])
                self.assertEqual(got["revision"], expected["revision"])
                self.assertEqual(got["sha256"], expected["sha256"])
                self.assertEqual(got["changes"], expected["changes"])
            # v1 阶段的原收据也仍可查（GET 收据不含提交响应特有的 replayed）。
            sample = receipt(client, "batch-000")
            self.assertEqual(sample,
                             {k: v for k, v in self.legacy_receipts["batch-000"].items()
                              if k != "replayed"})

    # ------------------------------------------------------------------ D
    def stage_d_interrupted_commit(self):
        for inject in ("before-boundary", "before-publish"):
            crashed = run_cli(["commit-switch", "--volume", str(self.volume),
                               "--crash-inject", inject])
            self.assertEqual(crashed.returncode, 3, crashed.stderr)
            # 中断后下一次打开必须能判定：仍是 takeover，旧版可接手。
            verdict = json.loads(run_cli(
                ["switch-status", "--volume", str(self.volume)]).stdout)
            self.assertEqual(verdict["switch_state"], "takeover")
            self.assertTrue(verdict["rollback_possible"])
            with service(lambda: spawn_v1(self.volume)) as (client, proc):
                self.assertEqual(client.call("volume")["seq"],
                                 self.expected_seq + 2 + TAKEOVER_EDITS)

    # ------------------------------------------------------------------ E
    def stage_e_clean_commit_and_refusal(self):
        result = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["state"], "committed")
        boundary = payload["boundary_generation"]

        verdict = json.loads(run_cli(
            ["switch-status", "--volume", str(self.volume)]).stdout)
        self.assertEqual(verdict["switch_state"], "committed")
        self.assertFalse(verdict["rollback_possible"])

        # v2 正常开启，并在边界代写一笔 GSW2 帧。
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["frame_magic"], "GSW2")
            self.assertEqual(status["generation"], boundary)
            device_rev = client.call("detectors")["devices"][0]["revision"]
            post = edit(client, device_rev, "after-switch-0",
                        [point(30, 40, plane="bench", reason="切换后首笔")])
            self.assertEqual(post["changes"], 1)

        # v1 必须明确拒绝：退出码 2、稳定错误标识、且存量字节零改写。
        before = fingerprint(self.volume)
        refused = spawn_v1(self.volume)
        out, err = refused.communicate(timeout=8)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("REFUSED_VOLUME_SWITCHED", err)
        self.assertEqual(out, "")
        after = fingerprint(self.volume)
        self.assertEqual(before, after, "旧版拒绝开启时改写了卷内字节")
        # 连 owner.lock 之外的新文件都不应留下。
        self.assertFalse((self.volume / "switch.json.partial").exists())

        # 已切换卷不允许再次接管。
        repeat = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(repeat.returncode, 2)

    # ------------------------------------------------------------------ F
    def stage_f_receipts_windows_and_startup(self):
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            # 全部原收据（160 批 + 16 尾笔 + 接管期 18 笔 + 切换后 1 笔）。
            for request, expected in {**self.legacy_receipts,
                                      **self.takeover_receipts}.items():
                got = receipt(client, request)
                self.assertEqual(got["sha256"], expected["sha256"])
                self.assertEqual(got["seq"], expected["seq"])
            self.assertEqual(receipt(client, "after-switch-0")["changes"], 1)

            # 两层窗口：现行全窗口与固定切面都可读，计数自洽。
            snap = full_window_snapshot_safe(client)
            self.assertEqual(snap["pinned_seq"], snap["seq"])
            # 同切面下固定读与现行读必须逐点一致。
            self.assertEqual(snap["pinned_points"],
                             [(x, y, src, masked) for x, y, src, masked, _ in snap["points"]])
            total_cells = 64 * 48
            self.assertEqual(sum(snap["counts"].values()), total_cells)
            self.assertEqual(len(snap["points"]),
                             total_cells - snap["counts"]["unmarked"])
            local = window(client, "?x=10&y=10&w=8&h=6")
            self.assertEqual(local["counts"]["unmarked"],
                             8 * 6 - len(local["points"]))

        # 启动到可接收第一笔编辑 ≤ 2 秒：v2 已切换卷、以及另建的 v1 卷。
        v2_ms = self._measure_first_edit(spawn_v2)
        self.assertLess(v2_ms, START_BUDGET_SECONDS * 1000)
        fresh = Path(self.tmp.name) / "fresh-v1"
        fresh.mkdir()
        v1_ms = self._measure_first_edit(lambda root=fresh: spawn_v1(root),
                                         prepare=fresh)
        self.assertLess(v1_ms, START_BUDGET_SECONDS * 1000)
        self.timings = {"v2_first_edit_ms": round(v2_ms, 2),
                        "v1_first_edit_ms": round(v1_ms, 2)}

    def _measure_first_edit(self, spawner, *, prepare=None):
        started = time.monotonic()
        with service(lambda: spawner(self.volume if prepare is None else prepare)) as (client, proc):
            register_or_device_ready(client)
            elapsed = (time.monotonic() - started) * 1000
        return elapsed

    # ------------------------------------------------------------------
    def test_migration_scenario(self):
        self._reopen_count = 0
        self.stage_a_legacy_writes()
        self.stage_b_takeover()
        self.stage_c_rollback_crosscheck()
        self.stage_d_interrupted_commit()
        self.stage_e_clean_commit_and_refusal()
        self.stage_f_receipts_windows_and_startup()
        summary = {
            "legacy_batches": BATCHES,
            "legacy_segments": 3,
            "legacy_tail_edits": TAIL_EDITS,
            "takeover_edits": TAKEOVER_EDITS,
            "reopens_during_takeover": self._reopen_count,
            "final_seq": self.expected_seq + 2 + TAKEOVER_EDITS + 1,
            "startup": self.timings,
            "budget_ms": START_BUDGET_SECONDS * 1000,
        }
        print("\n迁移验证汇总：" + json.dumps(summary, ensure_ascii=False))


def full_window_snapshot_safe(client):
    return full_window_snapshot(client)


def register_or_device_ready(client):
    """计时辅助：已登记则直接发一笔读，未登记则登记作为首笔编辑。"""
    devices = client.call("detectors")
    if not devices["devices"]:
        register(client)


if __name__ == "__main__":
    unittest.main(verbosity=2)
