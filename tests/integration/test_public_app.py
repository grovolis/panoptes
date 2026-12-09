"""The public listener: an app over the hub's state that serves only what a connector needs.

Each crossing of a credential between the listeners that exists so far is tried here: a token
made for the hub's port on the public one and the reverse, a public `Host` sent straight to the
hub's port, a proxy's word on the public listener, and every page of the web app beyond sign-in
and consent.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.api.app import create_app
from panoptes.api.guard import LISTENER_KEY, route_for
from panoptes.api.public_app import create_public_app
from panoptes.auth.grants import Audience
from panoptes.auth.grants import Scope as GrantScope
from panoptes.auth.sessions import SESSION_COOKIE, new_token, token_hash
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import sessions
from panoptes.store.auth import VIA_PROXY, create_session
from panoptes.store.grants import Grant, create_token_grant
from raw_asgi import raw_get

DAY = 86_400_000
LAN = "https://hub.example.test"
PUBLIC = "https://panoptes.example.test"
PUBLIC_HOST = "panoptes.example.test"
HEADER = "Remote-User"
SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"

# Every page of the web app and its interface that the public listener must not serve.
NOT_SERVED = (
    "/",
    "/index.html",
    "/settings",
    "/settings/access",
    "/settings/account",
    "/issues",
    "/issues/42",
    "/hosts",
    "/logs",
    "/digests",
    "/rules",
    "/learning",
    "/setup",
    "/connect/",
    "/connectx",
    "/assets",
    "/api",
    "/api/health",
    "/api/dashboard",
    "/api/access",
    "/api/settings/pipeline",
    "/api/account/password",
    "/api/account/passkeys",
    "/api/auth/sign-out-everywhere",
    "/api/setup/account",
    "/api/setup/restore",
    "/api/nope",
    "/oauth/register/",
    "/oauth/authorize/",
    "/.well-known/openid-configuration",
    "/mcpx",
)


@dataclass
class Program:
    """Stands in for the MCP server, recording which grant on which listener reached it."""

    seen: list[tuple[int, Audience]]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive()).get("more_body", False):
            pass
        self.seen.append((scope["state"]["grant"].id, scope[LISTENER_KEY]))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


def with_program(app: FastAPI) -> Program:
    program = Program([])
    app.router.routes.insert(0, Route("/mcp", program, methods=["POST"]))
    return program


async def make_grant(engine: AsyncEngine, clock: Clock, audience: Audience) -> tuple[Grant, str]:
    async with engine.begin() as conn:
        return await create_token_grant(
            conn,
            name="Connector" if audience == "public" else "Laptop agent",
            scopes=frozenset({GrantScope.READ}),
            privacy="standard",
            audience=audience,
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def configured(settings: Settings, web_dir: Path) -> Settings:
    (web_dir / "favicon.svg").write_text("<svg/>")
    (web_dir / "secret.txt").write_text("not for the public listener")
    (web_dir / "sw.js").write_text("self.addEventListener('fetch', () => {});")
    return settings.model_copy(
        update={"web_dir": web_dir, "public_url": PUBLIC, "lan_url": LAN, "public_port": 7268}
    )


@pytest.fixture
def hub(configured: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    return create_app(configured, engine, box=box, clock=clock)


@pytest.fixture
def public(hub: FastAPI, configured: Settings) -> FastAPI:
    return create_public_app(hub.state, configured)


@pytest.fixture
async def lan(hub: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=hub), base_url="http://test") as client:
        yield client


@pytest.fixture
async def outside(public: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=public)
    async with AsyncClient(transport=transport, base_url=PUBLIC) as client:
        yield client


def proxied(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> tuple[FastAPI, FastAPI, Settings]:
    with_proxy = settings.model_copy(
        update={
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(SECRET),
            "trusted_proxies": PROXY,
        }
    )
    app = create_app(with_proxy, engine, box=box, clock=clock)
    return app, create_public_app(app.state, with_proxy), with_proxy


async def test_every_page_but_sign_in_and_consent_is_not_found_there(
    outside: AsyncClient,
) -> None:
    for path in NOT_SERVED:
        for method in ("GET", "POST"):
            r = await outside.request(method, path)
            assert r.status_code == 404, (method, path)
            assert "<title>Panoptes</title>" not in r.text, path
            assert r.headers["cache-control"] == "no-store", path
    assert (await outside.get("/secret.txt")).status_code == 404


async def test_the_service_worker_is_served_on_the_hubs_port_alone(
    outside: AsyncClient, lan: AsyncClient
) -> None:
    # The consent page registers none; a worker there would answer for paths the listener
    # does not serve.
    assert (await outside.get("/sw.js")).status_code == 404
    served = await lan.get("/sw.js")
    assert served.status_code == 200 and "addEventListener" in served.text


async def test_the_sign_in_and_consent_pages_and_their_files_are_served(
    outside: AsyncClient,
) -> None:
    page = await outside.get("/connect")
    assert page.status_code == 200 and "<title>Panoptes</title>" in page.text
    assert (await outside.get("/assets/app.js")).text == "console.log('panoptes');"
    assert (await outside.get("/favicon.svg")).text == "<svg/>"
    state = await outside.get("/api/auth/state")
    assert state.status_code == 200


async def test_the_owner_can_sign_in_there_and_reach_nothing_else(
    outside: AsyncClient, lan: AsyncClient, account: Owner
) -> None:
    r = await sign_in(outside, account)
    assert r.status_code == 200, r.text
    assert (await outside.get("/api/auth/state")).json()["signed_in"] is True
    for path in ("/api/dashboard", "/api/access", "/api/account/passkeys"):
        assert (await outside.get(path)).status_code == 404, path
    signed_out = await outside.post("/api/auth/sign-out", headers=await csrf_headers(outside))
    assert signed_out.status_code == 204


# Paths that step out of a listed directory once decoded, or spell a slash another way; the
# public listener refuses them before routing, whatever they would resolve to.
STEPPING_OUT = (
    "/assets/%2e%2e/secret.txt",
    "/assets/%2E%2E/secret.txt",
    "/assets/..%2fsecret.txt",
    "/assets/.%2e/secret.txt",
    "/assets/%2e/app.js",
    "/assets/./app.js",
    "/assets/../favicon.svg",
    "/fonts/%2e%2e/index.html",
    "/assets%2fapp.js",
    "/assets%2Fapp.js",
    "/assets%5capp.js",
    "/assets\\app.js",
    "/connect/..",
    "/.well-known/oauth-protected-resource/%2e%2e/mcp",
    "/api/auth/%2e%2e/dashboard",
)


async def test_a_path_stepping_out_of_a_listed_one_is_not_found_there(public: FastAPI) -> None:
    for raw in STEPPING_OUT:
        status, body = await raw_get(public, raw, host=PUBLIC_HOST)
        assert status == 404, raw
        assert b"not for the public listener" not in body and b"<title>" not in body, raw
    assert await raw_get(public, "/assets/app.js", host=PUBLIC_HOST) == (
        200,
        b"console.log('panoptes');",
    )


async def test_a_path_holding_a_control_character_is_not_found_on_either_port(
    lan: AsyncClient, outside: AsyncClient
) -> None:
    for client in (lan, outside):
        for path in (
            "/mcp%0A",
            "/mcp%00",
            "/mcp%09",
            "/mcp%7F",
            "/connect%0A",
            "/api/auth/state%0A",
        ):
            for method in ("GET", "POST"):
                r = await client.request(method, path, json={})
                assert r.status_code == 404, (method, path)


async def test_cookies_there_are_secure_without_a_trusted_proxy(
    public: FastAPI, account: Owner
) -> None:
    # Published by a proxy that serves HTTPS, which the hub was not told of: the browser is on
    # https all the same, and a cookie without Secure would also go over plain HTTP.
    transport = ASGITransport(app=public)
    async with AsyncClient(transport=transport, base_url=f"http://{PUBLIC_HOST}") as plain:
        state = await plain.get("/api/auth/state")
        assert "secure" in state.headers["set-cookie"].lower()
        # A client on plain HTTP keeps a Secure cookie back, as a browser would; sent by hand.
        given = {
            "X-CSRF-Token": state.json()["csrf"],
            "Cookie": "; ".join(f"{name}={value}" for name, value in state.cookies.items()),
            "Origin": PUBLIC,
        }
        body = {"username": account.username, "password": account.password, "code": account.code()}
        r = await plain.post("/api/auth/sign-in", json=body, headers=given)
        assert r.status_code == 200, r.text
        cookies = r.headers.get_list("set-cookie")
        assert cookies and all("secure" in cookie.lower() for cookie in cookies)


async def test_its_routes_are_only_the_public_matrix(public: FastAPI) -> None:
    paths = [route.path for route in public.routes if isinstance(route, APIRoute | Route)]
    assert "/mcp" in paths and "/api/auth/sign-in" in paths
    for path in paths:
        if "{" in path:
            continue
        row = route_for(path)
        assert row is not None and "public" in row.listeners, path
    assert not any(path.startswith(("/api/setup", "/api/account", "/api/access")) for path in paths)


async def test_it_shares_the_hubs_state_and_runs_no_lifespan_of_its_own(
    hub: FastAPI, public: FastAPI
) -> None:
    assert public.state is hub.state
    async with public.router.lifespan_context(public):
        assert not hasattr(hub.state, "scheduler")
        assert not hasattr(hub.state, "notifier")


async def test_a_grant_works_only_on_the_listener_it_was_made_for(
    hub: FastAPI,
    public: FastAPI,
    lan: AsyncClient,
    outside: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    on_hub, on_public = with_program(hub), with_program(public)
    lan_grant, lan_token = await make_grant(engine, clock, "lan")
    public_grant, public_token = await make_grant(engine, clock, "public")
    refused = await outside.post("/mcp", headers=bearer(lan_token), json={})
    assert refused.status_code == 401
    assert "invalid_token" in refused.headers["www-authenticate"]
    assert (await outside.post("/mcp", headers=bearer(public_token), json={})).status_code == 200
    assert (await lan.post("/mcp", headers=bearer(public_token), json={})).status_code == 401
    assert (await lan.post("/mcp", headers=bearer(lan_token), json={})).status_code == 200
    assert on_public.seen == [(public_grant.id, "public")]
    assert on_hub.seen == [(lan_grant.id, "lan")]
    # The same for a program ending its own grant.
    assert (await outside.post("/mcp/revoke", headers=bearer(lan_token))).status_code == 401
    assert (await lan.post("/mcp/revoke", headers=bearer(public_token))).status_code == 401


async def test_a_public_host_sent_straight_to_the_hubs_port_grants_nothing_public(
    configured: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    # Even with the public name among the hub's own, the listener decides, never the Host.
    named = configured.model_copy(update={"allowed_hosts": f"hub.example.test,{PUBLIC_HOST}"})
    app = create_app(named, engine, box=box, clock=clock)
    program = with_program(app)
    _, token = await make_grant(engine, clock, "public")
    async with AsyncClient(transport=ASGITransport(app=app), base_url=PUBLIC) as direct:
        for headers in (
            {"Host": PUBLIC_HOST},
            {"Host": PUBLIC_HOST, "X-Forwarded-Host": PUBLIC_HOST, "Forwarded": "host=x"},
        ):
            r = await direct.post("/mcp", headers={**bearer(token), **headers}, json={})
            assert r.status_code == 401, headers
    assert program.seen == []


async def test_a_proxys_identity_header_is_refused_everywhere_there(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    web_dir: Path,
    account: Owner,
) -> None:
    configured = settings.model_copy(update={"web_dir": web_dir, "public_url": PUBLIC})
    _, public, _ = proxied(configured, engine, box, clock)
    with_program(public)
    _, token = await make_grant(engine, clock, "public")
    vouched = {HEADER: account.username, "X-Panoptes-Proxy-Secret": SECRET}
    transport = ASGITransport(app=public, client=(PROXY, 4000))
    async with AsyncClient(transport=transport, base_url=f"http://{PUBLIC_HOST}") as through:
        for method, path in (
            ("GET", "/api/auth/state"),
            ("POST", "/api/auth/sign-in"),
            ("GET", "/connect"),
            ("GET", "/assets/app.js"),
            ("GET", "/.well-known/oauth-protected-resource/mcp"),
            ("POST", "/mcp"),
            ("GET", "/"),
        ):
            for headers in (vouched, {HEADER: account.username}):
                r = await through.request(method, path, headers={**bearer(token), **headers})
                assert r.status_code == 400, (method, path, headers)
                assert r.json()["code"] == "proxy_identity"
        # Without it, the same requests are answered as any other.
        assert (await through.get("/api/auth/state")).json()["signed_in"] is False
        assert (await through.post("/mcp", headers=bearer(token), json={})).status_code == 200
    async with engine.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(sessions)) == 0


async def test_a_session_the_proxy_opened_counts_for_nothing_there_and_is_left_alone(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock, account: Owner
) -> None:
    _, public, _ = proxied(settings, engine, box, clock)
    token = new_token()
    async with engine.begin() as conn:
        await create_session(conn, token_hash(token), new_token(), clock.now_ms, via=VIA_PROXY)
    transport = ASGITransport(app=public)
    async with AsyncClient(transport=transport, base_url=f"http://{PUBLIC_HOST}") as outside:
        outside.cookies.set(SESSION_COOKIE, token)
        state = await outside.get("/api/auth/state")
        assert state.json()["signed_in"] is False
        assert SESSION_COOKIE not in state.headers.get("set-cookie", "")
    async with engine.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(sessions)) == 1


async def test_origin_is_compared_with_the_listeners_configured_address(
    lan: AsyncClient, outside: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    _, token = await make_grant(engine, clock, "public")
    _, lan_token = await make_grant(engine, clock, "lan")
    for client, own, other, request_own, held in (
        (outside, PUBLIC, LAN, f"http://{PUBLIC_HOST}", token),
        (lan, LAN, PUBLIC, "http://test", lan_token),
    ):
        # The request's own scheme and Host would say http://...; the configured address wins.
        assert (
            await client.post("/mcp", headers={"Origin": other, **bearer(held)})
        ).status_code == 403
        seen = await client.post("/mcp", headers={"Origin": request_own, **bearer(held)})
        assert seen.status_code == 403
        assert (await client.post("/mcp", headers={"Origin": own})).status_code == 401
    # The sign-in page on the public listener is held to its address too.
    refused = await outside.post("/api/auth/sign-in", headers={"Origin": f"http://{PUBLIC_HOST}"})
    assert refused.status_code == 403
    assert refused.json()["detail"] == "Cross-site request refused. The hub's log says why."
    allowed = await outside.post("/api/auth/sign-in", headers={"Origin": PUBLIC})
    assert allowed.status_code == 403
    assert allowed.json()["detail"] == "This page is out of date. Reload it and try again."


async def test_the_hubs_own_origin_still_counts_on_its_port_without_an_address(
    client: AsyncClient,
) -> None:
    r = await client.post("/mcp", headers={"Origin": "http://test"})
    assert r.status_code == 401


async def test_the_public_listener_answers_only_its_own_name(outside: AsyncClient) -> None:
    for host in ("hub.example.test", "elsewhere.example.test"):
        r = await outside.get("/api/auth/state", headers={"Host": host})
        assert r.status_code == 421, host
    for host in (PUBLIC_HOST, "127.0.0.1:7268", "localhost"):
        r = await outside.get("/api/auth/state", headers={"Host": host})
        assert r.status_code == 200, host
    framed = await outside.get("/connect")
    assert framed.headers["x-frame-options"] == "DENY"
