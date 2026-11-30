"""The headers every answer carries, and the host names a hub can be told to answer to alone."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.api.app import create_app
from panoptes.api.headers import allowed_hosts, host_name
from panoptes.config import Settings
from panoptes.crypto import SecretBox

FRAMING = {
    "content-security-policy": "frame-ancestors 'none'",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


def client_for(app: FastAPI, base_url: str = "http://test") -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url=base_url)


@pytest.mark.parametrize("path", ["/api/health", "/api/auth/state", "/api/issues", "/nowhere"])
async def test_every_answer_carries_the_framing_headers(client: AsyncClient, path: str) -> None:
    r = await client.get(path)
    for name, value in FRAMING.items():
        assert r.headers.get(name) == value, (path, name)


def limited(settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    chosen = settings.model_copy(update={"allowed_hosts": "panoptes.example.test, 192.0.2.5"})
    return create_app(chosen, engine, box=box, clock=clock)


async def test_a_host_name_not_listed_is_refused_before_anything_else(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    app = limited(settings, engine, box, clock)
    # A page whose own name resolves to the hub sends that name as Host and as Origin.
    async with client_for(app, "http://rebound.example.test") as rebound:
        r = await rebound.get("/api/auth/state")
        assert r.status_code == 421
        assert r.text == "This hub does not answer to that host name."
        assert r.headers["x-frame-options"] == "DENY"
    for base in (
        "http://panoptes.example.test",
        "https://PANOPTES.example.test:8443",
        "http://192.0.2.5:7266",
        # The container's own health check.
        "http://127.0.0.1:7266",
        "http://localhost",
    ):
        async with client_for(app, base) as allowed:
            assert (await allowed.get("/api/health")).status_code == 200, base


async def test_any_host_name_is_answered_by_default(client: AsyncClient) -> None:
    r = await client.get("/api/health", headers={"Host": "anything.example.test"})
    assert r.status_code == 200


def test_host_names_are_read_without_port_or_case() -> None:
    assert host_name("Hub.Example.Test:443") == "hub.example.test"
    assert host_name("[::1]:7266") == "::1"
    assert host_name("192.0.2.5") == "192.0.2.5"
    assert allowed_hosts(" a.example.test ,, B.example.test:80") == {
        "a.example.test",
        "b.example.test",
    }
