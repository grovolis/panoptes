"""The record of programs' calls: kept for its age, held to its ceiling on every insert."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db.schema import mcp_audit
from panoptes.store.audit import KEEP_MS, MAX_ROWS, Entry, record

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


async def rows(engine: AsyncEngine) -> list[sa.Row[tuple[object, ...]]]:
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
    (row,) = await rows(engine)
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
    assert [row.at_ms for row in await rows(engine)] == [NOW - KEEP_MS, NOW]


async def test_past_the_ceiling_the_oldest_refusals_go_first(engine: AsyncEngine) -> None:
    # Two old refusals among calls that did something, the record full.
    outcomes = ["ok", "refused", "ok", "refused"] + ["ok"] * (MAX_ROWS - 4)
    await fill(engine, outcomes)
    async with engine.begin() as conn:
        await record(conn, entry("ok"))
    found = await rows(engine)
    assert len(found) == MAX_ROWS
    assert [row.outcome for row in found[:3]] == ["ok", "ok", "refused"]
    async with engine.begin() as conn:
        await record(conn, entry("ok"))
        await record(conn, entry("ok"))
    found = await rows(engine)
    assert len(found) == MAX_ROWS
    # The refusals gone, the oldest call goes next.
    assert "refused" not in [row.outcome for row in found]
    assert found[0].at_ms == NOW - 1_000 + 2


async def test_the_entry_just_kept_is_never_the_one_dropped(engine: AsyncEngine) -> None:
    await fill(engine, ["ok"] * MAX_ROWS)
    async with engine.begin() as conn:
        await record(conn, entry("refused"))
    found = await rows(engine)
    assert len(found) == MAX_ROWS
    assert found[-1].outcome == "refused"
    assert found[0].at_ms == NOW - 1_000 + 1
