from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, sign_in
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.store.auth import get_failures

PROXY, BROWSER = "172.18.0.2", "192.0.2.77"
WRONG = "not-the-password-1234"


def _served(settings: Settings, engine: AsyncEngine, clock: Clock, trusted: str) -> FastAPI:
    trusting = settings.model_copy(update={"trusted_proxies": trusted})
    return create_app(trusting, engine, box=BOX, clock=clock)


async def test_the_lockout_follows_the_forwarded_client_of_a_trusted_proxy(
    account: Owner, settings: Settings, engine: AsyncEngine, clock: Clock
) -> None:
    app = _served(settings, engine, clock, "172.18.0.0/16")
    transport = ASGITransport(app=app, client=(PROXY, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.headers["X-Forwarded-For"] = BROWSER
        assert (await sign_in(client, account, password=WRONG)).status_code == 401
    async with engine.connect() as conn:
        assert await get_failures(conn, BROWSER) is not None
        assert await get_failures(conn, PROXY) is None


async def test_the_lockout_ignores_forwarded_headers_from_anyone_else(
    account: Owner, settings: Settings, engine: AsyncEngine, clock: Clock
) -> None:
    app = _served(settings, engine, clock, "172.18.0.0/16")
    transport = ASGITransport(app=app, client=("198.51.100.7", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.headers["X-Forwarded-For"] = BROWSER
        assert (await sign_in(client, account, password=WRONG)).status_code == 401
    async with engine.connect() as conn:
        assert await get_failures(conn, BROWSER) is None
        assert await get_failures(conn, "198.51.100.7") is not None


async def test_a_secret_alone_keeps_forwarded_headers_to_the_proxy_that_sends_it(
    account: Owner, settings: Settings, engine: AsyncEngine, clock: Clock
) -> None:
    # Header sign-in is off, with no user header, but the secret is set and valid.
    secret = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the test)
    sealed = settings.model_copy(
        update={"trusted_proxies": "172.18.0.0/16", "proxy_secret": SecretStr(secret)}
    )
    app = create_app(sealed, engine, box=BOX, clock=clock)
    assert app.state.proxy is None
    transport = ASGITransport(app=app, client=(PROXY, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.headers["X-Forwarded-For"] = BROWSER
        assert (await sign_in(client, account, password=WRONG)).status_code == 401
        async with engine.connect() as conn:
            assert await get_failures(conn, BROWSER) is None
            assert await get_failures(conn, PROXY) is not None
        client.headers["X-Panoptes-Proxy-Secret"] = secret
        assert (await sign_in(client, account, password=WRONG)).status_code == 401
    async with engine.connect() as conn:
        assert await get_failures(conn, BROWSER) is not None
