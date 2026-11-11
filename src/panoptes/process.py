"""Who holds the run lease, told precisely enough to know when its holder has gone."""

import os
import socket
from collections.abc import Mapping
from pathlib import Path


def start_time(pid: int) -> int | None:
    """When the process started, in clock ticks since boot, or None where /proc cannot say."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The command name, in parentheses, may hold spaces; the start time is the 22nd field.
    fields = stat.rpartition(")")[2].split()
    try:
        return int(fields[19])
    except IndexError, ValueError:
        return None


def identity() -> dict[str, object]:
    pid = os.getpid()
    return {"host": socket.gethostname(), "pid": pid, "started": start_time(pid)}


def has_gone(owner: Mapping[str, object]) -> bool:
    """Whether the process `owner` describes, on this host, is no longer running: its pid is free,
    or now belongs to a process that started at another time."""
    pid = owner.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    started = owner.get("started")
    return started is not None and started != start_time(pid)
