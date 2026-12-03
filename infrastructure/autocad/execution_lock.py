"""Cross-process execution lock and in-flight marker.

One desktop AutoCAD executes one job at a time. A thread lock is not enough:
the CLI and the MCP server are separate processes, so the lock has to live on
the filesystem.

The in-flight marker exists for a harder problem. ``SendCommand`` is
synchronous, but if the Python process dies or times out while AutoCAD is still
drawing, nobody knows how much was drawn. A marker written before the command
and cleared after the response is parsed turns that into a detectable state, so
the next run refuses to blindly repeat a mutation that may already have
happened.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from domain.exceptions import AutoCADBusyError, CadAutomationError
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.lock")

#: Maximum age of an unreadable lock before it may be recovered.
STALE_AFTER_S = 1800.0


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        from ctypes import WinDLL, get_last_error, wintypes

        kernel = WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
        if not process:
            return get_last_error() != 87  # ERROR_INVALID_PARAMETER, unknown PID
        try:
            return kernel.WaitForSingleObject(process, 0) != 0  # WAIT_OBJECT_0, exited
        finally:
            kernel.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class ExecutionLock:
    """An exclusive, cross-process lock keyed on one AutoCAD instance."""

    def __init__(self, lock_dir: Path, key: str = "autocad", timeout_s: float = 300.0) -> None:
        self.path = Path(lock_dir) / f"{key}.lock"
        self.timeout_s = timeout_s
        self._held = False

    def _write(self) -> None:
        payload = {
            "pid": os.getpid(),
            "acquired_at": datetime.now(timezone.utc).isoformat(),
            "host": os.environ.get("COMPUTERNAME", ""),
        }
        fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, json.dumps(payload).encode("utf-8"))
        finally:
            os.close(fd)

    def _owner(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _clear_if_stale(self) -> bool:
        owner = self._owner()
        pid = int(owner.get("pid", 0) or 0)
        try:
            age = time.time() - self.path.stat().st_mtime
        except OSError:
            return True

        if (pid > 0 and not _process_alive(pid)) or (pid == 0 and age > STALE_AFTER_S):
            log.warning("clearing stale lock (pid %s)", pid)
            if self._owner() == owner:
                self.path.unlink(missing_ok=True)
                return True
        return False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                self._write()
                self._held = True
                return
            except FileExistsError:
                if self._clear_if_stale():
                    continue
                if time.monotonic() >= deadline:
                    owner = self._owner()
                    raise AutoCADBusyError(
                        "Another drawing job holds the AutoCAD execution lock. "
                        "One AutoCAD instance runs one job at a time.",
                        details={"lock": str(self.path), "owner": owner},
                    )
                time.sleep(0.5)

    def release(self) -> None:
        if self._held:
            self.path.unlink(missing_ok=True)
            self._held = False

    def __enter__(self) -> "ExecutionLock":
        self.acquire()
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


class InFlightMarker:
    """Records that a CAD mutation was started but not yet confirmed."""

    def __init__(self, lock_dir: Path, job_id: str) -> None:
        self.dir = Path(lock_dir)
        self.path = self.dir / "in_flight.json"
        self.job_id = job_id

    def existing(self) -> dict | None:
        if not self.path.is_file():
            return None
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"job_id": "unknown", "note": "marker unreadable"}

    def assert_clear(self) -> None:
        """Refuse to start while an earlier mutation's outcome is unknown."""
        stale = self.existing()
        if stale is None:
            return
        raise CadAutomationError(
            "A previous drawing job was interrupted while AutoCAD was mutating a "
            "drawing, and its completion state is unknown. Nothing will be retried "
            "automatically: inspect that job's drawing, then delete the marker file "
            "to continue.",
            details={
                "marker": str(self.path),
                "interrupted_job": stale.get("job_id"),
                "started_at": stale.get("started_at"),
                "document": stale.get("document"),
            },
        )

    def set(self, document: str, request_path: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "job_id": self.job_id,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "pid": os.getpid(),
                    "document": document,
                    "request": request_path,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


@contextmanager
def cad_execution(lock_dir: Path, job_id: str, timeout_s: float = 300.0):
    """Serialise one CAD mutation and expose its in-flight marker."""
    lock = ExecutionLock(lock_dir, timeout_s=timeout_s)
    marker = InFlightMarker(lock_dir, job_id)
    lock.acquire()
    try:
        marker.assert_clear()
        yield marker
    finally:
        lock.release()
