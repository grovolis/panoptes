"""When the owner last looked at the Issues page, kept so that a return can say what changed."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner
from panoptes.db.schema import account
from panoptes.store.looked import LOOK_GAP_MS, record_look
from seed import MIN, H

T = 1_800_000_000_000


@pytest.fixture(autouse=True)
def _owner(account: Owner) -> None:
    """Every test here needs the one account row."""


async def look(engine: AsyncEngine, at_ms: int) -> int | None:
    async with engine.begin() as conn:
        return await record_look(conn, at_ms)


async def stored(engine: AsyncEngine) -> tuple[int | None, int | None]:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                select(account.c.issues_looked_ms, account.c.issues_looked_before_ms)
            )
        ).one()
    return row[0], row[1]


def test_the_gap_is_half_an_hour() -> None:
    assert LOOK_GAP_MS == 30 * MIN


async def test_the_first_look_has_no_since(engine: AsyncEngine) -> None:
    assert await look(engine, T) is None
    assert await stored(engine) == (T, None)


async def test_a_look_after_the_gap_starts_a_visit(engine: AsyncEngine) -> None:
    assert await look(engine, T) is None
    assert await look(engine, T + 31 * MIN) == T
    assert await stored(engine) == (T + 31 * MIN, T)


async def test_a_look_within_the_gap_keeps_since(engine: AsyncEngine) -> None:
    await look(engine, T)
    assert await look(engine, T + 31 * MIN) == T
    assert await look(engine, T + 40 * MIN) == T
    assert await stored(engine) == (T + 40 * MIN, T)


async def test_the_gap_itself_is_still_the_same_visit(engine: AsyncEngine) -> None:
    await look(engine, T)
    assert await look(engine, T + LOOK_GAP_MS) is None
    assert await look(engine, T + LOOK_GAP_MS + LOOK_GAP_MS + 1) == T + LOOK_GAP_MS


async def test_a_clock_set_back_never_moves_the_look(engine: AsyncEngine) -> None:
    await look(engine, T)
    assert await look(engine, T - H) is None
    assert await stored(engine) == (T, None)


async def test_a_clock_set_back_keeps_the_earlier_since(engine: AsyncEngine) -> None:
    await look(engine, T)
    await look(engine, T + 2 * H)
    assert await look(engine, T + H) == T
    assert await stored(engine) == (T + 2 * H, T)


async def test_the_answer_is_never_later_than_now(engine: AsyncEngine) -> None:
    await look(engine, T)
    await look(engine, T + 2 * H)
    assert await look(engine, T - H) == T - H
    assert await stored(engine) == (T + 2 * H, T)
