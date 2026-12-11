import os
import re

from .disk import sync_dir, write_all
from .errors import VolumeError
from .frames import pack, transactions

LOG_NAME = re.compile(r"journal-(\d{12})\.wal\Z")


def log_path(root, generation):
    return root / f"journal-{generation:012d}.wal"


def generations(root, cutoff):
    result = sorted(int(match[1]) for entry in root.iterdir() if (match := LOG_NAME.fullmatch(entry.name)) and int(match[1]) > cutoff)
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


def scan(root, generation, tail):
    with log_path(root, generation).open("rb") as stream:
        yield from transactions(stream, allow_short_tail=tail)
        if tail:
            return stream.tell()


def truncate_tail(root, generation, valid_size):
    path = log_path(root, generation)
    original_size = path.stat().st_size
    if valid_size == original_size:
        return 0
    with path.open("r+b") as stream:
        stream.truncate(valid_size)
        os.fsync(stream.fileno())
    return original_size - valid_size


class Journal:
    def __init__(self, root, generation):
        self.generation = generation
        self._fd = os.open(log_path(root, generation), os.O_WRONLY | os.O_APPEND)

    def append(self, rows):
        write_all(self._fd, pack(rows))
        os.fsync(self._fd)

    def close(self):
        os.close(self._fd)
