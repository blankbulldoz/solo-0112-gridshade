"""切换后的持久化专项：GSW2 帧、format-2 清单、旧版拒绝与零改写。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .harness.edits import edit, point, receipt, register, window
from .harness.service import run_cli, service, spawn_v1, spawn_v2
from .test_migration_scenario import fingerprint


class PostSwitchPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="gridshade-postswitch-")
        self.volume = Path(self.tmp.name) / "volume"
        self.volume.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _build_and_switch(self):
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            register(client)
            edit(client, 0, "legacy-1", [point(1, 1, reason="旧版写入")])
        with service(lambda: spawn_v2(self.volume, takeover=True)) as (client, proc):
            self.assertEqual(client.call("volume")["frame_magic"], "GSW1")
        committed = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(committed.returncode, 0, committed.stderr)

    def test_gsw2_frames_and_format2_manifest(self):
        self._build_and_switch()
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["switch_state"], "committed")
            edit(client, 1, "new-1", [point(2, 2, plane="bench",
                                            reason="切换后台架笔")])
            edit(client, 2, "new-2", [point(3, 3, plane="bench",
                                            reason="第二台架笔")])
            self.assertGreaterEqual(client.call("volume")["recovery"]["v2_frames"], 0)
            # 刷段前磁盘上必须真实存在 GSW2 魔数帧。
            blob_before = b"".join(
                p.read_bytes() for p in sorted(self.volume.glob("journal-*.wal")))
            self.assertIn(b"GSW2", blob_before)
            # 刷段后清单升级到 format 2，且段仍可校验重开。
            job = client.call("maintenance", {"kind": "flush"}, status=202)
            import time
            for _ in range(200):
                state = client.call("volume")["maintenance"]
                if state and state["id"] == job["id"] and state["state"] == "done":
                    break
                time.sleep(0.02)
            else:
                self.fail("刷段任务未完成")
            catalog = json.loads((self.volume / "catalog.json").read_bytes())
            self.assertEqual(catalog["format"], 2)
            self.assertIn("frame_generations", catalog)

        # 重开：GSW2 事务已并入不可变段，收据可查、窗口结果不变。
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["switch_state"], "committed")
            self.assertEqual(receipt(client, "new-2")["revision"], 3)
            points = window(client, "?x=2&y=2&w=2&h=2")["points"]
            self.assertEqual({p["x"] for p in points}, {2, 3})

    def test_v1_refusal_is_byte_stable(self):
        self._build_and_switch()
        before = fingerprint(self.volume)
        refused = spawn_v1(self.volume)
        out, err = refused.communicate(timeout=8)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("REFUSED_VOLUME_SWITCHED", err)
        self.assertEqual(out, "")
        self.assertEqual(fingerprint(self.volume), before)

    def test_takeover_marker_still_allows_v1(self):
        # 只接管、不确认切换：旧版必须照常开启且能读到接管期写入。
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            register(client)
            edit(client, 0, "legacy-only", [point(5, 5, reason="v1")])
        with service(lambda: spawn_v2(self.volume, takeover=True)) as (client, proc):
            edit(client, 1, "during-takeover",
                 [point(6, 6, plane="bench", reason="接管期")])
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            self.assertEqual(receipt(client, "during-takeover")["seq"], 3)
            self.assertEqual(window(client, "?x=6&y=6&w=1&h=1")["points"][0]["source"],
                             "bench")
        verdict = json.loads(run_cli(
            ["switch-status", "--volume", str(self.volume)]).stdout)
        self.assertEqual(verdict["switch_state"], "takeover")

    def test_compact_after_switch_keeps_views(self):
        self._build_and_switch()
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            pin = client.call("pins", {}, status=201)
            for index in range(4):
                rev = client.call("detectors")["devices"][0]["revision"]
                edit(client, rev, f"post-{index}",
                     [point(10 + index, 10, plane="bench", reason=f"切换后{index}")])
            client.call("maintenance", {"kind": "flush"}, status=202)
            self._wait_done(client)
            rev = client.call("detectors")["devices"][0]["revision"]
            edit(client, rev, "post-late",
                 [point(14, 10, plane="bench", reason="压实前最后一笔")])
            pinned = window(client, f"?pin={pin['token']}")
            client.call("maintenance", {"kind": "compact"}, status=202)
            self._wait_done(client)
            # 压实后固定切面仍可重读，现行窗口包含最后一笔。
            self.assertEqual(window(client, f"?pin={pin['token']}"), pinned)
            self.assertTrue(window(client, "?x=14&y=10&w=1&h=1")["points"])
            client.call(f"pins/{pin['token']}", method="DELETE")

    def test_commit_after_boundary_crash_is_idempotent(self):
        # 只接管、不确认切换，再复演第一档崩溃（边界代创建之前）。
        with service(lambda: spawn_v1(self.volume)) as (client, proc):
            register(client)
            edit(client, 0, "legacy-only", [point(5, 5, reason="v1")])
        with service(lambda: spawn_v2(self.volume, takeover=True)) as (client, proc):
            edit(client, 1, "during-takeover",
                 [point(6, 6, plane="bench", reason="接管期")])
        first = run_cli(["commit-switch", "--volume", str(self.volume),
                         "--crash-inject", "before-boundary"])
        self.assertEqual(first.returncode, 3, first.stderr)
        done = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["state"], "committed")
        # 已切换后再次确认必须被拒（退出码 2），且 v1 依旧零改写拒绝。
        repeat = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(repeat.returncode, 2)
        refused = spawn_v1(self.volume)
        _, err = refused.communicate(timeout=8)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("REFUSED_VOLUME_SWITCHED", err)

    @staticmethod
    def _wait_done(client):
        import time
        for _ in range(200):
            state = client.call("volume")["maintenance"]
            if state and state["state"] == "done":
                return
            assert not state or state["state"] != "failed", state
            time.sleep(0.02)
        raise RuntimeError("维护任务超时")

    def test_fresh_volume_full_v2_lifecycle(self):
        # 空目录直接由 v2 接管（v1 风格初始化），再确认切换并写入 GSW2。
        with service(lambda: spawn_v2(self.volume, takeover=True)) as (client, proc):
            status = client.call("volume")
            self.assertEqual(status["switch_state"], "takeover")
            self.assertEqual(status["seq"], 0)
            register(client)
            edit(client, 0, "fresh-1", [point(7, 7, reason="新卷首笔")])
        committed = run_cli(["commit-switch", "--volume", str(self.volume)])
        self.assertEqual(committed.returncode, 0, committed.stderr)
        with service(lambda: spawn_v2(self.volume)) as (client, proc):
            self.assertEqual(client.call("volume")["frame_magic"], "GSW2")
            edit(client, 1, "fresh-2", [point(8, 8, plane="bench", reason="切换后")])
            self.assertEqual(receipt(client, "fresh-1")["seq"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
