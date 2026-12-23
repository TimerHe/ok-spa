"""In-memory ownership lease for one game process launched by this ok-spa run.

Only successful, user-intended launches from this process record a lease.  A
user's pre-existing game, a restored window, an MCP probe or a child-session
helper never writes the parent's lease.  No token or secret is persisted.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import threading

import psutil


@dataclass(frozen=True)
class GameProcessLease:
    pid: int
    create_time: float
    exe: str


_LOCK = threading.Lock()
_current: GameProcessLease | None = None


def _read_process_identity(pid: int) -> tuple[float, str] | None:
    """Return create_time/exe only when both are readable; never guess."""
    try:
        process = psutil.Process(pid)
        create_time = float(process.create_time())
        exe = process.exe()
        if not math.isfinite(create_time) or create_time <= 0 or not exe:
            return None
        return create_time, str(exe)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError, ValueError):
        return None


def remember_game_lease(pid: int) -> GameProcessLease | None:
    """Atomically replace the lease after re-reading a real process identity."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    identity = _read_process_identity(pid)
    if identity is None:
        return None
    create_time, exe = identity
    value = GameProcessLease(pid=pid, create_time=create_time, exe=exe)
    global _current
    with _LOCK:
        _current = value
    return value


def current_game_lease() -> GameProcessLease | None:
    """The lease from the latest successful own launch in this process."""
    with _LOCK:
        return _current


def clear_game_lease() -> None:
    """Forget ownership (used when the owning app session ends/tests)."""
    global _current
    with _LOCK:
        _current = None


def probe_game_lease(lease: GameProcessLease | None) -> str | None:
    """Return ``alive`` / ``exited`` / ``unknown`` without trusting PID reuse."""
    if lease is None:
        return None
    try:
        process = psutil.Process(lease.pid)
        create_time = float(process.create_time())
        if abs(create_time - lease.create_time) > 1e-3:
            return "exited"
        if process.status() == psutil.STATUS_ZOMBIE:
            return "exited"
        return "alive"
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return "exited"
    except (psutil.AccessDenied, OSError):
        return "unknown"
