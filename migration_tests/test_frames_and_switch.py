"""v2 帧信封、状态标记与恢复判定的单元测试（标准库 unittest）。"""

import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from gridshade.rows import Row
from gridshade.errors import VolumeError as LegacyVolumeError

from gridshade2.frames import (LEGACY_MAGIC, V2_MAGIC, iter_transactions,
                               pack_legacy, pack_v2)
from gridshade2.switchmark import (COMMITTED, TAKEOVER, begin_takeover,
                                   commit_marker, marker_path, publish_marker,
                                   read_marker)
from gridshade2.errors import SwitchError, VolumeError


def rows(seq):
    return [Row("point/d/0001/0002/bench", seq,
                {"action": "mask", "reason": "单元", "revision": seq}),
            Row("receipt/d/r1", seq, {"request": "r1", "seq": seq})]


class FrameTests(unittest.TestCase):
    def test_legacy_roundtrip_and_byte_compat(self):
        from gridshade.frames import pack as v1_pack
        data = pack_legacy(rows(1))
        self.assertEqual(data, v1_pack(rows(1)))
        out = list(iter_transactions(io.BytesIO(data), allow_short_tail=False,
                                     allowed_magics=frozenset({LEGACY_MAGIC})))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0].seq, 1)

    def test_v2_roundtrip_with_blake2b(self):
        data = pack_v2(rows(2))
        self.assertTrue(data.startswith(V2_MAGIC))
        out = list(iter_transactions(io.BytesIO(data), allow_short_tail=False,
                                     allowed_magics=frozenset({V2_MAGIC})))
        self.assertEqual(out[0][1].key, "receipt/d/r1")

    def test_magic_gate_rejects_cross_generation(self):
        v2_frame = pack_v2(rows(3))
        with self.assertRaises(LegacyVolumeError):
            list(iter_transactions(io.BytesIO(v2_frame), allow_short_tail=False,
                                   allowed_magics=frozenset({LEGACY_MAGIC})))
        legacy_frame = pack_legacy(rows(3))
        with self.assertRaises(LegacyVolumeError):
            list(iter_transactions(io.BytesIO(legacy_frame), allow_short_tail=False,
                                   allowed_magics=frozenset({V2_MAGIC})))

    def test_corrupt_payload_rejected(self):
        data = bytearray(pack_v2(rows(4)))
        data[-1] ^= 0x01
        with self.assertRaises(LegacyVolumeError):
            list(iter_transactions(io.BytesIO(bytes(data)), allow_short_tail=False,
                                   allowed_magics=frozenset({V2_MAGIC})))

    def test_short_tail_only_allowed_on_last_generation(self):
        frame = pack_legacy(rows(5))
        torn = frame[: len(frame) - 7]
        with self.assertRaises(LegacyVolumeError):
            list(iter_transactions(io.BytesIO(torn), allow_short_tail=False,
                                   allowed_magics=frozenset({LEGACY_MAGIC})))
        gen = iter_transactions(io.BytesIO(torn), allow_short_tail=True,
                                allowed_magics=frozenset({LEGACY_MAGIC, V2_MAGIC}))
        try:
            next(gen)
        except StopIteration as stopped:
            # 短帧位置即起始位置，恢复层据此裁剪到零。
            self.assertEqual(stopped.value, 0)
        else:
            self.fail("短帧流应立即结束并返回有效偏移")

    def test_mixed_generation_stream(self):
        blob = pack_legacy(rows(6)) + pack_v2(rows(7))
        out = list(iter_transactions(io.BytesIO(blob), allow_short_tail=False,
                                     allowed_magics=frozenset({LEGACY_MAGIC, V2_MAGIC})))
        self.assertEqual([item[0].seq for item in out], [6, 7])


class SwitchMarkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_state_machine(self):
        self.assertIsNone(read_marker(self.root))
        marker = begin_takeover(self.root, base_seq=176, current_generation=4)
        self.assertEqual(marker.state, TAKEOVER)
        self.assertTrue(marker_path(self.root).exists())
        self.assertEqual(read_marker(self.root).state, TAKEOVER)
        with self.assertRaises(SwitchError):
            begin_takeover(self.root, 1, 1)
        committed = commit_marker(marker)
        publish_marker(self.root, committed)
        self.assertEqual(read_marker(self.root).state, COMMITTED)
        with self.assertRaises(SwitchError):
            commit_marker(committed)

    def test_partial_file_never_counts(self):
        begin_takeover(self.root, 1, 1)
        (self.root / "switch.json.partial").write_bytes(b"{")
        self.assertEqual(read_marker(self.root).state, TAKEOVER)

    def test_corrupt_marker_refuses_open(self):
        begin_takeover(self.root, 1, 1)
        marker_path(self.root).write_bytes(b"{not-json")
        with self.assertRaises(VolumeError):
            read_marker(self.root)


if __name__ == "__main__":
    unittest.main()
