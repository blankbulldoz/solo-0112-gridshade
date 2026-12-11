"""卷格式代次标记 ``switch.json``。

状态机::

    （无标记，纯 v1 卷）
        │  v2 --takeover 首次开启
        ▼
    takeover   接管期：v2 只追加 GSW1 帧，旧版仍可随时回退开启
        │  v2 commit-switch（临时文件 + 原子 rename + 目录 fsync）
        ▼
    committed  确认切换：仅 v2 可开启，v1 必须明确拒绝且零写入

标记的发布全程使用原子替换，崩溃只会留下「无标记 / 完整旧标记 /
完整新标记」三种可判定结果；``.partial`` 临时文件不参与判定。
"""

from dataclasses import dataclass
from pathlib import Path

from gridshade.disk import atomic_write
from gridshade.encoding import decode, encode

from .errors import SwitchError, VolumeError

SWITCH_NAME = "switch.json"
SWITCH_PARTIAL = SWITCH_NAME + ".partial"
TAKEOVER = "takeover"
COMMITTED = "committed"
STATES = (TAKEOVER, COMMITTED)
MARKER_FORMAT = 2


@dataclass(frozen=True)
class SwitchMarker:
    state: str
    base_seq: int
    commit_generation: int
    published_by: str

    def wire(self):
        return {
            "format": MARKER_FORMAT,
            "state": self.state,
            "base_seq": self.base_seq,
            "commit_generation": self.commit_generation,
            "published_by": self.published_by,
        }


def marker_path(root):
    return Path(root) / SWITCH_NAME


def read_marker(root):
    """读取并校验标记；无标记返回 None，损坏标记拒绝开启。"""
    path = marker_path(root)
    if not path.exists():
        return None
    try:
        data = decode(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError("标记结构无效")
        if data.get("format") != MARKER_FORMAT or data.get("state") not in STATES:
            raise ValueError("标记版本或状态无效")
        base_seq = data["base_seq"]
        generation = data["commit_generation"]
        published_by = data["published_by"]
        if type(base_seq) is not int or base_seq < 0:
            raise ValueError("接管基线序号无效")
        if type(generation) is not int or generation <= 0:
            raise ValueError("提交代次无效")
        if not isinstance(published_by, str) or not published_by:
            raise ValueError("发布者标识无效")
        return SwitchMarker(data["state"], base_seq, generation, published_by)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise VolumeError("格式标记无法解析，卷代次不明确") from exc


def publish_marker(root, marker):
    atomic_write(marker_path(root), encode(marker.wire()))


def begin_takeover(root, base_seq, current_generation, *, published_by="gridshade2"):
    """v2 接管纯 v1 卷时发布 takeover 标记。"""
    existing = read_marker(root)
    if existing is not None:
        raise SwitchError("卷已存在格式标记，不能重复接管")
    marker = SwitchMarker(TAKEOVER, base_seq, current_generation + 1, published_by)
    publish_marker(root, marker)
    return marker


def commit_marker(marker):
    if marker.state != TAKEOVER:
        raise SwitchError("只有接管期的卷可以确认切换")
    return SwitchMarker(COMMITTED, marker.base_seq, marker.commit_generation, marker.published_by)
