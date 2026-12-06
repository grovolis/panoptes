"""The record of programs' calls: kept for its age, held to its ceiling on every insert."""

import asyncio

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.db.schema import mcp_audit
from panoptes.store import audit
from panoptes.store.audit import KEEP_MS, MAX_REFUSALS, MAX_ROWS, Entry, record

NOW = 1_800_000_000_000


def entry(outcome: str = "ok", at_ms: int = NOW, **values: object) -> Entry:
    row: dict[str, object] = {
        "grant_id": None,
        "tool": "overview",
        "target": None,
        "result_bytes": 120,
        "outcome": outcome,
        "error_code": None if outcome == "ok" else "scope",
        "at_ms": at_ms,
    }
    return Entry(**(row | values))  # type: ignore[arg-type]


async def rows_of(engine: AsyncEngine) -> list[sa.Row[tuple[object, ...]]]:
    async with engine.connect() as conn:
        found = await conn.execute(sa.select(mcp_audit).order_by(mcp_audit.c.id))
        return list(found)


async def fill(engine: AsyncEngine, outcomes: list[str]) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(mcp_audit),
            [
                {"tool": "overview", "outcome": outcome, "at_ms": NOW - 1_000 + i}
                for i, outcome in enumerate(outcomes)
            ],
        )


async def test_an_entry_is_kept_as_given(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await record(conn, entry(target="issue:42", result_bytes=900))
    (row,) = await rows_of(engine)
    assert (row.tool, row.target, row.result_bytes, row.outcome, row.error_code, row.at_ms) == (
        "overview",
        "issue:42",
        900,
        "ok",
        None,
        NOW,
    )


async def test_entries_past_their_age_go_on_the_next_insert(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await record(conn, entry(at_ms=NOW - KEEP_MS - 1))
        await record(conn, entry(at_ms=NOW - KEEP_MS))
        await record(conn, entry())
    assert [row.at_ms for row in await rows_of(engine)] == [NOW - KEEP_MS, NOW]


READS = frozenset({"overview"})


async def fill_rows(engine: AsyncEngine, rows: list[tuple[str, str]]) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(mcp_audit),
            [
                {"tool": tool, "outcome": outcome, "at_ms": NOW - 100_000 + i}
                for i, (tool, outcome) in enumerate(rows)
            ],
        )


async def test_a_flood_of_refusals_never_removes_a_call(engine: AsyncEngine) -> None:
    await fill_rows(
        engine, [("note_issue", "ok"), ("overview", "ok")] * 10 + [("get", "refused")] * 990
    )
    async with engine.begin() as conn:
        for n in range(3 * MAX_REFUSALS):
            code = "busy" if n % 3 == 0 else "scope"
            await record(conn, entry("refused", tool="get", error_code=code), reads=READS)
    found = await rows_of(engine)
    assert sum(r.outcome == "ok" for r in found) == 20
    assert sum(r.outcome != "ok" for r in found) == MAX_REFUSALS


async def test_refusals_lose_their_oldest_busy_rows_first(engine: AsyncEngine) -> None:
    await fill_rows(engine, [("mcp", "refused")] * 2 + [("get", "invalid")] * (MAX_REFUSALS - 2))
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(mcp_audit).where(mcp_audit.c.tool == "mcp").values(error_code="busy")
        )
        await record(conn, entry("refused", tool="get", error_code="scope"), reads=READS)
    found = await rows_of(engine)
    assert len(found) == MAX_REFUSALS
    assert [r.tool for r in found].count("mcp") == 1


async def test_a_flood_of_calls_never_removes_a_recent_refusal(engine: AsyncEngine) -> None:
    await fill_rows(engine, [("get", "refused")] * 50 + [("overview", "ok")] * (MAX_ROWS - 50))
    async with engine.begin() as conn:
        for _ in range(2_000):
            await record(conn, entry("ok", tool="overview"), reads=READS)
    found = await rows_of(engine)
    assert sum(r.outcome == "refused" for r in found) == 50
    assert sum(r.outcome == "ok" for r in found) == MAX_ROWS - MAX_REFUSALS


async def test_calls_lose_reads_first(engine: AsyncEngine) -> None:
    acts = MAX_ROWS - MAX_REFUSALS - 100
    await fill_rows(engine, [("note_issue", "ok")] * acts + [("overview", "ok")] * 100)
    async with engine.begin() as conn:
        for _ in range(100):
            await record(conn, entry("ok", tool="note_issue"), reads=READS)
    found = await rows_of(engine)
    assert sum(r.tool == "overview" for r in found) == 0
    assert len(found) == MAX_ROWS - MAX_REFUSALS


async def test_a_connectors_hourly_renewals_go_before_its_sign_ins_and_revocations(
    engine: AsyncEngine,
) -> None:
    # With the record's own list: a refresh says least, as a read does; a sign-in, a revocation
    # and a read of logs say what a program was let do, and are kept as long as its acts.
    assert {"oauth/refresh", "overview", "get"} <= audit.READS
    assert not {"oauth/token", "revoke", "read_logs", "note_issue"} & audit.READS
    kept = MAX_ROWS - MAX_REFUSALS - 100
    await fill_rows(engine, [("oauth/token", "ok")] * kept + [("oauth/refresh", "ok")] * 100)
    async with engine.begin() as conn:
        for _ in range(50):
            await record(conn, entry("ok", tool="revoke"), reads=audit.READS)
        for _ in range(50):
            await record(conn, entry("ok", tool="oauth/token"), reads=audit.READS)
    found = await rows_of(engine)
    assert sum(r.tool == "oauth/refresh" for r in found) == 0
    assert sum(r.tool == "oauth/token" for r in found) == kept + 50
    assert sum(r.tool == "revoke" for r in found) == 50


async def test_the_entry_just_kept_is_never_the_one_dropped(engine: AsyncEngine) -> None:
    await fill_rows(engine, [("get", "refused")] * MAX_REFUSALS)
    async with engine.begin() as conn:
        await record(conn, entry("refused"), reads=READS)
    found = await rows_of(engine)
    assert len(found) == MAX_REFUSALS
    assert found[-1].at_ms == NOW
    assert found[0].at_ms == NOW - 100_000 + 1


async def test_the_ceiling_holds_under_concurrent_inserts(engine: AsyncEngine) -> None:
    await fill_rows(
        engine, [("get", "ok")] * (MAX_ROWS - MAX_REFUSALS) + [("get", "refused")] * MAX_REFUSALS
    )

    async def one(n: int) -> None:
        async with engine.begin() as conn:
            await record(conn, entry("refused" if n % 2 else "ok"), reads=READS)

    await asyncio.gather(*(one(n) for n in range(20)))
    found = await rows_of(engine)
    assert len(found) == MAX_ROWS
    assert sum(r.outcome != "ok" for r in found) == MAX_REFUSALS


async def test_a_grant_flooding_refusals_loses_its_own_and_spares_another_s(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        for grant in (1, 2):
            await conn.execute(
                sa.insert(schema.grants).values(
                    id=grant,
                    kind="token",
                    name=f"grant {grant}",
                    scopes="read",
                    privacy="standard",
                    audience="lan",
                    created_ms=NOW,
                    expires_ms=NOW + 1,
                )
            )
        # The other grant's refusals are the oldest, and some of them are busy.
        for n in range(10):
            await record(
                conn,
                entry("refused", grant_id=2, at_ms=NOW - 1_000 + n, error_code="busy"),
                reads=READS,
            )
        for _ in range(2_000):
            await record(conn, entry("refused", grant_id=1), reads=READS)
    found = await rows_of(engine)
    assert sum(r.grant_id == 2 for r in found) == 10
    assert len(found) == MAX_REFUSALS
