"""The real agent's relay over the fake Docker, served by Uvicorn over TLS on a free local port.

It records the headers of every HTTP request it is sent, so that a test can show what reached
the agent, and can be stopped, and started again on the same port with a new identity.
"""

import asyncio
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import httpx
import uvicorn

import panoptes
from fakes.docker import FakeDocker, client_for
from panoptes.agent.keys import load_or_create_identity
from panoptes.agent.relay import ASGIApp, Receive, Send, create_relay

ADDRESS = "127.0.0.1"


class ServedAgent:
    def __init__(self, fake: FakeDocker, data_dir: Path, token: str) -> None:
        self.fake = fake
        self.token = token
        self.port = 0
        # The path and the headers, by lower-cased name, of each HTTP request, in order.
        self.requests: list[tuple[str, dict[str, str]]] = []
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self._upstream: httpx.AsyncClient | None = None
        self._use(data_dir)

    def _use(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.key_path, cert_path = load_or_create_identity(data_dir)
        self.cert_path = cert_path
        self.cert_pem = cert_path.read_text("ascii")

    def _recording(self, app: ASGIApp) -> ASGIApp:
        async def recorded(scope: MutableMapping[str, Any], receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]
                }
                self.requests.append((scope["path"], headers))
            await app(scope, receive, send)

        return recorded

    async def start(self) -> None:
        self._upstream = client_for(self.fake)
        relay = create_relay(
            self._upstream, self.token, self.data_dir / "revoked", version=panoptes.__version__
        )
        config = uvicorn.Config(
            self._recording(relay),
            host=ADDRESS,
            port=self.port,
            ssl_keyfile=str(self.key_path),
            ssl_certfile=str(self.cert_path),
            log_level="warning",
            # Uvicorn's own configuration stops its loggers propagating, which would hide its
            # records from a test that searches every record for the token.
            log_config=None,
            access_log=False,
            lifespan="off",
            ws="none",
            interface="asgi3",
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None and self._task is not None:
            # As a container that stops: a TLS connection closed politely would wait up to 30 s
            # for a pooled client to answer its close.
            for connection in list(self._server.server_state.connections):
                transport = getattr(connection, "transport", None)
                if transport is not None:
                    transport.abort()
            self._server.should_exit = True
            self._server.force_exit = True
            await self._task
            self._server = self._task = None
        if self._upstream is not None:
            await self._upstream.aclose()
            self._upstream = None

    async def restart_as(self, data_dir: Path) -> None:
        """Start again on the same port with the identity in `data_dir`, as an agent whose data
        volume was lost would, recording afresh."""
        await self.stop()
        self._use(data_dir)
        self.requests = []
        await self.start()
