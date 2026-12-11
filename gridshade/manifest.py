import re
from dataclasses import dataclass

from .disk import atomic_write
from .encoding import decode, encode
from .errors import VolumeError

NAME = "catalog.json"
SEGMENT_NAME = re.compile(r"run-[a-f0-9]{32}\.seg\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")


@dataclass(frozen=True)
class Manifest:
    cutoff: int = 0
    high: int = 0
    refs: tuple = ()

    def publish(self, root):
        atomic_write(root / NAME, encode({"format": 1, "cutoff": self.cutoff, "high": self.high, "runs": self.refs}))


def open_manifest(root):
    try:
        data = decode((root / NAME).read_bytes())
        cutoff, high, refs = data["cutoff"], data["high"], data["runs"]
        if type(data["format"]) is not int or data["format"] != 1 or not isinstance(refs, list):
            raise ValueError("清单版本无效")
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
        return Manifest(cutoff, high, tuple(refs))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise VolumeError("卷清单无效") from exc
