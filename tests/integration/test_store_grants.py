import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.auth.grants import Audience, Scope, new_code, new_refresh_token
from panoptes.auth.sessions import token_hash
from panoptes.config import Settings
from panoptes.db.schema import grant_tokens, grants, suggestions
from panoptes.store.grants import (
    Grant,
    create_token_grant,
    grant_for_bearer,
    list_grants,
    lock_live,
    revoke,
    revoke_all,
    revoking,
)

T = 1_700_000_000_000
DAY = 86_400_000


async def _grant(
    engine: AsyncEngine,
    name: str = "Laptop agent",
    *,
    scopes: frozenset[Scope] = frozenset({Scope.READ, Scope.LOGS}),
    audience: Audience = "lan",
    expires_ms: int = T + 30 * DAY,
    now_ms: int = T,
) -> tuple[Grant, str]:
    async with engine.begin() as conn:
        return await create_token_grant(
            conn,
            name=name,
            scopes=scopes,
            privacy="strict",
            audience=audience,
            expires_ms=expires_ms,
            now_ms=now_ms,
        )


async def _bearer(engine: AsyncEngine, token: str, audience: Audience, now_ms: int) -> Grant | None:
    async with engine.begin() as conn:
        return await grant_for_bearer(conn, token, audience, now_ms)


async def list_grants_now(engine: AsyncEngine) -> list[Grant]:
    async with engine.connect() as conn:
        return await list_grants(conn)


async def test_a_token_grant_is_made_with_an_owner_token(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    assert token.startswith("pno_")
    assert grant == Grant(
        id=grant.id,
        kind="token",
        client_id=None,
        name="Laptop agent",
        scopes=frozenset({Scope.READ, Scope.LOGS}),
        privacy="strict",
        audience="lan",
        created_ms=T,
        last_used_ms=None,
        last_address=None,
        expires_ms=T + 30 * DAY,
        idle_expires_ms=None,
        revoked_ms=None,
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(select(grant_tokens))).mappings().all()
    assert [dict(row) for row in rows] == [
        {
            "hash": token_hash(token),
            "grant_id": grant.id,
            "type": "owner",
            "family": None,
            "expires_ms": T + 30 * DAY,
            "spent_ms": None,
        }
    ]


async def test_read_is_always_among_a_grants_scopes(engine: AsyncEngine) -> None:
    grant, _ = await _grant(engine, scopes=frozenset({Scope.ACT}))
    assert grant.scopes == {Scope.READ, Scope.ACT}
    assert (await list_grants_now(engine))[0].scopes == {Scope.READ, Scope.ACT}


async def test_a_grant_is_found_only_by_its_own_token(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    other, other_token = await _grant(engine, "Desktop agent")
    found = await _bearer(engine, token, "lan", T + 1)
    assert found is not None and found.id == grant.id
    found = await _bearer(engine, other_token, "lan", T + 1)
    assert found is not None and found.id == other.id
    for wrong in ("", "pno_", token[:-1], token + "x", token.upper(), token_hash(token)):
        assert await _bearer(engine, wrong, "lan", T + 1) is None


async def test_a_grant_is_found_only_at_its_own_audience(engine: AsyncEngine) -> None:
    _, lan_token = await _grant(engine, audience="lan")
    _, public_token = await _grant(engine, "Connector", audience="public")
    assert await _bearer(engine, lan_token, "public", T + 1) is None
    assert await _bearer(engine, public_token, "lan", T + 1) is None
    assert await _bearer(engine, lan_token, "lan", T + 1) is not None
    assert await _bearer(engine, public_token, "public", T + 1) is not None


async def test_a_grant_is_not_found_once_it_has_expired(engine: AsyncEngine) -> None:
    _, token = await _grant(engine, expires_ms=T + DAY)
    assert await _bearer(engine, token, "lan", T + DAY - 1) is not None
    assert await _bearer(engine, token, "lan", T + DAY) is None


async def test_a_token_is_not_found_once_it_has_expired_though_its_grant_lives(
    engine: AsyncEngine,
) -> None:
    grant, token = await _grant(engine, expires_ms=T + 30 * DAY)
    async with engine.begin() as conn:
        await conn.execute(update(grant_tokens).values(expires_ms=T + DAY))
    assert await _bearer(engine, token, "lan", T + DAY) is None
    assert grant.expires_ms > T + DAY


async def test_a_revoked_grant_is_not_found_even_with_its_token_left(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    async with engine.begin() as conn:
        await conn.execute(update(grants).where(grants.c.id == grant.id).values(revoked_ms=T + 1))
    assert await _bearer(engine, token, "lan", T + 2) is None


async def test_an_expired_grant_is_not_found_though_its_token_lives(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine, expires_ms=T + 30 * DAY)
    async with engine.begin() as conn:
        await conn.execute(update(grants).where(grants.c.id == grant.id).values(expires_ms=T + DAY))
    assert await _bearer(engine, token, "lan", T + DAY - 1) is not None
    assert await _bearer(engine, token, "lan", T + DAY) is None


async def test_a_grant_is_not_found_once_it_has_been_idle_too_long(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    async with engine.begin() as conn:
        await conn.execute(
            update(grants).where(grants.c.id == grant.id).values(idle_expires_ms=T + DAY)
        )
    assert await _bearer(engine, token, "lan", T + DAY - 1) is not None
    assert await _bearer(engine, token, "lan", T + DAY) is None


async def test_only_an_owner_or_access_token_is_a_bearer(engine: AsyncEngine) -> None:
    grant, _ = await _grant(engine)
    refresh, code, access = new_refresh_token(), new_code(), "pna_" + "A" * 43
    async with engine.begin() as conn:
        await conn.execute(
            insert(grant_tokens),
            [
                {"hash": token_hash(t), "grant_id": grant.id, "type": kind, "expires_ms": T + DAY}
                for t, kind in ((refresh, "refresh"), (code, "code"), (access, "access"))
            ],
        )
    assert await _bearer(engine, refresh, "lan", T + 1) is None
    assert await _bearer(engine, code, "lan", T + 1) is None
    found = await _bearer(engine, access, "lan", T + 1)
    assert found is not None and found.id == grant.id


async def test_a_spent_token_is_not_a_bearer(engine: AsyncEngine) -> None:
    _, token = await _grant(engine)
    async with engine.begin() as conn:
        await conn.execute(update(grant_tokens).values(spent_ms=T + 1))
    assert await _bearer(engine, token, "lan", T + 2) is None


async def test_last_use_is_written_at_most_once_a_minute(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    found = await _bearer(engine, token, "lan", T + 10)
    assert found is not None and found.last_used_ms == T + 10
    found = await _bearer(engine, token, "lan", T + 10 + 59_999)
    assert found is not None and found.last_used_ms == T + 10
    assert (await list_grants_now(engine))[0].last_used_ms == T + 10
    found = await _bearer(engine, token, "lan", T + 10 + 60_000)
    assert found is not None and found.last_used_ms == T + 10 + 60_000
    assert (await list_grants_now(engine))[0].last_used_ms == T + 10 + 60_000
    assert grant.last_used_ms is None


async def test_the_last_address_is_written_with_the_last_use(engine: AsyncEngine) -> None:
    _, token = await _grant(engine)
    first, later, latest = "192.0.2.10", "192.0.2.11", "2001:db8::12"
    async with engine.begin() as conn:
        found = await grant_for_bearer(conn, token, "lan", T + 10, address=first)
    assert found is not None and found.last_address == first
    async with engine.begin() as conn:
        found = await grant_for_bearer(conn, token, "lan", T + 20, address=later)
    # Within the minute nothing is written, the address included.
    assert found is not None and found.last_address == first
    async with engine.begin() as conn:
        found = await grant_for_bearer(conn, token, "lan", T + 10 + 60_000, address=latest)
    assert found is not None and found.last_address == latest
    assert (await list_grants_now(engine))[0].last_address == latest
    # A lookup that names no address leaves the last one alone.
    found = await _bearer(engine, token, "lan", T + 10 + 120_000)
    assert found is not None and found.last_address == latest


@pytest.mark.parametrize("given", ["unknown", "not an address", "192.0.2.10:443", ""])
async def test_an_address_that_is_not_one_is_kept_as_none(engine: AsyncEngine, given: str) -> None:
    _, token = await _grant(engine)
    async with engine.begin() as conn:
        await conn.execute(update(grants).values(last_address="192.0.2.9"))
        found = await grant_for_bearer(conn, token, "lan", T + 10, address=given)
    assert found is not None and found.last_address is None
    assert (await list_grants_now(engine))[0].last_address is None


async def test_a_revoked_grant_is_not_found_and_its_tokens_are_gone(
    engine: AsyncEngine, settings: Settings
) -> None:
    grant, token = await _grant(engine)
    other, other_token = await _grant(engine, "Desktop agent")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, grant.id, T + 5, rotation=rotation) is True
        # Revoking it again changes nothing, and neither does an id that names no grant.
        assert await revoke(conn, grant.id, T + 6, rotation=rotation) is False
        assert await revoke(conn, 9999, T + 6, rotation=rotation) is False
    assert await _bearer(engine, token, "lan", T + 7) is None
    assert await _bearer(engine, other_token, "lan", T + 7) is not None
    async with engine.connect() as conn:
        left = (await conn.execute(select(grant_tokens.c.grant_id))).scalars().all()
    assert left == [other.id]
    # The grant is kept, so that what it did can still be told by its name.
    listed = {g.id: g for g in await list_grants_now(engine)}
    assert listed[grant.id].revoked_ms == T + 5
    assert listed[other.id].revoked_ms is None


async def test_revoke_all_ends_every_grant(engine: AsyncEngine, settings: Settings) -> None:
    first, first_token = await _grant(engine)
    _, second_token = await _grant(engine, "Desktop agent", audience="public")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, first.id, T + 1, rotation=rotation) is True
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke_all(conn, T + 2, rotation=rotation) == 1
        assert await revoke_all(conn, T + 3, rotation=rotation) == 0
    assert await _bearer(engine, first_token, "lan", T + 4) is None
    assert await _bearer(engine, second_token, "public", T + 4) is None
    async with engine.connect() as conn:
        assert (await conn.execute(select(grant_tokens))).first() is None
    assert [g.revoked_ms for g in await list_grants_now(engine)] == [T + 1, T + 2]


async def test_grants_are_listed_in_the_order_they_were_made(engine: AsyncEngine) -> None:
    first, _ = await _grant(engine, "First", now_ms=T)
    second, _ = await _grant(engine, "Second", now_ms=T + 1)
    third, _ = await _grant(engine, "Third", now_ms=T + 1)
    assert [g.id for g in await list_grants_now(engine)] == [first.id, second.id, third.id]


async def test_a_token_is_kept_only_as_its_hash(engine: AsyncEngine, settings: Settings) -> None:
    tokens = [(await _grant(engine, f"Agent {n}"))[1] for n in range(3)]
    for token in tokens:
        assert await _bearer(engine, token, "lan", T + 60_000) is not None
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke(conn, 1, T + 60_001, rotation=rotation)
    with closing(sqlite3.connect(settings.database_path)) as conn:
        dump = "\n".join(conn.iterdump())
    assert "pno_" not in dump
    for token in tokens:
        body = token.removeprefix("pno_")
        assert all(body[i : i + 8] not in dump for i in range(len(body) - 7))


async def test_a_scope_this_version_does_not_know_refuses_the_grant(engine: AsyncEngine) -> None:
    grant, token = await _grant(engine)
    async with engine.begin() as conn:
        await conn.execute(
            update(grants).where(grants.c.id == grant.id).values(scopes=["admin", "read"])
        )
    with pytest.raises(ValueError, match="admin"):
        await _bearer(engine, token, "lan", T + 1)


async def _proposal(engine: AsyncEngine, grant_id: int, key: str, status: str = "open") -> int:
    async with engine.begin() as conn:
        made = await conn.execute(
            insert(suggestions)
            .values(
                kind="mcp_settle",
                dedupe_key=key,
                title="t",
                why="w",
                proposal={},
                evidence={},
                status=status,
                created_ms=T,
                grant_id=grant_id,
            )
            .returning(suggestions.c.id)
        )
        return int(made.scalar_one())


async def _statuses(engine: AsyncEngine) -> dict[int, tuple[str, int | None, int]]:
    s = suggestions.c
    async with engine.connect() as conn:
        rows = await conn.execute(select(s.id, s.status, s.decided_ms, s.revision))
        return {row.id: (row.status, row.decided_ms, row.revision) for row in rows}


async def test_revoking_expires_only_the_open_proposals_of_the_grants_it_ends(
    engine: AsyncEngine, settings: Settings
) -> None:
    first, _ = await _grant(engine)
    second, _ = await _grant(engine, "Desktop agent")
    mine = await _proposal(engine, first.id, "a")
    decided = await _proposal(engine, first.id, "b", status="accepted")
    theirs = await _proposal(engine, second.id, "c")
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, first.id, T + 1, rotation=rotation)
    assert await _statuses(engine) == {
        mine: ("expired", T + 1, 1),
        decided: ("accepted", None, 0),
        theirs: ("open", None, 0),
    }
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke_all(conn, T + 2, rotation=rotation)
    assert (await _statuses(engine))[theirs] == ("expired", T + 2, 1)


async def test_lock_live_is_true_only_for_a_live_grant(
    engine: AsyncEngine, settings: Settings
) -> None:
    live, _ = await _grant(engine)
    ended, _ = await _grant(engine, "Ended", expires_ms=T + 1)
    async with engine.begin() as conn:
        assert await lock_live(conn, live.id, T + 2) is True
        assert await lock_live(conn, ended.id, T + 2) is False
        assert await lock_live(conn, 999, T + 2) is False
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        await revoke(conn, live.id, T + 3, rotation=rotation)
    async with engine.begin() as conn:
        assert await lock_live(conn, live.id, T + 4) is False
