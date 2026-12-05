import errno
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


def check_web_dir(web_dir: Path) -> None:
    if not (web_dir / "index.html").is_file():
        raise StartupError(
            f"PANOPTES_WEB_DIR is {web_dir}, which is not a directory containing index.html."
        )


def port_in_use(host: str, port: int) -> bool:
    """Whether something on this machine listens on the port, as a running hub would.

    Raises the OSError of any other reason the port could not be bound.
    """
    family, kind, proto, _, address = socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
    )[0]
    with socket.socket(family, kind, proto) as probe:
        # Match the server, so sockets left in TIME_WAIT by a restart are not mistaken for a
        # running process.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(address)
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return True
            raise
    return False


def check_port_free(host: str, port: int) -> None:
    try:
        in_use = port_in_use(host, port)
    except OSError as error:
        raise StartupError(
            f"Cannot listen on {host} port {port} ({error.strerror}). "
            "Check PANOPTES_HOST and PANOPTES_PORT."
        ) from None
    if in_use:
        raise StartupError(f"Port {port} is already in use. Set PANOPTES_PORT to a free port.")
