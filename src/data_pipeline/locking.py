"""Cross-platform non-blocking advisory file lock (flock on POSIX, msvcrt on Windows)."""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import fcntl  # type: ignore
except ImportError:
    fcntl = None

try:
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None


class LockBusyError(RuntimeError):
    """Raised when another update job already holds the pipeline lock."""


class FileLock:
    def __init__(self, path: str | Path, *, run_id: Optional[str] = None, stale_after_sec: int = 0) -> None:
        self.path = Path(path)
        self.run_id = run_id or f"pid-{os.getpid()}"
        self.stale_after_sec = stale_after_sec
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(str(self.path), flags, 0o644)
        try:
            self._try_os_lock(fd)
        except OSError as exc:
            owner = ""
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                owner = os.read(fd, 512).decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            os.close(fd)
            raise LockBusyError(f"Lock busy at {self.path} (held by: {owner or 'unknown'})") from exc

        self._fd = fd
        payload = {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "run_id": self.run_id,
            "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
            "acquired_epoch": int(time.time()),
        }
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, (json.dumps(payload) + "\n").encode("utf-8"))
            os.fsync(fd)
        except OSError:
            pass

    def _try_os_lock(self, fd: int) -> None:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt is not None:
            os.lseek(fd, 0, os.SEEK_SET)
            # Ensure file has >= 1 byte so Windows locking works reliably
            st = os.fstat(fd)
            if st.st_size == 0:
                os.write(fd, b" ")
                os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            raise RuntimeError("No supported OS file locking mechanism available")

    def release(self) -> None:
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
