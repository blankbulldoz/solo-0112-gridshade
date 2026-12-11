"""v2 卷开启、校验与重放。

开启时先判定 ``switch.json`` 状态，再按状态施加强约束：

* takeover：清单必须为 format 1，所有日志帧必须是 GSW1，旧版随时可回退；
* committed：代次小于 ``boundary_generation`` 的日志只许 GSW1，
  边界及之后只许 GSW2；清单允许 format 1（尚未刷段）或 format 2。

段摘要、序号边界、日志代连续性与事务序号连续性沿用 v1 规则；仅最后一代
末端的短帧可裁，其余损坏一律拒绝开启。
"""

from dataclasses import dataclass
from time import monotonic

from gridshade.errors import VolumeError
from gridshade.index import VersionIndex
from gridshade.manifest import NAME
from gridshade.recovery import discard_obsolete as legacy_discard
from gridshade.recovery import open_volume as legacy_open
from gridshade.segments import open_segment

from .frames import LEGACY_MAGIC, V2_MAGIC
from .journal import generations, scan, truncate_tail
from .manifest import LEGACY_FORMAT, Manifest2, open_manifest
from .switchmark import (COMMITTED, TAKEOVER, SwitchMarker, begin_takeover,
                         read_marker)


@dataclass(frozen=True)
class Opened2:
    manifest: object
    segments: list
    active: VersionIndex
    generation: int
    high: int
    marker: SwitchMarker
    frame_magic: bytes
    report: dict


def _allowed_magics(state, generation, boundary):
    if state == TAKEOVER:
        return frozenset({LEGACY_MAGIC})
    return frozenset({LEGACY_MAGIC}) if generation < boundary else frozenset({V2_MAGIC})


def _replay(root, manifest, state, boundary):
    segments = [open_segment(root, ref, manifest.high) for ref in manifest.refs]
    logs = generations(root, manifest.cutoff)
    active = VersionIndex()
    high = manifest.high
    trimmed = 0
    frame_counts = {LEGACY_MAGIC: 0, V2_MAGIC: 0}
    for generation in logs:
        allowed = _allowed_magics(state, generation, boundary)
        magic = V2_MAGIC if V2_MAGIC in allowed else LEGACY_MAGIC
        reader = scan(root, generation, generation == logs[-1], allowed)
        try:
            while True:
                rows = next(reader)
                if rows[0].seq != high + 1:
                    raise VolumeError("日志事务序号不连续")
                active.add(rows)
                high += 1
                frame_counts[magic] += 1
        except StopIteration as end:
            if end.value is not None:
                trimmed = truncate_tail(root, generation, end.value)
        finally:
            reader.close()
    return segments, active, logs[-1], high, trimmed, frame_counts


def open_volume(root, *, takeover_requested):
    started = monotonic()
    marker = read_marker(root)
    if marker is None and not takeover_requested:
        raise VolumeError("卷尚未由 v2 接管；首次接管请显式使用 --takeover")
    if marker is not None and marker.state == COMMITTED and takeover_requested:
        raise VolumeError("卷已确认切换到 v2，不能再次接管")

    fresh = not (root / NAME).exists()
    if fresh:
        if not takeover_requested:
            raise VolumeError("卷尚未由 v2 接管；首次接管请显式使用 --takeover")
        # 与 v1 相同的新卷初始化：空目录才允许，建成首代空日志与空清单。
        legacy = legacy_open(root)
        manifest = Manifest2(legacy.manifest.cutoff, legacy.manifest.high,
                             legacy.manifest.refs, LEGACY_FORMAT)
        generation, high, active, trimmed = legacy.generation, legacy.high, legacy.active, 0
        frame_counts = {LEGACY_MAGIC: 0, V2_MAGIC: 0}
        segments = []
    else:
        manifest = open_manifest(root)
        if marker is None and manifest.format != LEGACY_FORMAT:
            raise VolumeError("接管目标不是纯 v1 卷")
        if marker is not None and marker.state == TAKEOVER and manifest.format != LEGACY_FORMAT:
            raise VolumeError("接管期清单必须保持 v1 格式")
        boundary = marker.commit_generation if marker and marker.state == COMMITTED else 0
        state = marker.state if marker is not None else TAKEOVER
        segments, active, generation, high, trimmed, frame_counts = _replay(
            root, manifest, state, boundary)

    published = False
    if marker is None:
        # 完整校验通过后才落接管标记，损坏的 v1 卷不会被盖章。
        marker = begin_takeover(root, high, generation)
        published = True

    legacy_discard(root, manifest)
    # 清理确认切换崩溃注入留下的临时文件（仅本程序会产生该名字）。
    crash_partial = root / "switch-crash.partial"
    if crash_partial.exists():
        crash_partial.unlink()
    frame_magic = LEGACY_MAGIC if marker.state == TAKEOVER else V2_MAGIC
    report = {
        "mode": marker.state,
        "checkpoint": manifest.high,
        "replayed": high - manifest.high,
        "trimmed_bytes": trimmed,
        "legacy_frames": frame_counts[LEGACY_MAGIC],
        "v2_frames": frame_counts[V2_MAGIC],
        "marker_published": published,
        "boundary_generation": marker.commit_generation,
        "open_ms": round((monotonic() - started) * 1000, 2),
    }
    return Opened2(manifest, segments, active, generation, high, marker, frame_magic, report)
