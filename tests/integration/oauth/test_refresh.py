"""Refresh tokens: each use rotates the family, a spent one presented again ends it, and a grant
made through OAuth lasts 90 days idle and a year at most; and what clears codes and connectors."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from accounts import Clock, Owner, sign_in
from oauth_flow import CLAUDE_CODE, LAN, PUBLIC, Asking, code_for, exchange, refresh, tokens_for
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.auth.grants import Scope as GrantScope
from panoptes.auth.sessions import token_hash
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import grant_tokens, grants, oauth_clients, oauth_codes
from panoptes.oauth.clients import CLAUDE_CALLBACKS
from panoptes.restore import restore_copy
from panoptes.store.grants import (
    check_epoch,
    create_token_grant,
    revoke_all,
    revoking,
)
from panoptes.store.housekeeping import housekeep
from panoptes.store.oauth_clients import create_connector, remove_connector

DAY = 86_400_000


class Program:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive()).get("more_body", False):
            pass
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


@pytest.fixture
def configured(settings: Settings, web_dir: Path) -> Settings:
    return settings.model_copy(
        update={"web_dir": web_dir, "public_url": PUBLIC, "lan_url": LAN, "public_port": 7268}
    )


@pytest.fixture
def hub(configured: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    app = create_app(configured, engine, box=box, clock=clock)
    app.router.routes.insert(0, Route("/mcp", Program(), methods=["POST"]))
    return app


@pytest.fixture
def public(hub: FastAPI, configured: Settings) -> FastAPI:
    app = create_public_app(hub.state, configured)
    app.router.routes.insert(0, Route("/mcp", Program(), methods=["POST"]))
    return app


def client_of(app: FastAPI, peer: str) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, client=(peer, 50000)), base_url=PUBLIC)


@pytest.fixture
async def owner(public: FastAPI, account: Owner) -> AsyncIterator[AsyncClient]:
    async with client_of(public, "198.51.100.10") as browser:
        assert (await sign_in(browser, account)).status_code == 200
        yield browser


class Programs:
    """The client, from a new address now and then, so that the endpoints' limit per address is
    not what answers a test that refreshes many times."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._calls = 0

    async def post(
        self,
        url: str,
        *,
        data: Mapping[str, Any] | None = None,
        json: object = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        self._calls += 1
        async with client_of(self._app, f"198.51.100.{self._calls % 250 + 1}") as c:
            return await c.post(url, data=data, json=json, headers=headers)


@pytest.fixture
def programs(public: FastAPI) -> Programs:
    return Programs(public)


async def works(programs: Programs, access: object) -> bool:
    r = await programs.post("/mcp", json={}, headers={"Authorization": f"Bearer {access}"})
    return r.status_code == 200


async def fresh(owner: AsyncClient, programs: Programs, account: Owner) -> dict[str, Any]:
    asking = Asking()
    code = await code_for(owner, account, asking)
    r = await exchange(programs, asking, code)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def rotate(programs: Programs, token: str, **extra: str) -> Response:
    return await refresh(programs, token, **extra)


async def live_tokens(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        found = await conn.execute(
            select(func.count())
            .select_from(grant_tokens)
            .join(grants, grants.c.id == grant_tokens.c.grant_id)
            .where(grants.c.revoked_ms.is_(None), grant_tokens.c.spent_ms.is_(None))
        )
        return int(found.scalar_one())


async def test_each_refresh_rotates_the_family(
    owner: AsyncClient, programs: Programs, account: Owner, engine: AsyncEngine
) -> None:
    first = await fresh(owner, programs, account)
    second = await rotate(programs, first["refresh_token"])
    assert second.status_code == 200, second.text
    assert second.headers["cache-control"] == "no-store"
    body = second.json()
    assert body["refresh_token"] != first["refresh_token"]
    assert body["access_token"] != first["access_token"]
    assert body["scope"] == "act logs read" and body["expires_in"] == 3600
    assert await works(programs, body["access_token"])
    third = await rotate(programs, body["refresh_token"])
    assert third.status_code == 200
    async with engine.connect() as conn:
        families = await conn.execute(
            select(func.count(func.distinct(grant_tokens.c.family))).where(
                grant_tokens.c.type == "refresh"
            )
        )
        assert families.scalar_one() == 1
    assert await count_grants(engine) == 1


async def count_grants(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return int((await conn.execute(select(func.count()).select_from(grants))).scalar_one())


async def test_a_spent_refresh_token_presented_again_ends_the_family(
    owner: AsyncClient, programs: Programs, account: Owner, engine: AsyncEngine
) -> None:
    first = await fresh(owner, programs, account)
    second = (await rotate(programs, first["refresh_token"])).json()
    third = (await rotate(programs, second["refresh_token"])).json()
    # The first, spent two rotations ago, still reaches the reuse check.
    reused = await rotate(programs, first["refresh_token"])
    assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"
    assert not await works(programs, third["access_token"])
    assert (await rotate(programs, third["refresh_token"])).status_code == 400
    assert await live_tokens(engine) == 0
    async with engine.connect() as conn:
        revoked = await conn.execute(select(grants.c.revoked_ms))
        assert revoked.scalar_one() is not None


async def test_a_refresh_token_is_only_its_clients_and_listeners(
    owner: AsyncClient, programs: Programs, public: FastAPI, hub: FastAPI, account: Owner
) -> None:
    first = await fresh(owner, programs, account)
    r = await rotate(
        programs, first["refresh_token"], client_id="https://chatgpt.com/oauth/codex/client.json"
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    async with AsyncClient(
        transport=ASGITransport(app=hub, client=("192.0.2.9", 1)), base_url=LAN
    ) as lan:
        r = await refresh(lan, first["refresh_token"])
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    # Neither spent it, and neither was taken for a reuse.
    assert (await rotate(programs, first["refresh_token"])).status_code == 200


async def test_a_grant_lasts_ninety_days_idle_and_a_year_at_most(
    owner: AsyncClient, programs: Programs, account: Owner, clock: Clock, engine: AsyncEngine
) -> None:
    tokens = await fresh(owner, programs, account)
    made_ms = clock.now_ms
    # Used within each 90 days, it lasts.
    for _ in range(4):
        clock.advance(89 * DAY)
        r = await rotate(programs, tokens["refresh_token"])
        assert r.status_code == 200, r.text
        tokens = r.json()
        async with engine.connect() as conn:
            idle = (await conn.execute(select(grants.c.idle_expires_ms))).scalar_one()
        assert idle == min(clock.now_ms + 90 * DAY, made_ms + 365 * DAY)
    # 356 days on: what is left of the year, not another 90 days.
    clock.advance(9 * DAY + 1)
    assert clock.now_ms > made_ms + 365 * DAY
    r = await rotate(programs, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert not await works(programs, tokens["access_token"])

    # Signed in again, the year having ended the owner's session too.
    assert (await sign_in(owner, account)).status_code == 200
    idle_tokens = await fresh(owner, programs, account)
    clock.advance(90 * DAY + 1)
    r = await rotate(programs, idle_tokens["refresh_token"])
    assert r.status_code == 400


async def test_an_access_token_lasts_an_hour(
    owner: AsyncClient, programs: Programs, account: Owner, clock: Clock
) -> None:
    tokens = await fresh(owner, programs, account)
    clock.advance(3_600_000 - 1)
    assert await works(programs, tokens["access_token"])
    clock.advance(1)
    assert not await works(programs, tokens["access_token"])
    assert (await rotate(programs, tokens["refresh_token"])).status_code == 200


async def test_two_refreshes_at_once_with_one_token_end_the_family(
    owner: AsyncClient, public: FastAPI, programs: Programs, account: Owner, engine: AsyncEngine
) -> None:
    tokens = await fresh(owner, programs, account)
    clients = [client_of(public, f"198.51.100.{n}") for n in (71, 72)]
    try:
        answers = await asyncio.gather(*(refresh(c, tokens["refresh_token"]) for c in clients))
    finally:
        for c in clients:
            await c.aclose()
    # One rotated it and the other presented it spent, which ends what the first was given.
    assert sorted(a.status_code for a in answers) == [200, 400]
    assert await live_tokens(engine) == 0


async def test_revocation_racing_a_refresh_leaves_nothing_in_force(
    owner: AsyncClient, public: FastAPI, programs: Programs, account: Owner, engine: AsyncEngine
) -> None:
    for n in range(6):
        tokens = await fresh(owner, programs, account)
        a = client_of(public, f"203.0.113.{n + 1}")
        b = client_of(public, f"203.0.113.{n + 101}")
        try:
            revoked, refreshed = await asyncio.gather(
                a.post(
                    "/oauth/revoke",
                    data={"token": tokens["access_token"], "client_id": CLAUDE_CODE},
                ),
                refresh(b, tokens["refresh_token"]),
            )
        finally:
            await a.aclose()
            await b.aclose()
        assert revoked.status_code == 200
        assert refreshed.status_code in {200, 400}
        if refreshed.status_code == 200:
            assert not await works(programs, refreshed.json()["access_token"])
            assert (await rotate(programs, refreshed.json()["refresh_token"])).status_code == 400
        assert await live_tokens(engine) == 0


async def test_a_removed_connectors_refresh_is_refused(
    owner: AsyncClient,
    programs: Programs,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
    clock: Clock,
) -> None:
    async with engine.begin() as conn:
        connector = await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    asking = Asking(client_id=connector.client_id, redirect_uri=CLAUDE_CALLBACKS[0])
    tokens = await tokens_for(owner, programs, account, asking)
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await remove_connector(conn, connector.client_id, clock.now_ms, rotation=rotation)
    r = await rotate(programs, str(tokens["refresh_token"]), client_id=connector.client_id)
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    assert not await works(programs, tokens["access_token"])


# What clears codes and connectors


async def codes(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return int((await conn.execute(select(func.count()).select_from(oauth_codes))).scalar_one())


async def test_revoking_every_grant_deletes_every_code(
    owner: AsyncClient,
    programs: Programs,
    account: Owner,
    engine: AsyncEngine,
    settings: Settings,
    clock: Clock,
) -> None:
    asking = Asking()
    code = await code_for(owner, account, asking)
    assert await codes(engine) == 1
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke_all(conn, clock.now_ms, rotation=rotation)
    assert await codes(engine) == 0
    assert (await exchange(programs, asking, code)).status_code == 400
    # The start's check of the epoch goes through the same revocation.
    await code_for(owner, account, Asking())
    (settings.data_dir / "grants.epoch").write_text("another\n")
    await check_epoch(engine, settings.data_dir, clock.now_ms)
    assert await codes(engine) == 0


async def test_a_restored_copy_holds_no_codes_or_connectors(
    owner: AsyncClient, account: Owner, engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await create_connector(
            conn, name="Claude", redirect_uris=CLAUDE_CALLBACKS, now_ms=clock.now_ms
        )
    await code_for(owner, account, Asking())
    copy = settings.data_dir / "copy.db"
    source = sqlite3.connect(settings.database_path)
    target = sqlite3.connect(copy)
    source.backup(target)
    source.close()
    target.close()
    await engine.dispose()
    restore_copy(settings, str(copy), now_ms=clock.now_ms)
    restored = sqlite3.connect(settings.database_path)
    try:
        for table in ("oauth_codes", "oauth_clients", "grants", "grant_tokens"):
            assert restored.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table  # noqa: S608
    finally:
        restored.close()


async def test_housekeeping_drops_expired_tokens_and_old_codes(
    owner: AsyncClient,
    programs: Programs,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    tokens = await fresh(owner, programs, account)
    async with engine.begin() as conn:
        _grant, owner_token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({GrantScope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )
    unused = Asking()
    await code_for(owner, account, unused)
    assert await codes(engine) == 2
    clock.advance(2 * 3_600_000)
    pruned = await housekeep(engine, clock.now_ms)
    # The hour-old access token and the unused code, past their time; the spent code is kept a
    # day, to tell a replay.
    assert pruned.grant_tokens == 1 and pruned.oauth_codes == 1
    async with engine.connect() as conn:
        kept = set((await conn.execute(select(grant_tokens.c.hash))).scalars())
    assert token_hash(tokens["access_token"]) not in kept
    assert token_hash(tokens["refresh_token"]) in kept
    assert token_hash(owner_token) in kept
    clock.advance(DAY)
    await housekeep(engine, clock.now_ms)
    assert await codes(engine) == 0
    async with engine.connect() as conn:
        clients = (await conn.execute(select(func.count()).select_from(oauth_clients))).scalar_one()
    assert clients == 0
