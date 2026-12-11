"""v2 卷清单。

接管期沿用 v1 的 ``catalog.json`` 线格式（``format: 1``），保证旧版回退
开启时校验路径不变；确认切换并产生新一代段之后发布 ``format: 2``，
额外记录本清单发布时卷内现存的日志代次。读取侧同时接受两种清单。
"""

import re
from dataclasses import dataclass

from gridshade.disk import atomic_write
from gridshade.encoding import decode, encode
from gridshade.errors import VolumeError

from .journal import LOG_NAME

NAME = "catalog.json"
SEGMENT_NAME = re.compile(r"run-[a-f0-9]{32}\.seg\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
LEGACY_FORMAT = 1
CURRENT_FORMAT = 2


@dataclass(frozen=True)
class Manifest2:
    cutoff: int = 0
    high: int = 0
    refs: tuple = ()
    format: int = LEGACY_FORMAT

    def publish(self, root):
        payload = {"format": self.format, "cutoff": self.cutoff,
                   "high": self.high, "runs": self.refs}
        if self.format == CURRENT_FORMAT:
            payload["frame_generations"] = sorted(
                int(match[1]) for entry in root.iterdir()
                if (match := LOG_NAME.fullmatch(entry.name)))
        atomic_write(root / NAME, encode(payload))


def open_manifest(root):
    try:
        data = decode((root / NAME).read_bytes())
        cutoff, high, refs = data["cutoff"], data["high"], data["runs"]
        if type(data["format"]) is not int or data["format"] not in (LEGACY_FORMAT, CURRENT_FORMAT):
            raise ValueError("清单版本无效")
        if not isinstance(refs, list):
            raise ValueError("清单段列表无效")
        if any(type(word) is not int or word < 0 for word in (cutoff, high)) or (not cutoff and high):
            raise ValueError("清单位置无效")
        names = set()
        for ref in refs:
            name = ref["name"]
            if not SEGMENT_NAME.fullmatch(name) or not HASH.fullmatch(ref["sha256"]) or name in names:
                raise ValueError("段标识无效")
            if type(ref["rows"]) is not int or ref["rows"] < 0:
                raise ValueError("段行数无效")
            names.add(name)
        return Manifest2(cutoff, high, tuple(refs), data["format"])
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise VolumeError("卷清单无效") from exc
