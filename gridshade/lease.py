import fcntl
import os
import socket
from pathlib import Path
from time import monotonic, sleep, time

from .disk import atomic_write, sync_dir
from .encoding import decode, encode
from .errors import VolumeContended

NOTE_NAME = "owner.note"


def read_owner(root):
    """Read the last owner note without taking the lease."""
    try:
        data = (Path(root) / NOTE_NAME).read_bytes()
    except OSError:
        return None
    try:
        note = decode(data)
        return note if isinstance(note, dict) else {"raw": True}
    except ValueError:
        return {"raw": True}


class VolumeLease:
    def __init__(self, path, wait=0.0):
        self.path = Path(path).resolve()
        self.path.mkdir(exist_ok=True)
        sync_dir(self.path.parent)
        self.fd = os.open(self.path / "owner.lock", os.O_CREAT | os.O_RDWR, 0o600)
        deadline = monotonic() + wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError as exc:
                if monotonic() >= deadline:
                    owner = read_owner(self.path) or {}
                    self.close()
                    raise VolumeContended(
                        f"卷已由另一个进程占用（写者 {owner.get('writer', '未知')}，"
                        f"pid {owner.get('pid', '未知')}）", owner) from exc
                sleep(0.05)
            except OSError:
                self.close()
                raise

    def note(self, state, **fields):
        """Publish a durable operator note; the lease file itself stays untouched."""
        note = {"state": state, "pid": os.getpid(), "host": socket.gethostname(),
                "updated": round(time(), 3), **fields}
        atomic_write(self.path / NOTE_NAME, encode(note))

    def close(self):
        os.close(self.fd)


def lease_held(root):
    """Whether some process currently owns the volume, without taking the lease."""
    fd = os.open(Path(root) / "owner.lock", os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def observe(path):
    """Public entry: who owns this volume and what did they leave behind."""
    root = Path(path).resolve()
    if not (root / "owner.lock").exists():
        return {"held": False, "owner": None, "state": "empty", "stopped": None}
    note = read_owner(root)
    held = lease_held(root)
    served = note if note and note.get("state") == "serving" else None
    return {"held": held, "owner": note, "stopped": note if not held else None,
            "served_after_stop": bool(served and not held),
            "state": "held" if held else ("stale-note" if note else "free")}
