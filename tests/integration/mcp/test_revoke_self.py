"""A program ending its own grant, as `pan logout` does, with nothing but the token it holds."""

from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.auth.grants import Scope
from panoptes.config import Settings
from panoptes.db.schema import grants, mcp_audit
from panoptes.store.grants import create_token_grant, read_epoch_file

DAY = 86_400_000
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
JSON_RPC = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
async def program(mcp_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as client:
        yield client


async def token(engine: AsyncEngine, clock: Clock) -> str:
    async with engine.begin() as conn:
        _, made = await create_token_grant(
            conn,
            name="laptop",
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )
    return made


def bearer(made: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {made}"}


async def reaches_mcp(program: AsyncClient, made: str) -> bool:
    r = await program.post("/mcp", json=INITIALIZE, headers=JSON_RPC | bearer(made))
    return r.status_code == 200


async def test_a_token_revokes_its_own_grant_and_no_other(
    program: AsyncClient, engine: AsyncEngine, clock: Clock, settings: Settings
) -> None:
    mine, theirs = await token(engine, clock), await token(engine, clock)
    epoch = read_epoch_file(settings.data_dir)
    r = await program.post("/mcp/revoke", headers=bearer(mine))
    assert r.status_code == 204
    assert not await reaches_mcp(program, mine)
    assert await reaches_mcp(program, theirs)
    async with engine.connect() as conn:
        ended = (await conn.execute(sa.select(grants.c.name, grants.c.revoked_ms))).all()
        audited = (await conn.execute(sa.select(mcp_audit.c.tool, mcp_audit.c.outcome))).all()
    assert [row.revoked_ms is not None for row in ended] == [True, False]
    assert ("revoke", "ok") in [tuple(row) for row in audited]
    # Revoked as the owner revokes, turning the epoch with it.
    assert read_epoch_file(settings.data_dir) != epoch
    # Once ended, the token cannot reach the route again.
    assert (await program.post("/mcp/revoke", headers=bearer(mine))).status_code == 401


async def test_revoking_needs_a_token_and_takes_post_alone(
    program: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    mine = await token(engine, clock)
    assert (await program.post("/mcp/revoke")).status_code == 401
    assert (await program.get("/mcp/revoke", headers=bearer(mine))).status_code == 405
    assert (await program.post("/mcp/revoke/", headers=bearer(mine))).status_code == 404
    assert (await program.post("/MCP/revoke", headers=bearer(mine))).status_code == 404
    assert await reaches_mcp(program, mine)


async def test_revoking_passes_the_same_gate_as_mcp(
    program: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    mine = await token(engine, clock)
    with_cookie = bearer(mine) | {"Cookie": "panoptes_session=x"}
    assert (await program.post("/mcp/revoke", headers=with_cookie)).status_code == 401
    foreign = bearer(mine) | {"Origin": "http://198.51.100.7"}
    assert (await program.post("/mcp/revoke", headers=foreign)).status_code == 403
    assert (await program.post("/mcp/revoke", headers=bearer("pno_" + "x" * 43))).status_code == 401
    big = await program.post("/mcp/revoke", headers=bearer(mine), content=b"x" * 70_000)
    assert big.status_code == 413
    assert await reaches_mcp(program, mine)
    async with engine.connect() as conn:
        audited = (await conn.execute(sa.select(mcp_audit.c.tool))).scalars().all()
    assert "revoke" not in audited


async def test_a_public_grant_cannot_revoke_through_the_lan(
    program: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        _, public = await create_token_grant(
            conn,
            name="connector",
            scopes=frozenset({Scope.READ}),
            privacy="standard",
            audience="public",
            expires_ms=clock.now_ms + DAY,
            now_ms=clock.now_ms,
        )
    assert (await program.post("/mcp/revoke", headers=bearer(public))).status_code == 401
