"""The fixtures the OAuth tests share, registered by `tests/conftest.py`: the hub and its public
listener, both with their addresses set and a stand-in for the MCP server, the owner's browser on
the public listener, and a client. A test module that defines one of these names keeps its own."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route

from accounts import Clock, Owner, sign_in
from oauth_flow import (
    LAN,
    PUBLIC,
    Program,
    client_of,
)
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox

DAY = 86_400_000
CODEX = "https://chatgpt.com/oauth/codex/client.json"
HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


@pytest.fixture
def configured(settings: Settings, web_dir: Path) -> Settings:
    return settings.model_copy(
        update={"web_dir": web_dir, "public_url": PUBLIC, "lan_url": LAN, "public_port": 7268}
    )


@pytest.fixture
def program() -> Program:
    return Program()


@pytest.fixture
def hub(
    configured: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock, program: Program
) -> FastAPI:
    app = create_app(configured, engine, box=box, clock=clock)
    app.router.routes.insert(0, Route("/mcp", program, methods=["POST"]))
    return app


@pytest.fixture
def public(hub: FastAPI, configured: Settings, program: Program) -> FastAPI:
    app = create_public_app(hub.state, configured)
    app.router.routes.insert(0, Route("/mcp", program, methods=["POST"]))
    return app


@pytest.fixture
async def browser(public: FastAPI) -> AsyncIterator[AsyncClient]:
    """The owner's browser on the public listener, which keeps cookies."""
    async with client_of(public, PUBLIC, "198.51.100.10") as client:
        yield client


@pytest.fixture
async def owner(browser: AsyncClient, account: Owner) -> AsyncClient:
    assert (await sign_in(browser, account)).status_code == 200
    return browser


@pytest.fixture
async def program_client(public: FastAPI) -> AsyncIterator[AsyncClient]:
    """The OAuth client itself: a program, with no cookies, from another address."""
    async with client_of(public, PUBLIC, "198.51.100.20") as client:
        yield client


@pytest.fixture
async def lan(hub: FastAPI) -> AsyncIterator[AsyncClient]:
    async with client_of(hub, LAN, "192.0.2.30") as client:
        yield client
