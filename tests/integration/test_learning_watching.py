"""Watches suggested from the spot checks the owner answered."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.learning.alone import ASK, manner
from panoptes.learning.watching import KIND, MakeWatch, proposals
from panoptes.store import watches
from panoptes.store.suggestions import NotApplicable, Status, Suggestion
from seed import DAY, Seed

NOW = 1_800_000_000_000


async def checked(seed: Seed, source: int, stream: int, answers: list[str], **values: Any) -> None:
    for n, answer in enumerate(answers):
        issue = await seed.issue(source, stream, f"quiet {n} on {stream}", status="resolved")
        await seed.insert(
            schema.spot_checks,
            week="2027-01-04",
            issue_id=issue,
            created_ms=NOW - 9 * DAY,
            answer=answer,
            answered_ms=values.get("answered_ms", NOW - 2 * DAY),
        )


async def test_two_misses_on_a_service_suggest_watching_it(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    db = await seed.source("db-1")
    replica = await seed.stream(db, "replica")
    backup = await seed.stream(db, "backup")
    await checked(seed, db, replica, ["missed", "right", "missed"])
    await checked(seed, db, backup, ["missed", "right"])
    async with engine.connect() as conn:
        [found] = await proposals(conn, NOW)
    assert found.title == "Watch replica on db-1"
    assert found.why == (
        "In the last 30 days you said 2 of the 3 spot checks drawn from replica on db-1 should "
        "have reached you."
    )
    assert found.proposal == {
        "stream_id": replica,
        "loud": "alert",
        "cadence": "escalate",
        "every_minutes": 120,
    }
    assert (found.source_id, found.stream_id, found.dedupe_key) == (
        db,
        replica,
        f"stream:{replica}",
    )
    # Louder, but how much louder is the owner's to say.
    assert manner(KIND, found.proposal) == ASK


@pytest.mark.parametrize("why", ["old", "watched", "gone"])
async def test_nothing_is_suggested_for_old_answers_a_watched_service_or_a_gone_one(
    engine: AsyncEngine, why: str
) -> None:
    seed = Seed(engine, NOW)
    db = await seed.source("db-1")
    replica = await seed.stream(db, "replica", gone=why == "gone")
    await checked(
        seed,
        db,
        replica,
        ["missed", "missed"],
        answered_ms=NOW - 31 * DAY if why == "old" else NOW - DAY,
    )
    if why == "watched":
        async with engine.begin() as conn:
            await watches.make_on_stream(
                conn, replica, watches.Choice("alert", "once"), NOW, origin="owner"
            )
    async with engine.connect() as conn:
        assert await proposals(conn, NOW) == []


def suggestion(row: int, stream: int) -> Suggestion:
    return Suggestion(
        id=row,
        kind=KIND,
        dedupe_key=f"stream:{stream}",
        title="Watch replica on db-1",
        why="",
        proposal={
            "stream_id": stream,
            "loud": "alert",
            "cadence": "escalate",
            "every_minutes": 120,
        },
        evidence={},
        status=Status.OPEN,
        created_ms=NOW,
        decided_ms=None,
        applied=None,
        revision=1,
        source_id=None,
        stream_id=stream,
        issue_id=None,
        rule_id=None,
    )


async def test_accepting_makes_the_watch_and_undo_removes_it(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    db = await seed.source("db-1")
    replica = await seed.stream(db, "replica")
    row = await seed.suggestion(KIND, f"stream:{replica}")
    applier = MakeWatch()
    async with engine.begin() as conn:
        applied = await applier.apply(conn, suggestion(row, replica), NOW)
        [kept] = await watches.listing(conn)
        assert (kept.scope, kept.stream_id, kept.cadence, kept.every_minutes, kept.origin) == (
            "stream",
            replica,
            "escalate",
            120,
            "suggestion",
        )
        assert kept.reason is None and kept.from_issue_id is None
        await applier.undo(conn, suggestion(row, replica), applied, NOW)
        assert await watches.listing(conn) == []
        with pytest.raises(NotApplicable, match="already been removed"):
            await applier.undo(conn, suggestion(row, replica), applied, NOW)


async def test_accepting_for_a_stream_that_has_gone_says_so(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    db = await seed.source("db-1")
    replica = await seed.stream(db, "replica")
    row = await seed.suggestion(KIND, f"stream:{replica}")
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == replica))
    async with engine.begin() as conn:
        with pytest.raises(NotApplicable, match="no longer there"):
            await MakeWatch().apply(conn, suggestion(row, replica), NOW)
