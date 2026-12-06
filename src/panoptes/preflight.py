import errno
import fcntl
import os
import socket
import tempfile
from pathlib import Path

from panoptes.errors import StartupError

# Whatever the commands that open the database write is their user's alone: the database will
# hold what Panoptes signs in with.
PRIVATE_UMASK = 0o077


def keep_files_private() -> None:
    os.umask(PRIVATE_UMASK)


def prepare_data_dir(data_dir: Path) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        # Permission bits lie on bind mounts and network file systems, so write something.
        with tempfile.TemporaryFile(dir=data_dir):
            pass
    except FileExistsError:
        raise StartupError(f"Data directory {data_dir} is not a directory.") from None
    except OSError as error:
        raise StartupError(
            f"Data directory {data_dir} is not writable by user {os.getuid()} "
            f"({_reason(error)}). Mount a volume this user can write to."
        ) from None
    # A database made before the umask was set may be readable by anyone on the host.
    for path in data_dir.glob("panoptes.db*"):
        try:
            if path.is_file() and path.stat().st_mode & 0o077:
                path.chmod(0o600)
        except OSError:
            pass  # someone else's file: opening it says what is wrong, more plainly


def _reason(error: OSError) -> str:
    return error.strerror or type(error).__name__


# Held by a running hub for its whole life, so that a second hub or `panoptes restore` on the same
# volume, in this container or another, can tell. flock's lock goes with the process however it
# ends, so a hub killed outright leaves none behind.
HUB_LOCK = "hub.lock"


class LockHeld(Exception):
    """Another process holds the hub's lock."""


def take_hub_lock(data_dir: Path) -> int:
    """Lock `hub.lock` for as long as the returned descriptor stays open.

    Raises LockHeld while another process holds it, and the OSError of a file system that keeps
    no locks. The file is never removed, so that two processes never lock two different files.
    """
    descriptor = os.open(data_dir / HUB_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        raise LockHeld from None
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


def check_web_dir(web_dir: Path) -> None:
    if not (web_dir / "index.html").is_file():
        raise StartupError(
            f"PANOPTES_WEB_DIR is {web_dir}, which is not a directory containing index.html."
        )


def check_port_free(host: str, port: int) -> None:
    bind_port(host, port, "PANOPTES_PORT").close()


def bind_port(host: str, port: int, variable: str) -> socket.socket:
    """A socket bound to the port and not yet listening, so that nothing connects until a server
    takes it. Made as Uvicorn makes the hub's own: one address family, chosen by the host, and an
    IPv6 socket for IPv6 alone, as asyncio's listeners are."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    bound = socket.socket(family, socket.SOCK_STREAM)
    try:
        # Match the server, so sockets left in TIME_WAIT by a restart are not mistaken for a
        # running process.
        bound.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            bound.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        bound.bind((host, port))
    except OSError as error:
        bound.close()
        if error.errno == errno.EADDRINUSE:
            raise StartupError(
                f"Port {port} is already in use. Set {variable} to a free port."
            ) from None
        raise StartupError(
            f"Cannot listen on {host} port {port} ({error.strerror}). "
            f"Check PANOPTES_HOST and {variable}."
        ) from None
    return bound
