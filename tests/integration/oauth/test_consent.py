"""The consent transaction: what the owner must be and do to allow a client, the cookie that holds
the request, its limits, and a connector removed while it waits."""

import asyncio
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from oauth_flow import (
    CONSENT_COOKIE,
    LAN,
    PUBLIC,
    Asking,
    authorize,
    client_of,
    code_for,
    consent,
    count,
    exchange,
    grant_rows,
    refresh,
    single,
    tokens_for,
)
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.auth.sessions import SESSION_COOKIE, new_token, token_hash
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import oauth_clients, oauth_codes
from panoptes.oauth.clients import CLAUDE_CALLBACKS
from panoptes.store.auth import VIA_PROXY, create_session
from panoptes.store.oauth_clients import create_connector
from panoptes.store.passkeys import add_passkey

DAY = 86_400_000
CODEX = "https://chatgpt.com/oauth/codex/client.json"
HEADER = "Remote-User"
PROXY_SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
PROXY = "172.18.0.2"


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
    request_id = (await owner.get("/api/oauth/consent")).json()["id"]
    body = {"id": request_id, "allow": True, "scopes": ["logs"], "privacy": "standard"}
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
        r = await consent(browser, account, request_id="any")
        assert r.status_code == 401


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
        shown = (await browser.get("/api/oauth/consent")).json()
        assert shown["resource"] == f"{LAN}/mcp"
        given = {"id": shown["id"], "allow": True, "scopes": [], "privacy": "standard"}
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


async def test_an_answer_is_for_the_request_the_page_showed(
    owner: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    await authorize(owner, Asking())
    shown = (await owner.get("/api/oauth/consent")).json()
    # Another request reaches this browser meanwhile, by a second flow or a page that navigates
    # it to /oauth/authorize, and replaces the cookie.
    other = Asking(client_id=CODEX)
    await authorize(owner, other)
    r = await consent(owner, account, request_id=shown["id"])
    assert r.status_code == 409
    assert await count(engine, oauth_codes) == 0
    # The request now waiting is still there, to be read and answered as itself.
    now = (await owner.get("/api/oauth/consent")).json()
    assert now["client"]["client_id"] == CODEX and now["id"] != shown["id"]
    body = {"allow": True, "scopes": [], "privacy": "standard", "password": account.password}
    r = await owner.post("/api/oauth/consent", json=body, headers=await csrf_headers(owner))
    assert r.status_code == 422
    assert (await consent(owner, account, request_id=now["id"])).status_code == 200


async def test_two_answers_at_once_make_one_code(
    owner: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    await authorize(owner, Asking())
    request_id = (await owner.get("/api/oauth/consent")).json()["id"]
    answers = await asyncio.gather(
        consent(owner, account, request_id=request_id),
        consent(owner, account, allow=False, request_id=request_id),
    )
    assert sorted(a.status_code for a in answers) == [200, 404]
    assert await count(engine, oauth_codes) <= 1


async def test_a_request_is_answered_only_on_the_listener_it_was_made_on(
    owner: AsyncClient, lan: AsyncClient, account: Owner, clock: Clock
) -> None:
    opened = await authorize(owner, Asking())
    handle = opened.cookies[CONSENT_COOKIE]
    clock.advance(30_000)
    assert (await sign_in(lan, account)).status_code == 200
    lan.cookies.set(CONSENT_COOKIE, handle, domain="hub.example.test")
    assert (await lan.get("/api/oauth/consent")).status_code == 404
    assert (await consent(lan, account, request_id="any")).status_code == 404
    assert (await owner.get("/api/oauth/consent")).status_code == 200
