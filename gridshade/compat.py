"""向后兼容守卫。

v1 服务在取得卷写租约之后、读取或写入任何卷内字节之前先检查持久格式
标记。卷一旦被 v2 程序确认切换（``switch.json`` 处于 ``committed``），
旧程序必须明确拒绝开启，并且不创建、不改写任何卷内文件。
"""

from pathlib import Path

from .encoding import decode
from .errors import VolumeError

SWITCH_NAME = "switch.json"
SWITCH_PARTIAL = SWITCH_NAME + ".partial"
COMMITTED = "committed"
TAKEOVER = "takeover"


def read_switch(root):
    """返回卷的格式标记，没有标记时返回 None。

    标记文件由 v2 程序以「临时文件 + 原子 rename」方式发布，因此磁盘上
    只会出现完整文件或缺失文件；损坏文件按未完成发布处理。
    """
    path = Path(root) / SWITCH_NAME
    if not path.exists():
        return None
    try:
        data = decode(path.read_bytes())
        if not isinstance(data, dict):
            return None
        state = data.get("state")
        if state not in (TAKEOVER, COMMITTED):
            return None
        return data
    except (OSError, ValueError):
        return None


def ensure_legacy_open(root):
    """旧版开启前的唯一判定点。

    只读取 ``switch.json``：不存在或处于接管期（仍保留回退机会）时放行；
    已确认切换时抛出 :class:`VolumeError`。此函数不执行任何写操作，
    ``.partial`` 临时文件也不影响判定。
    """
    marker = read_switch(root)
    if marker is not None and marker.get("state") == COMMITTED:
        raise VolumeError("REFUSED_VOLUME_SWITCHED：卷已切换到持久格式 v2，旧版程序不得开启")
    return marker
