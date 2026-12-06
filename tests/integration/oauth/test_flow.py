"""Authorisation with the owner's consent: the code flow with PKCE over the public listener, every
binding a code carries, replay, scopes and Deny, and what a grant made this way may do at `/mcp`."""

import asyncio
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from oauth_flow import (
    CALLBACK,
    CLAUDE_CODE,
    CONSENT_COOKIE,
    LAN,
    PUBLIC,
    RESOURCE,
    Asking,
    Program,
    authorize,
    bearer,
    client_of,
    code_for,
    consent,
    count,
    error_of,
    exchange,
    grant_rows,
    refresh,
    single,
    tokens_for,
)
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.auth.sessions import token_hash
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import grant_tokens, grants, oauth_codes
from panoptes.store.grants import read_epoch

DAY = 86_400_000
CODEX = "https://chatgpt.com/oauth/codex/client.json"
HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


# The whole flow


async def test_the_code_flow_with_pkce_grants_what_the_owner_allowed(
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    oauth_lan: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    oauth_program: Program,
) -> None:
    asking = Asking()
    opened = await authorize(oauth_owner, asking)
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

    shown = await oauth_owner.get("/api/oauth/consent")
    assert shown.status_code == 200, shown.text
    request_id = shown.json()["id"]
    assert len(request_id) >= 16 and request_id not in handle
    assert shown.json() == {
        "id": request_id,
        "client": {"name": "Claude Code", "client_id": CLAUDE_CODE, "kind": "document"},
        "redirect_uri": CALLBACK,
        "resource": RESOURCE,
        "scopes": ["act", "logs", "read"],
        "privacy": "standard",
        "expires_ms": clock.now_ms + 600_000,
    }
    assert handle not in shown.text

    decided = await consent(oauth_owner, account, scopes=["logs"], privacy="strict")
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
    assert (await oauth_owner.get("/api/oauth/consent")).status_code == 404

    answered = await exchange(oauth_client, asking, back["code"])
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
    r = await oauth_client.post("/mcp", json={}, headers=bearer(body["access_token"]))
    assert r.status_code == 200, r.text
    assert oauth_program.seen == [(grant.id, "public", frozenset({"read", "logs"}))]
    assert (
        await oauth_lan.post("/mcp", json={}, headers=bearer(body["access_token"]))
    ).status_code == 401
    # A refresh token is never a bearer.
    r = await oauth_client.post("/mcp", json={}, headers=bearer(body["refresh_token"]))
    assert r.status_code == 401


async def test_the_documents_say_iss_is_sent(oauth_client: AsyncClient) -> None:
    document = (await oauth_client.get("/.well-known/oauth-authorization-server")).json()
    assert document["authorization_response_iss_parameter_supported"] is True


async def test_every_authorisation_response_carries_iss(
    oauth_owner: AsyncClient, account: Owner, clock: Clock
) -> None:
    # Errors sent back to the client, each with the state it gave and the issuer.
    cases: list[tuple[Asking, dict[str, str], str]] = [
        (Asking(scope="read everything"), {}, "invalid_scope"),
        (Asking(scope="read  logs"), {}, "invalid_scope"),
        (Asking(scope="read\tlogs"), {}, "invalid_scope"),
        (Asking(scope=" read"), {}, "invalid_scope"),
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
        r = await authorize(oauth_owner, asking, **extra)
        back = error_of(r)
        assert back["error"] == error, (asking, back)
        assert back["iss"] == PUBLIC
        assert back.get("state") == (asking.state if len(asking.state or "") < 2000 else None)
        assert "set-cookie" not in r.headers
        assert r.headers["cache-control"] == "no-store"
    # A parameter given twice is refused, as RFC 6749 says.
    asking = Asking()
    r = await oauth_owner.get(f"/oauth/authorize?{asking.query()}&scope=read")
    back = error_of(r)
    assert back["error"] == "invalid_request"
    # The client's state still goes back with it, so that the client can tell the answer is its.
    assert back["state"] == asking.state and back["iss"] == PUBLIC
    clock.advance(7_000)
    r = await oauth_owner.get(f"/oauth/authorize?{asking.query()}&state=other")
    back = error_of(r)
    assert back["error"] == "invalid_request" and "state" not in back
    # Deny, and Allow, likewise.
    clock.advance(60_000)
    asking = Asking()
    await authorize(oauth_owner, asking)
    denied = await consent(oauth_owner, account, allow=False)
    back = single(urlsplit(denied.json()["redirect"]).query)
    assert back == {"error": "access_denied", "state": asking.state, "iss": PUBLIC}
    asking = Asking(state=None)
    await authorize(oauth_owner, asking)
    allowed = await consent(oauth_owner, account)
    back = single(urlsplit(allowed.json()["redirect"]).query)
    assert set(back) == {"code", "iss"} and back["iss"] == PUBLIC


async def test_an_unknown_client_or_redirect_is_refused_before_anything_else(
    oauth_owner: AsyncClient, engine: AsyncEngine
) -> None:
    cases = [
        Asking(client_id="https://attacker.example.test/client.json"),
        Asking(client_id="https://attacker.example.test/client.json", scope="nonsense"),
        Asking(redirect_uri="https://attacker.example.test/callback"),
        Asking(redirect_uri="http://127.0.0.1:3118/callback?x=1"),
        Asking(client_id=CODEX, redirect_uri="http://127.0.0.1:3118/elsewhere"),
    ]
    for asking in cases:
        r = await authorize(oauth_owner, asking)
        # Told to the owner, never sent to a redirect the hub cannot trust.
        assert r.status_code == 400, asking
        assert "location" not in r.headers and "set-cookie" not in r.headers
        # A page for the owner, in words, since a browser shows it as it stands.
        assert r.headers["content-type"].startswith("text/plain")
        assert r.text.startswith("The program that sent you here is not one this hub knows")
        assert "attacker" not in r.text
    asking = Asking()
    for query in (
        "",
        "redirect_uri=x",
        f"client_id={CLAUDE_CODE}",
        f"{asking.query()}&client_id={CLAUDE_CODE}",
        f"{asking.query()}&redirect_uri={CALLBACK}",
    ):
        r = await oauth_owner.get(f"/oauth/authorize?{query}")
        assert r.status_code == 400 and "location" not in r.headers
    assert (await oauth_owner.get("/api/oauth/consent")).status_code == 404
    assert await count(engine, oauth_codes) == 0


# What a code is bound to


async def test_a_code_is_redeemed_only_with_every_binding(
    oauth_owner: AsyncClient,
    oauth_public: FastAPI,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
) -> None:
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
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
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{60 + n}") as client:
            r = await exchange(client, asking, code, **changes)
        assert r.status_code == status, (changes, r.text)
        assert r.json()["error"] == error, changes
        assert r.headers["cache-control"] == "no-store"
        assert code not in r.text and asking.verifier not in r.text
    assert await count(engine, grants) == 0
    # None of those spent it: the client that holds the verifier still can.
    assert (await exchange(oauth_client, asking, code)).status_code == 200


async def test_a_code_lasts_a_minute(
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner, clock: Clock
) -> None:
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    clock.advance(60_001)
    r = await exchange(oauth_client, asking, code)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


async def test_a_code_is_redeemed_only_on_the_listener_it_was_made_for(
    oauth_owner: AsyncClient, oauth_lan: AsyncClient, account: Owner
) -> None:
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    r = await exchange(oauth_lan, asking, code)
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    r = await exchange(oauth_lan, asking, code, resource=f"{LAN}/mcp")
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


async def test_a_replayed_code_is_refused_and_its_tokens_revoked(
    oauth_owner: AsyncClient,
    oauth_client: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
) -> None:
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    first = await exchange(oauth_client, asking, code)
    assert first.status_code == 200
    tokens = first.json()
    assert (
        await oauth_client.post("/mcp", json={}, headers=bearer(tokens["access_token"]))
    ).status_code == 200
    async with engine.connect() as conn:
        epoch = await read_epoch(conn)
    # A client that lost the first answer and asks again is replaying the code too.
    again = await exchange(oauth_client, asking, code)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    r = await oauth_client.post("/mcp", json={}, headers=bearer(tokens["access_token"]))
    assert r.status_code == 401
    assert (await refresh(oauth_client, str(tokens["refresh_token"]))).status_code == 400
    (grant,) = await grant_rows(engine)
    assert grant.revoked_ms is not None
    async with engine.connect() as conn:
        assert await read_epoch(conn) != epoch
    assert (settings.data_dir / "grants.epoch").read_text().strip() != epoch
    # The client signs in again from the start, and that works.
    await tokens_for(oauth_owner, oauth_client, account)


async def test_two_exchanges_at_once_make_one_grant(
    oauth_owner: AsyncClient, oauth_public: FastAPI, account: Owner, engine: AsyncEngine
) -> None:
    for _ in range(5):
        asking = Asking()
        code = await code_for(oauth_owner, account, asking)
        before = await count(engine, grants)
        clients = [client_of(oauth_public, PUBLIC, f"198.51.100.{n}") for n in (41, 42, 43)]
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
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner
) -> None:
    # Approving less than was asked for.
    body = await tokens_for(oauth_owner, oauth_client, account, scopes=[])
    assert body["scope"] == "read"
    # Asking for nothing is asking for `read`, which every grant holds.
    asking = Asking(scope=None)
    await authorize(oauth_owner, asking)
    assert (await oauth_owner.get("/api/oauth/consent")).json()["scopes"] == ["read"]
    decided = await consent(oauth_owner, account, scopes=[])
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    answered = await exchange(oauth_client, asking, code)
    assert answered.json()["scope"] == "read"


async def test_scopes_are_never_widened(
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner
) -> None:
    asking = Asking(scope="read logs")
    await authorize(oauth_owner, asking)
    r = await consent(oauth_owner, account, scopes=["logs", "act"])
    assert r.status_code == 422
    # Still open, for the owner to decide again.
    assert (await oauth_owner.get("/api/oauth/consent")).status_code == 200
    r = await consent(oauth_owner, account, scopes=["logs"])
    code = single(urlsplit(r.json()["redirect"]).query)["code"]
    tokens = (await exchange(oauth_client, asking, code)).json()
    r = await refresh(oauth_client, tokens["refresh_token"], scope="read logs act")
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"
    r = await refresh(oauth_client, tokens["refresh_token"], resource=f"{LAN}/mcp")
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    # Neither spent it.
    r = await refresh(oauth_client, tokens["refresh_token"], scope="read")
    assert r.status_code == 200 and r.json()["scope"] == "logs read"


async def test_deny_sends_access_denied_and_makes_nothing(
    oauth_owner: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    asking = Asking()
    await authorize(oauth_owner, asking)
    denied = await consent(oauth_owner, account, allow=False)
    assert denied.status_code == 200
    assert single(urlsplit(denied.json()["redirect"]).query)["error"] == "access_denied"
    assert "max-age=0" in denied.headers["set-cookie"].lower()
    assert await count(engine, oauth_codes) == 0
    assert (await oauth_owner.get("/api/oauth/consent")).status_code == 404


async def test_a_code_stays_on_its_listener_when_both_share_an_address(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    web_dir: Path,
    account: Owner,
) -> None:
    # A split horizon: the same name inside and outside, so the two resources are equal.
    same = settings.model_copy(
        update={"web_dir": web_dir, "public_url": PUBLIC, "lan_url": PUBLIC, "public_port": 7268}
    )
    oauth_hub = create_app(same, engine, box=box, clock=clock)
    oauth_public = create_public_app(oauth_hub.state, same)
    asking = Asking()
    async with client_of(oauth_public, PUBLIC, "198.51.100.10") as oauth_browser:
        assert (await sign_in(oauth_browser, account)).status_code == 200
        code = await code_for(oauth_browser, account, asking)
    async with client_of(oauth_hub, PUBLIC, "192.0.2.30") as inside:
        r = await exchange(inside, asking, code)
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    async with client_of(oauth_public, PUBLIC, "198.51.100.20") as outside:
        assert (await exchange(outside, asking, code)).status_code == 200
    (grant,) = await grant_rows(engine)
    assert grant.audience == "public" and grant.revoked_ms is None


async def test_a_used_code_with_the_wrong_verifier_ends_nothing(
    oauth_owner: AsyncClient, oauth_public: FastAPI, account: Owner, engine: AsyncEngine
) -> None:
    # Whoever saw a used code, in a log say, could otherwise end the grant made with it.
    asking = Asking()
    code = await code_for(oauth_owner, account, asking)
    async with client_of(oauth_public, PUBLIC, "198.51.100.21") as client:
        tokens = (await exchange(client, asking, code)).json()
    other = Asking()
    for n, changes in enumerate(
        (
            {"code_verifier": other.verifier},
            {"redirect_uri": "http://127.0.0.1:3119/callback"},
            {"client_id": CODEX, "redirect_uri": CALLBACK},
        )
    ):
        async with client_of(oauth_public, PUBLIC, f"198.51.100.{30 + n}") as client:
            r = await exchange(client, asking, code, **changes)
            assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    (grant,) = await grant_rows(engine)
    assert grant.revoked_ms is None
    async with client_of(oauth_public, PUBLIC, "198.51.100.40") as client:
        r = await client.post("/mcp", json={}, headers=bearer(tokens["access_token"]))
        assert r.status_code == 200
