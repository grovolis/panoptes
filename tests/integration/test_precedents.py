"""An issue's earlier times: what happened each time it appeared before, read from its events."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store.precedents import Episode, Times, read_times, summed
from panoptes.triage.request import Before
from seed import DAY, MIN, H, Seed


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


@pytest.fixture
async def issue(seed: Seed, now: int) -> int:
    source = await seed.source("nas")
    stream = await seed.stream(source, "app")
    return await seed.issue(source, stream, "cache pruned", first_seen_ms=now - 30 * DAY)


async def event(seed: Seed, issue_id: int, kind: str, at_ms: int, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


async def time(seed: Seed, issue_id: int, began_ms: int, *did: str, lasted_ms: int = 4 * H) -> None:
    """One earlier time: it came back at `began_ms`, `did` happened an hour in, and the pipeline
    resolved it `lasted_ms` later."""
    await event(seed, issue_id, "returned", began_ms)
    for kind in did:
        detail = {} if kind == "alert_sent" else {"by": "owner"}
        await event(seed, issue_id, kind, began_ms + H, **detail)
    await event(seed, issue_id, "resolved", began_ms + lasted_ms)


async def times(engine: AsyncEngine, issue_id: int, now_ms: int = 0) -> Times | None:
    async with engine.connect() as conn:
        return (await read_times(conn, [issue_id], now_ms)).get(issue_id)


async def of(engine: AsyncEngine, issue_id: int) -> list[Episode]:
    found = await times(engine, issue_id)
    return [] if found is None else found.earlier


async def test_an_issue_seen_once_has_no_earlier_time(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "created", now - 30 * DAY)
    await event(seed, issue, "alert_sent", now - 30 * DAY + H)
    assert await of(engine, issue) == []
    async with engine.connect() as conn:
        assert await read_times(conn, [issue], now) == {}
        assert await read_times(conn, [], now) == {}


async def test_a_time_that_ended_and_came_back_is_an_earlier_time(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    start = now - 30 * DAY
    await event(seed, issue, "created", start)
    await event(seed, issue, "alert_sent", start + H)
    await event(seed, issue, "muted", start + 2 * H, by="owner")
    await event(seed, issue, "resolved", start + 5 * H)
    await event(seed, issue, "returned", now - DAY)
    assert await of(engine, issue) == [
        Episode(
            began_ms=start,
            ended_ms=start + 5 * H,
            alerted=True,
            muted=True,
            ignored=False,
            by_owner=False,
        )
    ]


async def test_the_time_going_on_now_is_not_an_earlier_one(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 20 * DAY)
    await time(seed, issue, now - 10 * DAY, "alert_sent")
    await event(seed, issue, "returned", now - H)
    await event(seed, issue, "alert_sent", now - 30 * MIN)
    await event(seed, issue, "muted", now - 20 * MIN, by="owner")
    found = await of(engine, issue)
    assert [(e.began_ms, e.alerted, e.muted) for e in found] == [
        (now - 30 * DAY, False, False),
        (now - 10 * DAY, True, False),
    ]


async def test_a_time_that_has_ended_but_not_come_back_is_the_latest_not_an_earlier_one(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 20 * DAY)
    await time(seed, issue, now - 10 * DAY, "alert_sent")
    assert len(await of(engine, issue)) == 1


async def test_each_time_keeps_only_what_happened_in_it(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 29 * DAY)
    await time(seed, issue, now - 20 * DAY, "alert_sent", "muted")
    await time(seed, issue, now - 10 * DAY)
    await event(seed, issue, "returned", now - H)
    found = await of(engine, issue)
    assert [(e.alerted, e.muted) for e in found] == [(False, False), (True, True), (False, False)]


async def test_the_owners_resolve_is_told_from_the_pipelines(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 29 * DAY, by="owner")
    await event(seed, issue, "returned", now - 20 * DAY)
    await event(seed, issue, "resolved", now - 19 * DAY, by="quiet_hours")
    await event(seed, issue, "returned", now - H)
    assert [e.by_owner for e in await of(engine, issue)] == [True, False]


async def test_a_resolve_the_owner_reopened_did_not_end_the_time(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    start = now - 30 * DAY
    await event(seed, issue, "resolved", start + H, by="owner")
    await event(seed, issue, "reopened", start + 2 * H, by="owner")
    await event(seed, issue, "resolved", start + 9 * H)
    await event(seed, issue, "returned", now - H)
    [found] = await of(engine, issue)
    assert (found.began_ms, found.ended_ms, found.by_owner) == (start, start + 9 * H, False)


async def test_an_ignore_ends_a_time_as_the_owners_doing(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    start = now - 30 * DAY
    await event(seed, issue, "ignored", start + H, by="owner")
    await event(seed, issue, "returned", now - H)
    [found] = await of(engine, issue)
    assert (found.ignored, found.ended_ms, found.by_owner) == (True, start + H, False)


async def test_an_assistants_events_never_count(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    start = now - 30 * DAY
    await event(seed, issue, "acknowledged", start + H, by="assistant", grant=1, name="a")
    await event(seed, issue, "muted", start + H, by="assistant")
    await event(seed, issue, "resolved", start + 2 * H)
    await event(seed, issue, "returned", now - H)
    [found] = await of(engine, issue)
    assert (found.muted, found.by_owner) == (False, False)


async def test_a_mute_from_before_events_said_who_acted_is_the_owners(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "muted", now - 29 * DAY)
    await event(seed, issue, "resolved", now - 28 * DAY)
    await event(seed, issue, "returned", now - H)
    assert [e.muted for e in await of(engine, issue)] == [True]


async def test_a_return_with_no_end_before_it_begins_no_new_time(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "returned", now - 20 * DAY)
    await event(seed, issue, "resolved", now - 19 * DAY)
    await event(seed, issue, "returned", now - H)
    [found] = await of(engine, issue)
    assert (found.began_ms, found.ended_ms) == (now - 30 * DAY, now - 19 * DAY)


async def test_each_issue_has_its_own_times(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    source = await seed.source("other")
    second = await seed.issue(source, None, "elsewhere", first_seen_ms=now - 5 * DAY)
    third = await seed.issue(source, None, "once", first_seen_ms=now - 5 * DAY)
    await event(seed, issue, "resolved", now - 29 * DAY)
    await event(seed, issue, "returned", now - H)
    await event(seed, second, "resolved", now - 4 * DAY, by="owner")
    await event(seed, second, "returned", now - 3 * DAY)
    await event(seed, second, "resolved", now - 2 * DAY)
    await event(seed, second, "returned", now - H)
    async with engine.connect() as conn:
        found = await read_times(conn, [issue, second, third], now)
    assert {issue_id: len(one.earlier) for issue_id, one in found.items()} == {
        issue: 1,
        second: 2,
    }


async def test_this_time_is_measured_to_now_while_it_goes_on(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 20 * DAY)
    await event(seed, issue, "returned", now - 14 * H)
    await event(seed, issue, "alert_sent", now - 13 * H)
    found = await times(engine, issue, now)
    assert found is not None
    assert found.this_time_minutes == 14 * 60


async def test_this_time_is_measured_to_its_end_once_it_has_ended(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "resolved", now - 20 * DAY)
    await event(seed, issue, "returned", now - 14 * H)
    await event(seed, issue, "resolved", now - 12 * H)
    found = await times(engine, issue, now)
    assert found is not None
    assert found.this_time_minutes == 2 * 60


def episode(began_ms: int = 0, minutes: int = 60, **flags: bool) -> Episode:
    return Episode(
        began_ms=began_ms,
        ended_ms=began_ms + minutes * MIN,
        alerted=flags.get("alerted", False),
        muted=flags.get("muted", False),
        ignored=flags.get("ignored", False),
        by_owner=flags.get("by_owner", False),
    )


def test_the_sum_counts_the_times_each_thing_happened() -> None:
    found = summed(
        Times(
            [
                episode(alerted=True, muted=True),
                episode(alerted=True, muted=True),
                episode(alerted=True, by_owner=True),
                episode(ignored=True),
            ],
            this_time_minutes=25,
        )
    )
    assert found == Before(
        episodes=4,
        alerted=3,
        muted=2,
        ignored=1,
        resolved_by_owner=1,
        cleared_alone=2,
        usual_minutes=60,
        this_time_minutes=25,
    )


def test_a_time_the_owner_ignored_neither_cleared_alone_nor_was_resolved_by_them() -> None:
    found = summed(Times([episode(ignored=True)], 0))
    assert (found.resolved_by_owner, found.cleared_alone) == (0, 0)


@pytest.mark.parametrize(
    ("minutes", "usual"),
    [([10], 10), ([10, 400], 10), ([10, 30, 400], 30), ([400, 10, 30, 20], 20), ([0], 0)],
)
def test_the_usual_length_is_the_median_and_the_lower_of_a_middle_pair(
    minutes: list[int], usual: int
) -> None:
    assert summed(Times([episode(minutes=m) for m in minutes], 0)).usual_minutes == usual


@pytest.mark.parametrize(
    ("why", "muted"), [("will_fix", False), ("not_mine", False), ("noise", True)]
)
async def test_a_time_the_owner_muted_to_deal_with_it_is_not_one_they_muted_as_noise(
    engine: AsyncEngine, seed: Seed, issue: int, now: int, why: str, muted: bool
) -> None:
    await event(seed, issue, "muted", now - 29 * DAY, by="owner", why=why)
    await event(seed, issue, "resolved", now - 28 * DAY)
    await event(seed, issue, "returned", now - H)
    assert [e.muted for e in await of(engine, issue)] == [muted]


async def test_a_plain_mute_in_the_same_time_still_counts(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    await event(seed, issue, "muted", now - 29 * DAY, by="owner")
    await event(seed, issue, "muted", now - 29 * DAY + H, by="owner", why="will_fix")
    await event(seed, issue, "resolved", now - 28 * DAY)
    await event(seed, issue, "returned", now - H)
    assert [e.muted for e in await of(engine, issue)] == [True]


async def test_what_the_owner_said_of_the_earlier_times_is_counted(
    engine: AsyncEngine, seed: Seed, issue: int, now: int
) -> None:
    # The owner's reason at one tap is a fixed choice, so a later verdict can be told it as a
    # count without any text of theirs.
    start = now - 30 * DAY
    await event(seed, issue, "created", start)
    await event(seed, issue, "resolved", start + H, by="owner", why="expected")
    await event(seed, issue, "returned", start + DAY)
    await event(seed, issue, "muted", start + DAY + H, by="owner", why="noise")
    await event(seed, issue, "resolved", start + DAY + 2 * H)
    await event(seed, issue, "returned", start + 2 * DAY)
    await event(seed, issue, "resolved", start + 2 * DAY + H, by="owner", why="expected")
    await event(seed, issue, "returned", now - H)
    found = await times(engine, issue, now)
    assert found is not None
    before = summed(found)
    assert (before.said_expected, before.said_noise, before.said_will_fix) == (2, 1, 0)
    assert before.said_not_mine == 0
