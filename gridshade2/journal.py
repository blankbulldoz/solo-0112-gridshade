"""v2 日志代管理。

文件命名、代次连续性、O_APPEND 追加与 fsync 约定与 v1 完全一致，
差异仅在帧信封由卷状态决定：

* takeover：只写 GSW1，旧版程序回退开启时可原样重放；
* committed：新代次写 GSW2，旧代次里的 GSW1 帧继续可读。
"""

import os
import re

from gridshade.disk import sync_dir, write_all
from gridshade.errors import VolumeError

from .frames import LEGACY_MAGIC, V2_MAGIC, iter_transactions, pack_legacy, pack_v2

LOG_NAME = re.compile(r"journal-(\d{12})\.wal\Z")


def log_path(root, generation):
    return root / f"journal-{generation:012d}.wal"


def generations(root, cutoff):
    result = sorted(int(match[1]) for entry in root.iterdir()
                    if (match := LOG_NAME.fullmatch(entry.name)) and int(match[1]) > cutoff)
    if any(generation != cutoff + i for i, generation in enumerate(result, 1)) or not result:
        raise VolumeError("日志代缺失或不连续")
    return result


def create_log(root, generation):
    fd = os.open(log_path(root, generation), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    sync_dir(root)


def scan(root, generation, tail, allowed_magics):
    with log_path(root, generation).open("rb") as stream:
        valid_size = yield from iter_transactions(
            stream, allow_short_tail=tail, allowed_magics=allowed_magics)
        if tail:
            return valid_size


def truncate_tail(root, generation, valid_size):
    path = log_path(root, generation)
    original_size = path.stat().st_size
    if valid_size == original_size:
        return 0
    with path.open("r+b") as stream:
        stream.truncate(valid_size)
        os.fsync(stream.fileno())
    return original_size - valid_size


class Journal2:
    """当前写代日志；``frame_magic`` 决定追加哪种信封。"""

    def __init__(self, root, generation, frame_magic):
        if frame_magic not in (LEGACY_MAGIC, V2_MAGIC):
            raise ValueError("未知日志帧代次")
        self.generation = generation
        self.frame_magic = frame_magic
        self._fd = os.open(log_path(root, generation), os.O_WRONLY | os.O_APPEND)

    def append(self, rows):
        frame = pack_v2(rows) if self.frame_magic == V2_MAGIC else pack_legacy(rows)
        write_all(self._fd, frame)
        os.fsync(self._fd)

    def close(self):
        os.close(self._fd)
