import errno
import os
import socket
import tempfile
from pathlib import Path

from panoptes.errors import StartupError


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
            f"({error.strerror}). Mount a volume this user can write to."
        ) from None


def check_web_dir(web_dir: Path) -> None:
    if not (web_dir / "index.html").is_file():
        raise StartupError(
            f"PANOPTES_WEB_DIR is {web_dir}, which is not a directory containing index.html."
        )


def check_port_free(host: str, port: int) -> None:
    try:
        family, kind, proto, _, address = socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )[0]
        with socket.socket(family, kind, proto) as probe:
            # Match the server, so sockets left in TIME_WAIT by a restart are not mistaken for a
            # running process.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(address)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            raise StartupError(
                f"Port {port} is already in use. Set PANOPTES_PORT to a free port."
            ) from None
        raise StartupError(
            f"Cannot listen on {host} port {port} ({error.strerror}). "
            "Check PANOPTES_HOST and PANOPTES_PORT."
        ) from None
