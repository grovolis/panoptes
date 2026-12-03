"""Noticing a stream's upgrades and judging which log patterns came or went in the day after."""

from collections.abc import Collection
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.learning.upgrades import (
    SINCE,
    Chain,
    advance,
    changed_words,
    judge,
    read_markers,
    retained,
    ripe_chains,
)
from panoptes.learning.upgrades_request import MAX_PATTERNS
from panoptes.store.settings import set_pipeline_settings
from seed import DAY, MIN, H, Seed


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def read(
    engine: AsyncEngine, stream: int, now: int, *, days: int = 10, unread: Collection[int] = ()
) -> None:
    """Every hour of the last `days` days read whole, but for `unread`."""
    rows = [
        {"stream_id": stream, "hour_ms": hour}
        for hour in range(now // H * H - days * DAY, now, H)
        if hour not in unread
    ]
    async with engine.begin() as conn:
        await conn.execute(sa.insert(schema.stream_read_hours), rows)


async def watched(seed: Seed, now: int, name: str = "app", **values: Any) -> tuple[int, int]:
    """A source and a stream watched for ten days and read whole throughout."""
    source = await seed.source(name=f"host-{name}")
    stream = await seed.stream(source, name, **({"first_seen_ms": now - 10 * DAY} | values))
    await read(seed.engine, stream, now)
    return source, stream


async def change(
    seed: Seed, stream: int, at_ms: int, kind: str = "image_changed", **detail: Any
) -> int:
    return await seed.insert(
        schema.stream_changes, stream_id=stream, at_ms=at_ms, kind=kind, detail=detail
    )


async def pattern(
    seed: Seed,
    source: int,
    stream: int,
    title: str,
    first_seen_ms: int,
    hours: Collection[int] = (),
    count: int = 2,
    **values: Any,
) -> int:
    """A log issue of the stream first seen at `first_seen_ms` and seen in the hours named."""
    issue = await seed.issue(
        source,
        stream,
        title,
        first_seen_ms=first_seen_ms,
        episode_started_ms=first_seen_ms,
        **values,
    )
    if hours:
        async with seed.engine.begin() as conn:
            await conn.execute(
                sa.insert(schema.issue_hours),
                [{"issue_id": issue, "hour_ms": hour, "count": count} for hour in hours],
            )
    return issue


async def chains(
    engine: AsyncEngine, now: int, markers: dict[int, int] | None = None
) -> list[Chain]:
    async with engine.connect() as conn:
        return await ripe_chains(conn, markers or {}, now)


async def judged_one(engine: AsyncEngine, now: int) -> Any:
    found = await chains(engine, now)
    assert len(found) == 1
    async with engine.connect() as conn:
        return await judge(conn, found[0], now)


async def test_a_pattern_first_seen_after_an_upgrade_is_new(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    changed = await change(seed, stream, at)
    issue = await pattern(seed, source, stream, "handshake failed", at + 3 * H, [at + 3 * H])

    judged = await judged_one(seed.engine, now)

    assert judged.chain.change_ids == (changed,)
    assert judged.chain.source_id == source
    assert judged.verdict == "changed"
    assert judged.new_total == 1
    assert judged.gone_total == 0
    assert [(p.issue_id, p.title, p.weight) for p in judged.new] == [(issue, "handshake failed", 2)]
    assert judged.gone == ()


async def test_an_upgrade_under_a_day_old_is_not_ripe(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 23 * H)

    assert await chains(seed.engine, now) == []


async def test_created_and_checkpoint_resets_are_not_upgrades(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 30 * H, "created")
    await change(seed, stream, now - 30 * H, "checkpoint_reset")

    assert await chains(seed.engine, now) == []


async def test_hard_rules_and_observations_do_not_count(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    await pattern(seed, source, stream, "out of memory", at + H, [at + H], hard_rule=True)
    await seed.observation(source, stream, "restarts", first_seen_ms=at + H)

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "unchanged"
    assert (judged.new_total, judged.gone_total) == (0, 0)


async def test_a_muted_pattern_still_counts(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    await pattern(seed, source, stream, "slow query", at + H, [at + H], status="muted")

    assert (await judged_one(seed.engine, now)).new_total == 1


async def test_back_to_back_upgrades_make_one_chain(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    one = await change(seed, stream, now - 40 * H)
    two = await change(seed, stream, now - 26 * H)
    await pattern(seed, source, stream, "between the two", now - 35 * H, [now - 35 * H])

    judged = await judged_one(seed.engine, now)

    assert judged.chain.change_ids == (one, two)
    assert (judged.chain.first_ms, judged.chain.last_ms) == (now - 40 * H, now - 26 * H)
    assert judged.verdict == "changed"
    assert judged.new_total == 1


async def test_upgrades_a_day_or_more_apart_are_two_chains(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    one = await change(seed, stream, now - 60 * H)
    two = await change(seed, stream, now - 30 * H)

    found = await chains(seed.engine, now)

    assert [c.change_ids for c in found] == [(one,), (two,)]


async def test_a_later_upgrade_keeps_the_chain_from_ripening(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 30 * H)
    await change(seed, stream, now - 20 * H)

    assert await chains(seed.engine, now) == []


async def test_chains_come_oldest_first(seed: Seed, now: int) -> None:
    _, later = await watched(seed, now, "later")
    _, earlier = await watched(seed, now, "earlier")
    await change(seed, later, now - 30 * H)
    await change(seed, earlier, now - 50 * H)

    assert [c.stream_id for c in await chains(seed.engine, now)] == [earlier, later]


def before(at: int, days: Collection[int]) -> list[int]:
    """An hour in each of the 24 h steps back from `at` named, 0 being the day just before."""
    return [at - d * DAY - 2 * H for d in days]


async def test_a_pattern_seen_on_three_days_before_and_not_after_is_gone(
    seed: Seed, now: int
) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    issue = await pattern(
        seed, source, stream, "legacy warning", now - 9 * DAY, before(at, [0, 2, 5])
    )

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "changed"
    assert (judged.new_total, judged.gone_total) == (0, 1)
    assert [(p.issue_id, p.weight) for p in judged.gone] == [(issue, 3)]


async def test_a_pattern_seen_on_two_days_before_is_not_gone(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    # Two hours of one day count once.
    hours = [*before(at, [0, 3]), at - 3 * DAY - 5 * H]
    await pattern(seed, source, stream, "legacy warning", now - 9 * DAY, hours)

    assert (await judged_one(seed.engine, now)).verdict == "unchanged"


async def test_a_pattern_seen_once_after_is_not_gone(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    hours = [*before(at, [0, 1, 2]), at + 20 * H]
    await pattern(seed, source, stream, "legacy warning", now - 9 * DAY, hours)

    assert (await judged_one(seed.engine, now)).verdict == "unchanged"


async def test_a_pattern_back_after_a_quiet_spell_is_not_new(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    await pattern(seed, source, stream, "old friend", now - 9 * DAY, [now - 9 * DAY, at + 2 * H])

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "unchanged"
    assert judged.new_total == 0


async def test_a_pattern_logged_before_the_upgrade_is_not_new(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    # Its lines were read, and it became an issue, only in a pass after the change.
    await pattern(seed, source, stream, "backlog", at + H, [at - 5 * H, at + H])

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "unchanged"
    assert judged.new_total == 0


async def test_the_hour_holding_an_upgrade_off_the_hour_counts_as_after(
    seed: Seed, now: int
) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H + 10 * MIN
    held = at // H * H
    await change(seed, stream, at)
    # Seen on three days before, and in the hour the change fell in, which may have been after it.
    await pattern(seed, source, stream, "maybe gone", now - 9 * DAY, [*before(at, [1, 2, 3]), held])
    # Its first lines share the hour of the change, and are counted.
    await pattern(seed, source, stream, "right after", at + 5 * MIN, [held, held + H], count=2)
    # A line in the hour before the one holding the change came before it.
    await pattern(seed, source, stream, "just before", at + 5 * MIN, [held - H, held])

    judged = await judged_one(seed.engine, now)

    assert judged.gone_total == 0
    assert [(p.title, p.weight) for p in judged.new] == [("right after", 4)]


async def no_history_after(seed: Seed, now: int, **values: Any) -> tuple[int, int]:
    source = await seed.source()
    stream = await seed.stream(source, "app", **({"first_seen_ms": now - 10 * DAY} | values))
    return source, stream


async def test_too_few_hours_read_after_is_no_history(seed: Seed, now: int) -> None:
    source, stream = await no_history_after(seed, now)
    at = now - 25 * H
    await read(seed.engine, stream, now, unread=[at + h * H for h in range(6)])
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + 10 * H, [at + 10 * H])

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "no_history"
    assert (judged.new, judged.gone, judged.new_total, judged.gone_total) == ((), (), 0, 0)


async def test_too_few_hours_read_the_week_before_is_no_history(seed: Seed, now: int) -> None:
    source, stream = await no_history_after(seed, now)
    at = now - 25 * H
    # 34 of the week's 168 hours is just over a fifth.
    await read(seed.engine, stream, now, unread=[at - (h + 1) * H for h in range(34)])
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + 10 * H, [at + 10 * H])

    assert (await judged_one(seed.engine, now)).verdict == "no_history"


async def test_a_week_just_read_enough_is_judged(seed: Seed, now: int) -> None:
    source, stream = await no_history_after(seed, now)
    at = now - 25 * H
    await read(seed.engine, stream, now, unread=[at - (h + 1) * H for h in range(33)])
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + 10 * H, [at + 10 * H])

    assert (await judged_one(seed.engine, now)).verdict == "changed"


async def test_a_stream_first_seen_under_a_week_before_is_no_history(seed: Seed, now: int) -> None:
    source, stream = await no_history_after(seed, now, first_seen_ms=now - 25 * H - 5 * DAY)
    at = now - 25 * H
    await read(seed.engine, stream, now)
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + 10 * H, [at + 10 * H])

    assert (await judged_one(seed.engine, now)).verdict == "no_history"


async def test_an_upgrade_judged_too_late_has_lapsed(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now, first_seen_ms=now - 20 * DAY)
    await read(seed.engine, stream, now - 10 * DAY, days=10)
    at = now - 4 * DAY
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + H, [at + H])

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "lapsed"
    assert (judged.new, judged.new_total) == ((), 0)


@pytest.mark.parametrize(
    "values",
    [{"ignored": True}, {"pin": "ignore", "pin_origin": "owner"}, {"gone": True}],
    ids=["ignored", "pinned", "gone"],
)
async def test_a_stream_gone_or_ignored_is_closed(
    seed: Seed, now: int, values: dict[str, Any]
) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H
    await change(seed, stream, at)
    await pattern(seed, source, stream, "handshake failed", at + H, [at + H])
    await seed.update(schema.streams, stream, **values)

    judged = await judged_one(seed.engine, now)

    assert judged.verdict == "closed"
    assert judged.new == ()


async def test_a_stream_ignored_whole_by_a_rule_is_closed(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 25 * H)
    await seed.insert(
        schema.ignore_rules,
        kind="stream",
        stream_id=stream,
        value="",
        created_ms=now - DAY,
    )

    assert (await judged_one(seed.engine, now)).verdict == "closed"


async def test_an_update_names_its_versions(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 25 * H, "updated", **{"from": "2026.11.1", "to": "2026.12.0"})

    assert [c.versions for c in await chains(seed.engine, now)] == [("2026.11.1", "2026.12.0")]


async def test_an_image_change_names_no_versions(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    await change(seed, stream, now - 25 * H)

    assert [c.versions for c in await chains(seed.engine, now)] == [None]


async def test_a_change_at_or_below_the_marker_is_not_ripe_again(seed: Seed, now: int) -> None:
    _, stream = await watched(seed, now)
    one = await change(seed, stream, now - 60 * H)
    two = await change(seed, stream, now - 30 * H)

    assert [c.change_ids for c in await chains(seed.engine, now, {stream: one})] == [(two,)]
    assert await chains(seed.engine, now, {stream: two}) == []


async def test_advance_keeps_the_highest_and_drops_deleted_streams(seed: Seed, now: int) -> None:
    _, kept = await watched(seed, now, "kept")
    _, deleted = await watched(seed, now, "deleted")
    async with seed.engine.begin() as conn:
        await advance(conn, {kept: 7, deleted: 3})
        await advance(conn, {kept: 5})
        assert await read_markers(conn) == {kept: 7, deleted: 3}
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == deleted))
        await advance(conn, {kept: 9})
        assert await read_markers(conn) == {kept: 9}


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '{"x": 1, "2": "three", "3": true}'])
async def test_a_marker_that_cannot_be_read_is_none(seed: Seed, raw: str) -> None:
    async with seed.engine.begin() as conn:
        await conn.exec_driver_sql("INSERT INTO settings (key, value) VALUES (?, ?)", (SINCE, raw))
        assert await read_markers(conn) == {}


async def test_retained_needs_two_weeks_of_runs_and_resolved_issues(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 14, "keep_resolved_days": 14})
        assert await retained(conn)
        await set_pipeline_settings(conn, {"keep_runs_days": 13})
        assert not await retained(conn)
        await set_pipeline_settings(conn, {"keep_runs_days": 14, "keep_resolved_days": 13})
        assert not await retained(conn)


def test_changed_words() -> None:
    assert changed_words(1, 0) == "1 new log pattern"
    assert changed_words(2, 0) == "2 new log patterns"
    assert changed_words(0, 1) == "1 log pattern gone"
    assert changed_words(0, 4) == "4 log patterns gone"
    assert changed_words(1, 3) == "1 new log pattern and 3 gone"
    assert changed_words(2, 1) == "2 new log patterns and 1 gone"


async def test_new_patterns_are_heaviest_first_and_counted_in_full(seed: Seed, now: int) -> None:
    source, stream = await watched(seed, now)
    at = now - 25 * H + 10 * MIN
    await change(seed, stream, at)
    await pattern(seed, source, stream, "light", at + H, [now - 20 * H], count=1)
    await pattern(seed, source, stream, "heavy", at + H, [now - 20 * H, now - 19 * H])
    # Seen again after the window, which is not counted.
    await pattern(seed, source, stream, "later", at + 2 * H, [now - 18 * H, now], count=3)
    for n in range(MAX_PATTERNS):
        await pattern(seed, source, stream, f"rare {n}", at + 3 * H, [now - 17 * H], count=1)

    judged = await judged_one(seed.engine, now)

    assert [(p.title, p.weight) for p in judged.new[:3]] == [
        ("heavy", 4),
        ("later", 3),
        ("light", 1),
    ]
    assert len(judged.new) == MAX_PATTERNS
    assert judged.new_total == MAX_PATTERNS + 3
