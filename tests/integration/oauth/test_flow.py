"""Authorisation with the owner's consent: the code flow with PKCE over the public listener, every
binding a code carries, replay, the consent transaction and its cookie, and what a grant made this
way may do at `/mcp`."""

import asyncio
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from accounts import Clock, Owner, csrf_headers, sign_in
from oauth_flow import (
    CALLBACK,
    CLAUDE_CODE,
    CONSENT_COOKIE,
    LAN,
    PUBLIC,
    RESOURCE,
    Asking,
    authorize,
    code_for,
    consent,
    exchange,
    refresh,
    returned,
    single,
    tokens_for,
)
from panoptes.api.app import create_app
from panoptes.api.guard import LISTENER_KEY
from panoptes.api.public_app import create_public_app
from panoptes.auth.sessions import SESSION_COOKIE, new_token, token_hash
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import grant_tokens, grants, oauth_clients, oauth_codes
from panoptes.oauth.clients import CLAUDE_CALLBACKS
from panoptes.store.auth import VIA_PROXY, create_session
from panoptes.store.grants import read_epoch
from panoptes.store.oauth_clients import create_connector
from panoptes.store.passkeys import add_passkey

DAY = 86_400_000
CODEX = "https://chatgpt.com/oauth/codex/client.json"
HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


class Program:
    """Stands in for the MCP server, recording which grant on which listener reached it."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, str, frozenset[str]]] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive()).get("more_body", False):
            pass
        grant = scope["state"]["grant"]
        self.seen.append((grant.id, scope[LISTENER_KEY], frozenset(grant.scopes)))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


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


def client_of(app: FastAPI, base: str, peer: str = "198.51.100.7") -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(peer, 50000)), base_url=base)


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


def bearer(token: object) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def count(engine: AsyncEngine, table: Any) -> int:
    async with engine.connect() as conn:
        return int((await conn.execute(select(func.count()).select_from(table))).scalar_one())


async def grant_rows(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(select(grants).order_by(grants.c.id)))


def error_of(response: Response) -> dict[str, str]:
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(f"{CALLBACK}?")
    return returned(response)


# The whole flow


async def test_the_code_flow_with_pkce_grants_what_the_owner_allowed(
    owner: AsyncClient,
    program_client: AsyncClient,
    lan: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    program: Program,
) -> None:
    asking = Asking()
    opened = await authorize(owner, asking)
    assert opened.status_code == 302
    # The browser goes to the consent page with nothing in its address; the handle is in the
    # cookie alone.
    assert opened.headers["location"] == "/connect"
    cookie = opened.headers["set-cookie"]
    assert cookie.startswith(f"{CONSENT_COOKIE}=")
    flags = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "secure", "path=/", "samesite=strict", "max-age=600"} <= flags
    assert not any(flag.startswith("domain") for flag in flags)
    handle = cookie.split(";")[0].split("=", 1)[1]
    assert handle not in opened.text
    assert opened.headers["cache-control"] == "no-store"

    shown = await owner.get("/api/oauth/consent")
    assert shown.status_code == 200, shown.text
    assert shown.json() == {
        "client": {"name": "Claude Code", "client_id": CLAUDE_CODE, "kind": "document"},
        "redirect_uri": CALLBACK,
        "resource": RESOURCE,
        "scopes": ["act", "logs", "read"],
        "privacy": "standard",
        "expires_ms": clock.now_ms + 600_000,
    }
    assert handle not in shown.text

    decided = await consent(owner, account, scopes=["logs"], privacy="strict")
    assert decided.status_code == 200, decided.text
    redirect = decided.json()["redirect"]
    assert redirect.startswith(f"{CALLBACK}?")
    back = single(urlsplit(redirect).query)
    assert set(back) == {"code", "state", "iss"}
    assert back["state"] == asking.state and back["iss"] == PUBLIC
    assert back["code"].startswith("pnc_")
    assert decided.headers["cache-control"] == "no-store"
    # Used once: the transaction and its cookie are gone.
    assert f"{CONSENT_COOKIE}=" in decided.headers["set-cookie"]
    assert "max-age=0" in decided.headers["set-cookie"].lower()
    assert (await owner.get("/api/oauth/consent")).status_code == 404

    answered = await exchange(program_client, asking, back["code"])
    assert answered.status_code == 200, answered.text
    assert answered.headers["cache-control"] == "no-store"
    assert answered.headers["pragma"] == "no-cache"
    body = answered.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "refresh_token", "scope"}
    assert body["token_type"] == "Bearer"  # noqa: S105  (the scheme's name)
    assert body["expires_in"] == 3600
    assert body["scope"] == "logs read"
    assert body["access_token"].startswith("pna_") and body["refresh_token"].startswith("pnr_")

    (grant,) = await grant_rows(engine)
    assert grant.kind == "oauth" and grant.client_id == CLAUDE_CODE
    assert grant.name == "Claude Code" and grant.audience == "public"
    assert sorted(grant.scopes) == ["logs", "read"] and grant.privacy == "strict"
    assert grant.expires_ms == clock.now_ms + 365 * DAY
    assert grant.idle_expires_ms == clock.now_ms + 90 * DAY

    # Only on the listener its resource names, as an owner's token is checked.
    r = await program_client.post("/mcp", json={}, headers=bearer(body["access_token"]))
    assert r.status_code == 200, r.text
    assert program.seen == [(grant.id, "public", frozenset({"read", "logs"}))]
    assert (
        await lan.post("/mcp", json={}, headers=bearer(body["access_token"]))
    ).status_code == 401
    # A refresh token is never a bearer.
    r = await program_client.post("/mcp", json={}, headers=bearer(body["refresh_token"]))
    assert r.status_code == 401


async def test_the_documents_say_iss_is_sent(program_client: AsyncClient) -> None:
    document = (await program_client.get("/.well-known/oauth-authorization-server")).json()
    assert document["authorization_response_iss_parameter_supported"] is True


async def test_every_authorisation_response_carries_iss(
    owner: AsyncClient, account: Owner, clock: Clock
) -> None:
    # Errors sent back to the client, each with the state it gave and the issuer.
    cases: list[tuple[Asking, dict[str, str], str]] = [
        (Asking(scope="read everything"), {}, "invalid_scope"),
        (Asking(resource=f"{LAN}/mcp"), {}, "invalid_target"),
        (Asking(resource=f"{PUBLIC}/other"), {}, "invalid_target"),
        (Asking(response_type="token"), {}, "unsupported_response_type"),
        (Asking(method="plain"), {}, "invalid_request"),
        (Asking(method=None), {}, "invalid_request"),
        (Asking(), {"code_challenge": "short"}, "invalid_request"),
        (Asking(state="x" * 2000), {}, "invalid_request"),
    ]
    for asking, extra, error in cases:
        # Spaced out, so that the endpoint's limit per address is not what answers.
        clock.advance(7_000)
        r = await authorize(owner, asking, **extra)
        back = error_of(r)
        assert back["error"] == error, (asking, back)
        assert back["iss"] == PUBLIC
        assert back.get("state") == (asking.state if len(asking.state or "") < 2000 else None)
        assert "set-cookie" not in r.headers
        assert r.headers["cache-control"] == "no-store"
    # A parameter given twice is refused, as RFC 6749 says.
    asking = Asking()
    r = await owner.get(f"/oauth/authorize?{asking.query()}&scope=read")
    assert error_of(r)["error"] == "invalid_request"
    # Deny, and Allow, likewise.
    clock.advance(60_000)
    asking = Asking()
    await authorize(owner, asking)
    denied = await consent(owner, account, allow=False)
    back = single(urlsplit(denied.json()["redirect"]).query)
    assert back == {"error": "access_denied", "state": asking.state, "iss": PUBLIC}
    asking = Asking(state=None)
    await authorize(owner, asking)
    allowed = await consent(owner, account)
    back = single(urlsplit(allowed.json()["redirect"]).query)
    assert set(back) == {"code", "iss"} and back["iss"] == PUBLIC


async def test_an_unknown_client_or_redirect_is_refused_before_anything_else(
    owner: AsyncClient, engine: AsyncEngine
) -> None:
    cases = [
        Asking(client_id="https://attacker.example.test/client.json"),
        Asking(client_id="https://attacker.example.test/client.json", scope="nonsense"),
        Asking(redirect_uri="https://attacker.example.test/callback"),
        Asking(redirect_uri="http://127.0.0.1:3118/callback?x=1"),
        Asking(client_id=CODEX, redirect_uri="http://127.0.0.1:3118/elsewhere"),
    ]
    for asking in cases:
        r = await authorize(owner, asking)
        # Told to the owner, never sent to a redirect the hub cannot trust.
        assert r.status_code == 400, asking
        assert "location" not in r.headers and "set-cookie" not in r.headers
        assert r.json()["error"] == "invalid_request"
        assert "attacker" not in r.text
    for query in ("", "redirect_uri=x", f"client_id={CLAUDE_CODE}"):
        r = await owner.get(f"/oauth/authorize?{query}")
        assert r.status_code == 400 and "location" not in r.headers
    assert (await owner.get("/api/oauth/consent")).status_code == 404
    assert await count(engine, oauth_codes) == 0


# What a code is bound to


async def test_a_code_is_redeemed_only_with_every_binding(
    owner: AsyncClient,
    public: FastAPI,
    program_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    other = Asking()
    refusals: list[tuple[dict[str, str | None], str, int]] = [
        ({"code_verifier": other.verifier}, "invalid_grant", 400),
        ({"code_verifier": None}, "invalid_request", 400),
        ({"code_verifier": "short"}, "invalid_request", 400),
        ({"redirect_uri": "http://127.0.0.1:3119/callback"}, "invalid_grant", 400),
        ({"redirect_uri": "http://localhost:3118/callback"}, "invalid_grant", 400),
        ({"redirect_uri": None}, "invalid_request", 400),
        ({"client_id": CODEX, "redirect_uri": CALLBACK}, "invalid_grant", 400),
        ({"client_id": "https://attacker.example.test/c.json"}, "invalid_client", 401),
        ({"resource": f"{LAN}/mcp"}, "invalid_target", 400),
        ({"code": code + "x"}, "invalid_grant", 400),
        ({"grant_type": "password"}, "unsupported_grant_type", 400),
    ]
    for n, (changes, error, status) in enumerate(refusals):
        # From an address each, so that the endpoint's limit per address is not what answers.
        async with client_of(public, PUBLIC, f"198.51.100.{60 + n}") as client:
            r = await exchange(client, asking, code, **changes)
        assert r.status_code == status, (changes, r.text)
        assert r.json()["error"] == error, changes
        assert r.headers["cache-control"] == "no-store"
        assert code not in r.text and asking.verifier not in r.text
    assert await count(engine, grants) == 0
    # None of those spent it: the client that holds the verifier still can.
    assert (await exchange(program_client, asking, code)).status_code == 200


async def test_a_code_lasts_a_minute(
    owner: AsyncClient, program_client: AsyncClient, account: Owner, clock: Clock
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    clock.advance(60_001)
    r = await exchange(program_client, asking, code)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


async def test_a_code_is_redeemed_only_on_the_listener_it_was_made_for(
    owner: AsyncClient, lan: AsyncClient, account: Owner
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    r = await exchange(lan, asking, code)
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    r = await exchange(lan, asking, code, resource=f"{LAN}/mcp")
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


async def test_a_replayed_code_is_refused_and_its_tokens_revoked(
    owner: AsyncClient,
    program_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    first = await exchange(program_client, asking, code)
    assert first.status_code == 200
    tokens = first.json()
    assert (
        await program_client.post("/mcp", json={}, headers=bearer(tokens["access_token"]))
    ).status_code == 200
    async with engine.connect() as conn:
        epoch = await read_epoch(conn)
    # A client that lost the first answer and asks again is replaying the code too.
    again = await exchange(program_client, asking, code)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    r = await program_client.post("/mcp", json={}, headers=bearer(tokens["access_token"]))
    assert r.status_code == 401
    assert (await refresh(program_client, str(tokens["refresh_token"]))).status_code == 400
    (grant,) = await grant_rows(engine)
    assert grant.revoked_ms is not None
    async with engine.connect() as conn:
        assert await read_epoch(conn) != epoch
    assert (settings.data_dir / "grants.epoch").read_text().strip() != epoch
    # The client signs in again from the start, and that works.
    await tokens_for(owner, program_client, account)


async def test_two_exchanges_at_once_make_one_grant(
    owner: AsyncClient, public: FastAPI, account: Owner, engine: AsyncEngine
) -> None:
    for _ in range(5):
        asking = Asking()
        code = await code_for(owner, account, asking)
        before = await count(engine, grants)
        clients = [client_of(public, PUBLIC, f"198.51.100.{n}") for n in (41, 42, 43)]
        try:
            answers = await asyncio.gather(*(exchange(c, asking, code) for c in clients))
        finally:
            for c in clients:
                await c.aclose()
        assert sorted(a.status_code for a in answers) == [200, 400, 400]
        assert await count(engine, grants) == before + 1
        # The others were replays, so the one grant made is ended with its tokens.
        (made,) = [a.json() for a in answers if a.status_code == 200]
        async with engine.connect() as conn:
            live = await conn.execute(
                select(func.count())
                .select_from(grant_tokens)
                .where(grant_tokens.c.hash == token_hash(made["access_token"]))
            )
            assert live.scalar_one() == 0


# Scopes, audience and Deny


async def test_requested_and_approved_scopes(
    owner: AsyncClient, program_client: AsyncClient, account: Owner
) -> None:
    # Approving less than was asked for.
    body = await tokens_for(owner, program_client, account, scopes=[])
    assert body["scope"] == "read"
    # Asking for nothing is asking for `read`, which every grant holds.
    asking = Asking(scope=None)
    await authorize(owner, asking)
    assert (await owner.get("/api/oauth/consent")).json()["scopes"] == ["read"]
    decided = await consent(owner, account, scopes=[])
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    answered = await exchange(program_client, asking, code)
    assert answered.json()["scope"] == "read"


async def test_scopes_are_never_widened(
    owner: AsyncClient, program_client: AsyncClient, account: Owner
) -> None:
    asking = Asking(scope="read logs")
    await authorize(owner, asking)
    r = await consent(owner, account, scopes=["logs", "act"])
    assert r.status_code == 422
    # Still open, for the owner to decide again.
    assert (await owner.get("/api/oauth/consent")).status_code == 200
    r = await consent(owner, account, scopes=["logs"])
    code = single(urlsplit(r.json()["redirect"]).query)["code"]
    tokens = (await exchange(program_client, asking, code)).json()
    r = await refresh(program_client, tokens["refresh_token"], scope="read logs act")
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"
    r = await refresh(program_client, tokens["refresh_token"], resource=f"{LAN}/mcp")
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    # Neither spent it.
    r = await refresh(program_client, tokens["refresh_token"], scope="read")
    assert r.status_code == 200 and r.json()["scope"] == "logs read"


async def test_deny_sends_access_denied_and_makes_nothing(
    owner: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    asking = Asking()
    await authorize(owner, asking)
    denied = await consent(owner, account, allow=False)
    assert denied.status_code == 200
    assert single(urlsplit(denied.json()["redirect"]).query)["error"] == "access_denied"
    assert "max-age=0" in denied.headers["set-cookie"].lower()
    assert await count(engine, oauth_codes) == 0
    assert (await owner.get("/api/oauth/consent")).status_code == 404


# The consent transaction


async def test_consent_needs_a_session_and_survives_signing_in(
    browser: AsyncClient, program_client: AsyncClient, account: Owner
) -> None:
    asking = Asking()
    assert (await authorize(browser, asking)).status_code == 302
    assert (await browser.get("/api/oauth/consent")).status_code == 401
    r = await browser.post(
        "/api/oauth/consent",
        json={"allow": True, "scopes": [], "privacy": "standard", "password": account.password},
        headers=await csrf_headers(browser),
    )
    assert r.status_code == 401
    assert (await sign_in(browser, account)).status_code == 200
    assert (await browser.get("/api/oauth/consent")).status_code == 200
    decided = await consent(browser, account)
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    assert (await exchange(program_client, asking, code)).status_code == 200


async def test_allowing_needs_the_owner_to_confirm(
    owner: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    await authorize(owner, Asking())
    body = {"allow": True, "scopes": ["logs"], "privacy": "standard"}
    r = await owner.post("/api/oauth/consent", json=body, headers=await csrf_headers(owner))
    assert r.status_code == 422
    r = await consent(owner, account, password="a wrong password, long enough")  # noqa: S106
    assert r.status_code == 403
    assert await count(engine, oauth_codes) == 0
    # Without the page's token, as from another site.
    r = await owner.post("/api/oauth/consent", json=body | {"password": account.password})
    assert r.status_code == 403
    assert (await consent(owner, account)).status_code == 200


async def test_a_proxy_session_is_signed_out_on_the_public_listener(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    web_dir: Path,
    account: Owner,
) -> None:
    with_proxy = settings.model_copy(
        update={
            "web_dir": web_dir,
            "public_url": PUBLIC,
            "public_port": 7268,
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(PROXY_SECRET),
            "trusted_proxies": PROXY,
        }
    )
    hub = create_app(with_proxy, engine, box=box, clock=clock)
    public = create_public_app(hub.state, with_proxy)
    token = new_token()
    async with engine.begin() as conn:
        await create_session(conn, token_hash(token), new_token(), clock.now_ms, via=VIA_PROXY)
    async with client_of(public, PUBLIC) as browser:
        await authorize(browser, Asking())
        browser.cookies.set(SESSION_COOKIE, token, domain="panoptes.example.test")
        assert (await browser.get("/api/oauth/consent")).status_code == 401


async def test_a_proxy_session_on_the_hubs_port_confirms_with_a_code(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    account: Owner,
) -> None:
    with_proxy = settings.model_copy(
        update={
            "lan_url": LAN,
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(PROXY_SECRET),
            "trusted_proxies": PROXY,
        }
    )
    hub = create_app(with_proxy, engine, box=box, clock=clock)
    vouched = {
        "X-Forwarded-For": "192.0.2.50",
        "X-Forwarded-Proto": "https",
        "X-Panoptes-Proxy-Secret": PROXY_SECRET,
        HEADER: "owner",
        "Origin": LAN,
    }
    asking = Asking(resource=f"{LAN}/mcp")
    async with AsyncClient(
        transport=ASGITransport(app=hub, client=(PROXY, 50000)), base_url=LAN, headers=vouched
    ) as browser:
        state = (await browser.get("/api/auth/state")).json()
        assert state["via"] == "proxy"
        assert (await authorize(browser, asking)).status_code == 302
        assert (await browser.get("/api/oauth/consent")).json()["resource"] == f"{LAN}/mcp"
        given = {"allow": True, "scopes": [], "privacy": "standard"}
        csrf = {"X-CSRF-Token": state["csrf"]}
        r = await browser.post(
            "/api/oauth/consent", json=given | {"password": account.password}, headers=csrf
        )
        assert r.status_code == 422
        r = await browser.post(
            "/api/oauth/consent", json=given | {"code": account.wrong_code()}, headers=csrf
        )
        assert r.status_code == 403
        r = await browser.post(
            "/api/oauth/consent", json=given | {"code": account.code()}, headers=csrf
        )
        assert r.status_code == 200, r.text
        code = single(urlsplit(r.json()["redirect"]).query)["code"]
    async with client_of(hub, LAN) as client:
        r = await exchange(client, asking, code, resource=f"{LAN}/mcp")
        assert r.status_code == 200, r.text
    (grant,) = await grant_rows(engine)
    assert grant.audience == "lan"


async def test_the_handle_is_only_in_its_cookie(
    owner: AsyncClient, public: FastAPI, account: Owner, clock: Clock
) -> None:
    opened = await authorize(owner, Asking())
    handle = opened.cookies[CONSENT_COOKIE]
    assert handle not in opened.headers["location"]
    # The authenticator's next code, since the owner's sign-in spent this one.
    clock.advance(30_000)
    # Signed in elsewhere, without the cookie, the owner has nothing to decide.
    async with client_of(public, PUBLIC) as other:
        assert (await sign_in(other, account)).status_code == 200
        assert (await other.get("/api/oauth/consent")).status_code == 404
        # The handle sent any other way is no handle.
        r = await other.get(f"/api/oauth/consent?handle={handle}")
        assert r.status_code == 404
        r = await consent(other, account)
        assert r.status_code == 404
    assert (await owner.get("/api/oauth/consent")).status_code == 200


async def test_a_transaction_lasts_ten_minutes_and_at_most_twenty_are_open(
    owner: AsyncClient, public: FastAPI, clock: Clock
) -> None:
    await authorize(owner, Asking())
    clock.advance(600_001)
    assert (await owner.get("/api/oauth/consent")).status_code == 404
    await authorize(owner, Asking())
    first = owner.cookies[CONSENT_COOKIE]
    for n in range(20):
        async with client_of(public, PUBLIC, f"198.51.100.{100 + n}") as other:
            assert (await authorize(other, Asking())).status_code == 302
    # The oldest gave way to the newest.
    assert owner.cookies[CONSENT_COOKIE] == first
    assert (await owner.get("/api/oauth/consent")).status_code == 404
    assert len(public.state.consents) == 20


async def test_a_connector_removed_mid_flow_cannot_finish(
    owner: AsyncClient,
    program_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    async with engine.begin() as conn:
        connector = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    callback = CLAUDE_CALLBACKS[0]

    # Removed while the owner reads the consent page.
    asking = Asking(client_id=connector.client_id, redirect_uri=callback)
    await authorize(owner, asking)
    assert (await owner.get("/api/oauth/consent")).status_code == 200
    async with engine.begin() as conn:
        await conn.execute(
            oauth_clients.delete().where(oauth_clients.c.client_id == connector.client_id)
        )
    r = await consent(owner, account)
    assert r.status_code == 404
    assert await count(engine, oauth_codes) == 0
    # And when the page is read again first.
    async with engine.begin() as conn:
        again = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    await authorize(owner, Asking(client_id=again.client_id, redirect_uri=callback))
    async with engine.begin() as conn:
        await conn.execute(
            oauth_clients.delete().where(oauth_clients.c.client_id == again.client_id)
        )
    assert (await owner.get("/api/oauth/consent")).status_code == 404
    assert (await consent(owner, account)).status_code == 404

    # Removed between the consent and the exchange.
    async with engine.begin() as conn:
        connector = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    asking = Asking(client_id=connector.client_id, redirect_uri=callback)
    code = await code_for(owner, account, asking)
    async with engine.begin() as conn:
        await conn.execute(
            oauth_clients.delete().where(oauth_clients.c.client_id == connector.client_id)
        )
    r = await exchange(program_client, asking, code)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"


async def test_a_connectors_use_is_recorded(
    owner: AsyncClient,
    program_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    async with engine.begin() as conn:
        connector = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    clock.advance(5_000)
    asking = Asking(client_id=connector.client_id, redirect_uri=CLAUDE_CALLBACKS[1])
    tokens = await tokens_for(owner, program_client, account, asking)
    async with engine.connect() as conn:
        used = await conn.execute(select(oauth_clients.c.last_used_ms))
        assert used.scalar_one() == clock.now_ms
    clock.advance(5_000)
    r = await refresh(program_client, str(tokens["refresh_token"]), client_id=connector.client_id)
    assert r.status_code == 200
    async with engine.connect() as conn:
        used = await conn.execute(select(oauth_clients.c.last_used_ms))
        assert used.scalar_one() == clock.now_ms
    (grant,) = await grant_rows(engine)
    assert grant.name == "Claude" and grant.client_id == connector.client_id


# The revocation endpoint


async def test_revoking_a_token_ends_its_grant(
    owner: AsyncClient,
    program_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    tokens = await tokens_for(owner, program_client, account)
    access, refreshing = str(tokens["access_token"]), str(tokens["refresh_token"])
    form = {"token": access, "client_id": CODEX}
    # Another client's token is not its to end, and says nothing either way.
    r = await program_client.post("/oauth/revoke", data=form)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert (await program_client.post("/mcp", json={}, headers=bearer(access))).status_code == 200
    r = await program_client.post(
        "/oauth/revoke", data={"token": access, "client_id": "https://nobody.example.test/c"}
    )
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    r = await program_client.post(
        "/oauth/revoke", data={"token": "pna_unknown"} | {"client_id": CLAUDE_CODE}
    )
    assert r.status_code == 200
    r = await program_client.post("/oauth/revoke", data={"client_id": CLAUDE_CODE})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = await program_client.post(
        "/oauth/revoke", data={"token": refreshing, "client_id": CLAUDE_CODE}
    )
    assert r.status_code == 200
    assert (await program_client.post("/mcp", json={}, headers=bearer(access))).status_code == 401
    (grant,) = await grant_rows(engine)
    assert grant.revoked_ms is not None


# What the gate holds the endpoints to


async def test_the_endpoints_are_throttled_per_address_and_for_the_hub(public: FastAPI) -> None:
    async with client_of(public, PUBLIC, "198.51.100.200") as one:
        for _ in range(10):
            r = await one.post("/oauth/token", data={"grant_type": "refresh_token"})
            assert r.status_code != 429
        r = await one.post("/oauth/token", data={"grant_type": "refresh_token"})
        assert r.status_code == 429 and "retry-after" in r.headers
        assert (await one.get(f"/oauth/authorize?{Asking().query()}")).status_code == 429
    # Fifty more from five other addresses fill the hub's minute.
    for n in range(5):
        async with client_of(public, PUBLIC, f"198.51.100.{210 + n}") as other:
            for _ in range(10):
                r = await other.post("/oauth/revoke", data={})
                assert r.status_code != 429
    async with client_of(public, PUBLIC, "198.51.100.220") as late:
        assert (await late.post("/oauth/revoke", data={})).status_code == 429


async def test_a_form_over_four_kib_or_not_a_form_is_refused(
    program_client: AsyncClient,
) -> None:
    r = await program_client.post("/oauth/token", data={"code": "x" * 5000})
    assert r.status_code == 413

    async def streamed() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"a" * 1000

    r = await program_client.post(
        "/oauth/token",
        content=streamed(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 413
    r = await program_client.post("/oauth/token", json={"grant_type": "refresh_token"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    r = await program_client.get(f"/oauth/authorize?state={'x' * 5000}")
    assert r.status_code == 414


async def test_the_endpoints_take_only_their_methods_and_need_the_listeners_address(
    program_client: AsyncClient, app: FastAPI
) -> None:
    assert (await program_client.get("/oauth/token")).status_code == 405
    assert (await program_client.post("/oauth/authorize")).status_code == 405
    assert (await program_client.get("/oauth/revoke")).status_code == 405
    assert (await program_client.post("/oauth/token/")).status_code == 404
    # The hub's port with no address set offers no OAuth at all.
    async with client_of(app, "http://test") as plain:
        assert (await plain.get(f"/oauth/authorize?{Asking().query()}")).status_code == 404
        assert (await plain.post("/oauth/token", data={})).status_code == 404
        assert (await plain.post("/oauth/revoke", data={})).status_code == 404


async def test_a_session_or_proxy_header_counts_for_nothing_at_the_token_endpoint(
    owner: AsyncClient, account: Owner
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    # The browser's cookies ride along, and the hub neither needs nor checks them; the code is
    # judged on its own, without the page's token.
    r = await exchange(owner, asking, code)
    assert r.status_code == 200


# Secrets


async def test_nothing_secret_reaches_the_log_or_the_data_directory(
    owner: AsyncClient,
    program_client: AsyncClient,
    account: Owner,
    settings: Settings,
    engine: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    asking = Asking()
    opened = await authorize(owner, asking)
    handle = opened.cookies[CONSENT_COOKIE]
    decided = await consent(owner, account)
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    first = (await exchange(program_client, asking, code)).json()
    second = (await refresh(program_client, first["refresh_token"])).json()
    # A replay and a reused refresh token, each refused and ending the grant, are logged
    # without the secret they carried.
    await exchange(program_client, asking, code)
    await refresh(program_client, first["refresh_token"])
    await program_client.post(
        "/oauth/revoke", data={"token": second["access_token"], "client_id": CLAUDE_CODE}
    )
    secrets = [
        handle,
        code,
        asking.verifier,
        first["access_token"],
        first["refresh_token"],
        second["access_token"],
        second["refresh_token"],
    ]
    logged = "\n".join(
        f"{record.getMessage()} {record.args!r} {record.exc_text or ''}"
        for record in caplog.records
    )
    async with engine.connect() as conn:
        tables = [
            row[0]
            for row in await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        ]
        dumped = ""
        for table in tables:
            rows = await conn.execute(text(f'SELECT * FROM "{table}"'))  # noqa: S608  (names from the schema)
            dumped += repr(list(rows))
    files = b"".join(path.read_bytes() for path in settings.data_dir.rglob("*") if path.is_file())
    for secret in secrets:
        assert secret not in logged
        assert secret not in dumped
        assert secret.encode() not in files


async def test_a_passkey_made_on_the_hubs_address_is_not_offered_on_the_public_one(
    browser: AsyncClient, lan: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    # A passkey belongs to the host name it was made at, so docs/mcp.md tells the owner to
    # consent there with the password and a code.
    async with engine.begin() as conn:
        await add_passkey(
            conn,
            name="Laptop",
            credential_id=b"synthetic-credential",
            public_key=b"synthetic-key",
            sign_count=0,
            transports=(),
            rp_id="hub.example.test",
            now_ms=clock.now_ms,
        )
    assert (await lan.get("/api/auth/state")).json()["passkey"] is True
    assert (await browser.get("/api/auth/state")).json()["passkey"] is False
