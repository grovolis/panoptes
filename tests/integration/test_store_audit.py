"""The record of programs' calls: kept for its age, held to its ceiling on every insert."""

import asyncio
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db.schema import mcp_audit
from panoptes.store.audit import KEEP_MS, KEEP_REFUSALS, MAX_ROWS, Entry, record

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


async def test_past_the_ceiling_reads_go_first_then_other_calls_then_old_refusals(
    engine: AsyncEngine,
) -> None:
    rows = (
        [("note_issue", "ok")] * 2
        + [("overview", "refused")] * (KEEP_REFUSALS + 3)
        + [("overview", "ok")] * 2
    )
    rows += [("note_issue", "ok")] * (MAX_ROWS - len(rows))
    await fill_rows(engine, rows)

    async def insert_ok(times: int) -> None:
        async with engine.begin() as conn:
            for _ in range(times):
                await record(conn, entry("ok", tool="note_issue"), reads=READS)

    def counted(found: list[Any]) -> tuple[int, int, int]:
        return (
            sum(r.tool == "overview" and r.outcome == "ok" for r in found),
            sum(r.outcome == "refused" for r in found),
            len(found),
        )

    await insert_ok(2)
    # The two calls of a read went first.
    assert counted(await rows_of(engine)) == (0, KEEP_REFUSALS + 3, MAX_ROWS)
    await insert_ok(3)
    found = await rows_of(engine)
    # Then the oldest other calls, before any refusal, however old.
    assert counted(found) == (0, KEEP_REFUSALS + 3, MAX_ROWS)
    assert [r.at_ms for r in found[:2]] == [NOW - 100_000 + 2, NOW - 100_000 + 3]


async def test_a_record_of_refusals_loses_the_oldest_beyond_the_newest_kept(
    engine: AsyncEngine,
) -> None:
    await fill_rows(engine, [("get", "refused")] * MAX_ROWS)
    async with engine.begin() as conn:
        await record(conn, entry("ok", tool="get"), reads=READS)
    found = await rows_of(engine)
    assert len(found) == MAX_ROWS
    assert found[0].at_ms == NOW - 100_000 + 1
    assert found[-1].outcome == "ok"


async def test_the_newest_refusals_survive_any_number_of_calls(engine: AsyncEngine) -> None:
    await fill_rows(engine, [("get", "ok")] * (MAX_ROWS - 5) + [("get", "invalid")] * 5)
    async with engine.begin() as conn:
        for _ in range(2 * MAX_ROWS // 10):
            await record(conn, entry("ok", tool="get"), reads=frozenset({"get"}))
    found = await rows_of(engine)
    assert len(found) == MAX_ROWS
    assert sum(r.outcome == "invalid" for r in found) == 5


async def test_the_ceiling_holds_under_concurrent_inserts(engine: AsyncEngine) -> None:
    await fill_rows(engine, [("get", "ok")] * MAX_ROWS)

    async def one(n: int) -> None:
        async with engine.begin() as conn:
            await record(conn, entry("refused" if n % 2 else "ok"), reads=READS)

    await asyncio.gather(*(one(n) for n in range(20)))
    found = await rows_of(engine)
    assert len(found) == MAX_ROWS
    assert sum(r.outcome == "refused" for r in found) == 10


async def test_the_entry_just_kept_is_never_the_one_dropped(engine: AsyncEngine) -> None:
    await fill(engine, ["ok"] * MAX_ROWS)
    async with engine.begin() as conn:
        await record(conn, entry("refused"))
    found = await rows_of(engine)
    assert len(found) == MAX_ROWS
    assert found[-1].outcome == "refused"
    assert found[0].at_ms == NOW - 1_000 + 1
