"""Per-home single-owner OS file lock and `instance.json` discovery for IPC multiplexing."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOCK_FILE = "owner.lock"
INSTANCE_FILE = "instance.json"


def home_key(home_folder: str | os.PathLike[str]) -> str:
    """Return a stable, filesystem-safe key uniquely identifying a home folder."""
    canon = os.path.normcase(os.path.realpath(os.fspath(home_folder)))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class InstanceInfo:
    """Connection metadata written by the single owner for secondary processes."""

    pid: int
    ipc_url: str
    ipc_token: str
    gui_url: str

    def to_json(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "ipc_url": self.ipc_url,
            "ipc_token": self.ipc_token,
            "gui_url": self.gui_url,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "InstanceInfo | None":
        try:
            pid = int(data["pid"])
            ipc_url = str(data["ipc_url"])
            ipc_token = str(data["ipc_token"])
            gui_url = str(data["gui_url"])
        except (KeyError, TypeError, ValueError):
            return None
        if pid <= 0 or not ipc_url or not ipc_token:
            return None
        return cls(pid=pid, ipc_url=ipc_url, ipc_token=ipc_token, gui_url=gui_url)


def _try_lock_file(fh: Any) -> bool:
    if os.name == "nt":
        import msvcrt

        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:
        import fcntl

        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _unlock_file(fh: Any) -> None:
    if os.name == "nt":
        import msvcrt

        with contextlib.suppress(OSError):
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        with contextlib.suppress(OSError):
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class InstanceLock:
    """Non-blocking per-home OS lock paired with atomic `instance.json` read/write."""

    def __init__(self, lock_dir: Path) -> None:
        self.lock_dir = Path(lock_dir)
        self.lock_path = self.lock_dir / LOCK_FILE
        self.info_path = self.lock_dir / INSTANCE_FILE
        self._fh: Any = None
        self._owned = False

    @property
    def owned(self) -> bool:
        return self._owned

    def acquire(self) -> bool:
        if self._owned:
            return True
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+b")
        if not _try_lock_file(fh):
            fh.close()
            return False
        self._fh = fh
        self._owned = True
        return True

    def write_info(self, info: InstanceInfo) -> None:
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(info.to_json(), ensure_ascii=False, indent=2).encode("utf-8")
        fd, tmp = tempfile.mkstemp(prefix=".instance.", suffix=".tmp", dir=str(self.lock_dir))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, self.info_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def read_info(self) -> InstanceInfo | None:
        try:
            raw = json.loads(self.info_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return None
        if not isinstance(raw, Mapping):
            return None
        return InstanceInfo.from_json(raw)

    def release(self) -> None:
        if self._owned:
            info = self.read_info()
            if info is not None and info.pid == os.getpid():
                with contextlib.suppress(OSError):
                    self.info_path.unlink(missing_ok=True)
        fh, self._fh = self._fh, None
        self._owned = False
        if fh is not None:
            _unlock_file(fh)
            with contextlib.suppress(OSError):
                fh.close()
