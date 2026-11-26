"""Header sign-in from the owner's side, through the HTTP app alone: a browser reached through an
authenticating proxy is signed in by its header, reads a page and changes a setting, is signed out
the moment the proxy stops vouching for it, and gets the normal sign-in when it reaches the hub
directly. Nothing that is not the proxy can sign in by a header, and the secret goes nowhere."""

import logging
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema

HEADER = "Remote-User"
SECRET = "synthetic-journey-secret-0123456789abcdef"  # noqa: S105  (made up for the test)
TRUSTED = "172.18.0.0/16"
PROXY, STRANGER, BROWSER = "172.18.0.2", "198.51.100.7", "192.0.2.77"
ORIGIN = "https://hub.example.test"
PIPELINE = "/api/settings/pipeline"
SIGN_IN_FIRST = {"detail": "Sign in first."}
IGNORED = (
    "A request carried Remote-User without the proxy's secret, or from an address that is not "
    "a trusted proxy, so it was treated as any other."
)

Headers = list[tuple[str, str]]


def vouched(user: str | None = "owner", *, secret: str | None = SECRET) -> Headers:
    """What the proxy adds to a request it has authenticated."""
    headers = [("X-Forwarded-For", BROWSER), ("X-Forwarded-Proto", "https")]
    if secret is not None:
        headers.append(("X-Panoptes-Proxy-Secret", secret))
    if user is not None:
        headers.append((HEADER, user))
    return headers


@pytest.fixture
def proxy_app(settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    proxying = settings.model_copy(
        update={
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(SECRET),
            "trusted_proxies": TRUSTED,
        }
    )
    return create_app(proxying, engine, box=box, clock=clock)


class Seen:
    """Everything the hub answered, bodies and headers, to look for the secret in."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def record(self, response: Response) -> None:
        await response.aread()
        self.texts.append(response.text)
        self.texts.append(repr(list(response.headers.items())))


@pytest.fixture
def seen() -> Seen:
    return Seen()


async def state(client: AsyncClient, headers: Headers) -> dict[str, Any]:
    r = await client.get("/api/auth/state", headers=headers)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def change(client: AsyncClient, body: object, headers: Headers) -> Response:
    token = (await state(client, headers))["csrf"]
    return await client.patch(PIPELINE, json=body, headers=[*headers, ("X-CSRF-Token", token)])


async def sessions(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.select(schema.sessions.c.via))).scalars())


async def failures(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        count = sa.select(sa.func.count()).select_from(schema.sign_in_failures)
        return (await conn.execute(count)).scalar_one()


async def test_header_sign_in_from_first_request_to_a_direct_password_sign_in(
    proxy_app: FastAPI,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
    seen: Seen,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    def reach(peer: str) -> AsyncClient:
        return AsyncClient(
            transport=ASGITransport(app=proxy_app, client=(peer, 50000)),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
            event_hooks={"response": [seen.record]},
        )

    async with (
        reach(PROXY) as through_proxy,
        reach(STRANGER) as direct,
        reach(STRANGER) as forger,
        reach(PROXY) as no_secret,
    ):
        # 1. Through the proxy, the header is the sign-in: no page, no password, no code. A page
        # read before the state is refused and opens nothing; the web app then reads the state,
        # which opens the session and hands over its token.
        r = await through_proxy.get(PIPELINE, headers=vouched())
        assert (r.status_code, r.json()) == (401, SIGN_IN_FIRST)
        assert "panoptes_session" not in r.headers.get("set-cookie", "")
        assert await sessions(engine) == []
        r = await through_proxy.get("/api/auth/state", headers=vouched())
        assert r.json()["signed_in"] is True and r.json()["via"] == "proxy"
        assert r.json()["proxy_mismatch"] is None
        assert await sessions(engine) == ["proxy"]

        # 2. A page read passes the guard on that session, and opens no other.
        r = await through_proxy.get(PIPELINE, headers=vouched())
        assert r.status_code == 200
        assert r.json()["values"]["interval_seconds"] == 300
        assert await sessions(engine) == ["proxy"]

        # 3. A change needs the token, and the session gives it as any other does.
        r = await through_proxy.patch(PIPELINE, json={"interval_seconds": 600}, headers=vouched())
        assert r.status_code == 403
        r = await change(through_proxy, {"interval_seconds": 600}, vouched())
        assert r.status_code == 200 and r.json()["values"]["interval_seconds"] == 600

        # 4. The proxy stops vouching, as when the owner signs out there: the session ends on
        # that request, and the next one with the header back is a new one.
        r = await through_proxy.get("/api/auth/state", headers=vouched(None))
        assert r.json()["signed_in"] is False and r.json()["proxy_mismatch"] is None
        assert await sessions(engine) == []
        r = await through_proxy.get(PIPELINE, headers=vouched(None))
        assert (r.status_code, r.json()) == (401, SIGN_IN_FIRST)

        # 5. A request straight to the hub, which no proxy touched, signs in as it always did.
        assert (await state(direct, []))["signed_in"] is False
        assert (await sign_in(direct, account)).status_code == 200
        assert (await state(direct, []))["via"] == "password"
        assert (await direct.get(PIPELINE)).status_code == 200
        assert await sessions(engine) == ["password"]

        # 6. A forged header signs nobody in: not from an address that is no proxy, though it
        # carries the right secret, and not from the proxy's own address without it.
        forgeries = [
            (forger, vouched()),
            (forger, vouched(secret=None)),
            (no_secret, vouched(secret=None)),
            (no_secret, vouched(secret="w" * 40)),
        ]
        for client, headers in forgeries:
            body = await state(client, headers)
            assert body["signed_in"] is False and body["proxy_mismatch"] is None
            r = await client.get(PIPELINE, headers=headers)
            assert (r.status_code, r.json()) == (401, SIGN_IN_FIRST)
        # The only session is still the password one, and nothing was counted against anyone.
        assert await sessions(engine) == ["password"]
        assert await failures(engine) == 0
        assert any(r.getMessage() == IGNORED for r in caplog.records)

    # 7. The secret is in no body or header the hub answered, no log record at DEBUG and no file
    # of the data directory, the database included.
    assert seen.texts
    assert all(SECRET not in text for text in seen.texts)
    assert SECRET not in caplog.text
    assert all(SECRET not in r.getMessage() for r in caplog.records)
    files = [p for p in settings.data_dir.rglob("*") if p.is_file()]
    assert any(p.name == "panoptes.db" for p in files)
    assert [p for p in files if SECRET.encode() in p.read_bytes()] == []
