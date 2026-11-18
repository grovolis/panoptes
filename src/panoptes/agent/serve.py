"""Starting the agent: its settings, leaving root, its identity, and the relay served over TLS."""

import logging
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import uvicorn

from panoptes.agent.keys import fingerprint, load_or_create_identity
from panoptes.agent.protocol import AGENT_PORT
from panoptes.agent.relay import create_relay
from panoptes.ports import RULE, parse_port
from panoptes.privileges import drop_privileges

logger = logging.getLogger(__name__)

TOKEN_VARIABLE = "PANOPTES_AGENT_TOKEN"  # noqa: S105  (the name, not the token)
PORT_VARIABLE = "PANOPTES_AGENT_PORT"
DOCKER_HOST_VARIABLE = "PANOPTES_DOCKER_HOST"
DATA_DIR_VARIABLE = "PANOPTES_DATA_DIR"
DEFAULT_DOCKER_HOST = "unix:///var/run/docker.sock"
DEFAULT_DATA_DIR = "/data"
REVOKED_FILE = "revoked"
# What secrets.token_urlsafe(32) makes.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
# As the hub's Docker source: the hub's own time-outs then decide, end to end.
CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 30.0
# The hub reads one stream at a time; this bounds what a flood of connections can hold open.
MAX_CONNECTIONS = 32


class _Unusable(Exception):
    """A setting the agent cannot start with, said in one sentence that never repeats a secret."""


@dataclass(frozen=True)
class AgentSettings:
    token: str = field(repr=False)
    port: int
    docker_host: str
    data_dir: Path

    @property
    def socket_path(self) -> Path | None:
        if self.docker_host.startswith("unix://"):
            return Path(self.docker_host.removeprefix("unix://"))
        return None


def read_settings(environ: Mapping[str, str]) -> AgentSettings:
    token = environ.get(TOKEN_VARIABLE, "")
    if not _TOKEN.fullmatch(token):
        raise _Unusable(
            f"{TOKEN_VARIABLE} must be set to the token in the snippet the hub's Add host screen "
            "gave, 43 letters, digits, - and _."
        )
    raw_port = environ.get(PORT_VARIABLE)
    port = AGENT_PORT
    if raw_port is not None:
        try:
            port = parse_port(raw_port)
        except ValueError:
            raise _Unusable(f"{PORT_VARIABLE} must be {RULE} (got {raw_port!r}).") from None
    docker_host = environ.get(DOCKER_HOST_VARIABLE, DEFAULT_DOCKER_HOST)
    scheme = next((s for s in ("unix://", "tcp://") if docker_host.startswith(s)), None)
    if scheme is None or len(docker_host) == len(scheme):
        # The value is not repeated: it can hold a user name and password.
        raise _Unusable(
            f"{DOCKER_HOST_VARIABLE} must be unix:// followed by the path of a socket, or tcp:// "
            "followed by a host and port."
        )
    data_dir = environ.get(DATA_DIR_VARIABLE, DEFAULT_DATA_DIR)
    if not data_dir.strip():
        raise _Unusable(f"{DATA_DIR_VARIABLE} must be left unset or given a value.")
    return AgentSettings(token, port, docker_host, Path(data_dir))


def run_agent(environ: Mapping[str, str]) -> int:
    try:
        settings = read_settings(environ)
    except _Unusable as error:
        print(f"panoptes: error: {error}", file=sys.stderr)
        return 2
    drop_privileges(socket_path=settings.socket_path)
    # The revoked tokens' hashes are the agent's alone; the certificate is made readable itself.
    os.umask(0o077)
    key_path, cert_path = load_or_create_identity(settings.data_dir)
    _configure_logging()
    import panoptes

    app = create_relay(
        _docker_client(settings.docker_host),
        settings.token,
        settings.data_dir / REVOKED_FILE,
        version=panoptes.__version__,
    )
    config = uvicorn.Config(
        app,
        host="0.0.0.0",  # noqa: S104  (the hub connects from another host)
        port=settings.port,
        ssl_keyfile=str(key_path),
        ssl_certfile=str(cert_path),
        # An access line would carry each path and address; refusals are logged here by kind.
        access_log=False,
        log_level="warning",
        lifespan="off",
        ws="none",
        interface="asgi3",
        # The lockout counts the connection's own address, which no header may replace.
        proxy_headers=False,
        server_header=False,
        limit_concurrency=MAX_CONNECTIONS,
    )
    logger.info(
        "Panoptes agent ready on port %d. Fingerprint: %s",
        settings.port,
        fingerprint(cert_path.read_text("ascii")),
    )
    uvicorn.Server(config).run()
    return 0


def _docker_client(docker_host: str) -> httpx.AsyncClient:
    timeout = httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)
    if docker_host.startswith("unix://"):
        return httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=docker_host.removeprefix("unix://")),
            base_url="http://docker",
            timeout=timeout,
            trust_env=False,
        )
    return httpx.AsyncClient(
        base_url=f"http://{docker_host.removeprefix('tcp://')}", timeout=timeout, trust_env=False
    )


def _configure_logging() -> None:
    agent = logging.getLogger("panoptes.agent")
    agent.setLevel(logging.INFO)
    if not agent.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        agent.addHandler(handler)
