import fcntl
import os
from pathlib import Path

from .disk import sync_dir
from .errors import VolumeError


class VolumeLease:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(exist_ok=True)
        sync_dir(self.path.parent)
        self.fd = os.open(self.path / "owner.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.close()
            raise VolumeError("卷已由另一个进程占用") from exc
        except OSError:
            self.close()
            raise

    def close(self):
        os.close(self.fd)
