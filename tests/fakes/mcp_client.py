"""A program reaching the hub's /mcp with a bearer token, through the official SDK's client, over
the app itself rather than a socket."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from mcp.client import Client
from mcp.client.client import ConnectMode
from mcp.client.streamable_http import streamable_http_client
from starlette.types import ASGIApp

BASE = "http://test"


@asynccontextmanager
async def connect(app: ASGIApp, token: str, *, mode: ConnectMode = "auto") -> AsyncIterator[Client]:
    """A connected client: `auto` discovers the server first, as current clients do, and
    `legacy` opens with the initialize handshake, as clients written before 2026 do."""
    transport = httpx2.ASGITransport(app=app)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(transport=transport, base_url=BASE, headers=headers) as http:
        stream = streamable_http_client(f"{BASE}/mcp", http_client=http)
        # No cache, so that every listing in a test is asked of the hub.
        async with Client(stream, mode=mode, cache=None) as client:
            yield client
