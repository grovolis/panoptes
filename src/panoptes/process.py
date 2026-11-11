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


# What says two processes run on the same machine since the same boot, in the same pid namespace,
# so that one may judge by its own process table whether the other has ended. A hostname alone
# does not: two containers can be given the same one and share a volume.
PLACE = ("host", "boot", "pid_ns")


def _boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
    except OSError:
        return None


def _pid_namespace() -> int | None:
    try:
        return os.stat("/proc/self/ns/pid").st_ino
    except OSError:
        return None


def identity() -> dict[str, object]:
    pid = os.getpid()
    return {
        "host": socket.gethostname(),
        "boot": _boot_id(),
        "pid_ns": _pid_namespace(),
        "pid": pid,
        "started": start_time(pid),
    }


def same_place(owner: Mapping[str, object], mine: Mapping[str, object]) -> bool:
    """Whether `owner` ran where `mine` does; a lease that does not say counts as elsewhere."""
    return all(key in owner and owner[key] == mine.get(key) for key in PLACE)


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
