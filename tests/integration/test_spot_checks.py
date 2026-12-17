"""The weekly spot check: what is drawn, that the draw is fixed for the week, and what the
owner's answers do."""

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store import spot_checks as store
from panoptes.store.spot_checks import SpotCheck, Tally, week_of
from seed import DAY, H, Seed

WEEK = "2027-01-11"
NOISE = {"by": "model", "base": "ignore", "summary": "Routine chatter."}


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


@pytest.fixture
async def nas(seed: Seed) -> int:
    return await seed.source("nas")


async def noise(seed: Seed, source: int, stream: int | None, title: str, **values: Any) -> int:
    """A log issue a model judged noise an hour ago, never told of."""
    row = {"severity": "ignore", "verdict": NOISE, "triaged_ms": seed.now_ms - H, "status": "open"}
    return await seed.issue(source, stream, title, **(row | values))


async def drawn(engine: AsyncEngine, now_ms: int, week: str = WEEK) -> list[SpotCheck]:
    async with engine.begin() as conn:
        return await store.draw(conn, week, now_ms)


def at(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(datetime(year, month, day, hour, tzinfo=UTC).timestamp() * 1000)


@pytest.mark.parametrize(
    ("moment", "zone", "week"),
    [
        (at(2027, 1, 11, 0), "UTC", "2027-01-11"),
        (at(2027, 1, 15), "UTC", "2027-01-11"),
        (at(2027, 1, 17, 23), "UTC", "2027-01-11"),
        (at(2027, 1, 18, 0), "UTC", "2027-01-18"),
        # Late on Sunday in UTC is already Monday in Auckland.
        (at(2027, 1, 17, 13), "Pacific/Auckland", "2027-01-18"),
        (at(2027, 1, 18, 2), "America/New_York", "2027-01-11"),
    ],
)
def test_a_week_is_known_by_its_monday_in_the_digests_zone(
    moment: int, zone: str, week: str
) -> None:
    assert week_of(moment, ZoneInfo(zone)) == week


async def test_a_week_with_nothing_judged_noise_draws_nothing(
    engine: AsyncEngine, now: int
) -> None:
    assert await drawn(engine, now) == []


async def test_three_are_drawn_from_what_the_model_judged_noise(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    app = await seed.stream(nas, "app")
    issues = [await noise(seed, nas, app, f"chatter {n}") for n in range(5)]
    found = await drawn(engine, now)
    assert len(found) == 3
    assert {check.issue_id for check in found} <= set(issues)
    first = found[0]
    assert (first.week, first.source, first.stream, first.created_ms) == (WEEK, "nas", "app", now)
    assert first.title.startswith("chatter ")
    assert (first.told_ms, first.answer, first.answered_ms) == (None, None, None)


async def test_fewer_than_three_are_all_drawn(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    only = await noise(seed, nas, None, "chatter")
    [found] = await drawn(engine, now)
    assert (found.issue_id, found.stream) == (only, None)


async def test_only_what_the_model_alone_kept_from_the_owner_is_drawn(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    app = await seed.stream(nas, "app")
    kept = await noise(seed, nas, app, "kept")
    await noise(seed, nas, app, "by a template", verdict=NOISE | {"by": "template"})
    await noise(seed, nas, app, "for the digest", verdict=NOISE | {"base": "digest"})
    await noise(seed, nas, app, "pinned by the owner", pin="ignore")
    await noise(seed, nas, app, "pinned up", pin="alert", severity="alert")
    await noise(seed, nas, app, "a hard rule", hard_rule=True)
    await noise(seed, nas, app, "long ago", triaged_ms=now - 8 * DAY)
    await noise(seed, nas, app, "not yet", triaged_ms=now + H)
    await seed.observation(nas, app, "exited", severity="ignore", verdict=NOISE, triaged_ms=now - H)
    alerted = await noise(seed, nas, app, "alerted once")
    await seed.insert(
        schema.issue_events, issue_id=alerted, at_ms=now - H, type="alert_sent", detail={}
    )
    assert [check.issue_id for check in await drawn(engine, now)] == [kept]


async def test_the_draw_is_fixed_for_the_week_and_differs_from_week_to_week(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    app = await seed.stream(nas, "app")
    for n in range(40):
        await noise(seed, nas, app, f"chatter {n}")
    first = await drawn(engine, now)
    # Asked again, even with more to choose from, it is the same three.
    await noise(seed, nas, app, "new since")
    assert await drawn(engine, now + DAY) == first
    async with engine.connect() as conn:
        assert await store.this_week(conn, WEEK) == first
    other = await drawn(engine, now, "2027-01-18")
    assert len(other) == 3
    assert {c.issue_id for c in other} != {c.issue_id for c in first}


async def test_the_three_come_from_different_streams_where_there_are_enough(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    chatty = await seed.stream(nas, "chatty")
    for n in range(30):
        await noise(seed, nas, chatty, f"chatter {n}")
    for name in ("db", "web"):
        await noise(seed, nas, await seed.stream(nas, name), f"{name} said")
    found = await drawn(engine, now)
    assert sorted(check.stream or "" for check in found) == ["chatty", "db", "web"]


async def test_one_stream_fills_the_week_where_there_is_no_other(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    chatty = await seed.stream(nas, "chatty")
    for n in range(4):
        await noise(seed, nas, chatty, f"chatter {n}")
    await noise(seed, nas, await seed.stream(nas, "db"), "db said")
    found = await drawn(engine, now)
    assert sorted(check.stream or "" for check in found) == ["chatty", "chatty", "db"]


async def test_what_no_digest_has_carried_is_untold_until_it_is_marked_or_answered(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    for n in range(3):
        await noise(seed, nas, None, f"chatter {n}")
    first, second, third = await drawn(engine, now)
    async with engine.begin() as conn:
        assert await store.untold(conn, WEEK) == [first, second, third]
        await store.mark_told(conn, [first.id], now + H)
        await store.mark_told(conn, [], now + H)
        await store.answer(conn, second.id, "right", now + H)
        assert [c.id for c in await store.untold(conn, WEEK)] == [third.id]
        assert await store.untold(conn, "2027-01-18") == []


async def test_that_was_right_keeps_the_answer_and_changes_nothing(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    issue = await noise(seed, nas, None, "chatter")
    [check] = await drawn(engine, now)
    async with engine.begin() as conn:
        kept = await store.answer(conn, check.id, "right", now + H)
    assert isinstance(kept, SpotCheck)
    assert (kept.answer, kept.answered_ms) == ("right", now + H)
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(schema.issues.c.pin, schema.issues.c.severity).where(
                    schema.issues.c.id == issue
                )
            )
        ).one()
    assert (row.pin, row.severity) == (None, "ignore")


async def test_should_have_reached_me_pins_the_issue_to_the_digest_as_the_owners(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    issue = await noise(seed, nas, None, "chatter")
    [check] = await drawn(engine, now)
    async with engine.begin() as conn:
        kept = await store.answer(conn, check.id, "missed", now + H)
    assert isinstance(kept, SpotCheck) and kept.answer == "missed"
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(schema.issues.c.pin, schema.issues.c.severity).where(
                    schema.issues.c.id == issue
                )
            )
        ).one()
        events = list(
            await conn.execute(
                sa.select(schema.issue_events.c.type, schema.issue_events.c.detail).where(
                    schema.issue_events.c.issue_id == issue
                )
            )
        )
    # Told in the digest from now on, whatever a model makes of it.
    assert (row.pin, row.severity) == ("digest", "digest")
    assert [(e.type, e.detail["pin"], e.detail["by"]) for e in events] == [
        ("pinned", "digest", "owner")
    ]


async def test_an_answer_is_given_once_and_only_to_a_check_there_is(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    await noise(seed, nas, None, "chatter")
    [check] = await drawn(engine, now)
    async with engine.begin() as conn:
        assert isinstance(await store.answer(conn, check.id, "right", now + H), SpotCheck)
        assert await store.answer(conn, check.id, "missed", now + 2 * H) is False
        assert await store.answer(conn, 999, "right", now) is None
        with pytest.raises(ValueError, match="right or missed"):
            await store.answer(conn, check.id, "maybe", now)
        [kept] = await store.this_week(conn, WEEK)
    assert (kept.answer, kept.answered_ms) == ("right", now + H)


async def test_a_missed_check_leaves_a_pin_the_owner_already_set(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    pinned = await noise(seed, nas, None, "pinned since")
    [check] = await drawn(engine, now)
    await seed.update(schema.issues, pinned, pin="alert")
    async with engine.begin() as conn:
        kept = await store.answer(conn, check.id, "missed", now + H)
        pin = await conn.scalar(sa.select(schema.issues.c.pin).where(schema.issues.c.id == pinned))
    assert isinstance(kept, SpotCheck) and kept.answer == "missed"
    assert pin == "alert"


async def test_a_check_goes_with_its_issue(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    gone = await noise(seed, nas, await seed.stream(nas, "a"), "gone since")
    await noise(seed, nas, await seed.stream(nas, "b"), "still here")
    assert len(await drawn(engine, now)) == 2
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.issues).where(schema.issues.c.id == gone))
        assert [c.title for c in await store.this_week(conn, WEEK)] == ["still here"]


async def test_the_tally_counts_what_was_checked_and_what_should_have_reached_the_owner(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    for n in range(3):
        await noise(seed, nas, None, f"chatter {n}")
    first, second, _third = await drawn(engine, now)
    async with engine.begin() as conn:
        assert await store.tally(conn, now - 90 * DAY) == Tally(0, 0)
        await store.answer(conn, first.id, "right", now + H)
        await store.answer(conn, second.id, "missed", now + 2 * H)
        assert await store.tally(conn, now - 90 * DAY) == Tally(checked=2, missed=1)
        assert await store.tally(conn, now + 2 * H) == Tally(checked=1, missed=1)
        assert await store.tally(conn, now + DAY) == Tally(0, 0)


async def test_a_check_is_forgotten_after_half_a_year(
    engine: AsyncEngine, seed: Seed, now: int, nas: int
) -> None:
    await noise(seed, nas, None, "chatter")
    await drawn(engine, now, "2026-07-06")
    await seed.update(schema.spot_checks, 1, created_ms=now - 181 * DAY)
    assert [c.week for c in await drawn(engine, now)] == [WEEK]
    async with engine.connect() as conn:
        assert await store.this_week(conn, "2026-07-06") == []


async def test_one_of_the_three_leans_towards_a_host_where_a_silence_was_missed(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    hosts = [await seed.source(f"host-{n}") for n in range(8)]
    for host in hosts:
        await noise(seed, host, await seed.stream(host, "app"), f"chatter on {host}")
    missed_on = hosts[5]
    earlier = await seed.issue(missed_on, None, "an earlier silence", status="resolved")
    await seed.insert(
        schema.spot_checks,
        week="2027-01-04",
        issue_id=earlier,
        created_ms=now - 8 * DAY,
        answer="missed",
        answered_ms=now - 2 * DAY,
    )
    names = {"host-5"}
    for week in ("2027-01-11", "2027-01-18", "2027-01-25", "2027-02-01"):
        found = await drawn(engine, now, week)
        assert len(found) == 3
        assert names & {check.source for check in found}, week


async def test_a_miss_older_than_thirty_days_leans_nothing(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    hosts = [await seed.source(f"host-{n}") for n in range(8)]
    for host in hosts:
        await noise(seed, host, await seed.stream(host, "app"), f"chatter on {host}")
    earlier = await seed.issue(hosts[5], None, "an earlier silence", status="resolved")
    await seed.insert(
        schema.spot_checks,
        week="2026-11-30",
        issue_id=earlier,
        created_ms=now - 40 * DAY,
        answer="missed",
        answered_ms=now - 31 * DAY,
    )
    weeks = ("2027-01-11", "2027-01-18", "2027-01-25", "2027-02-01", "2027-02-08")
    seen = [
        "host-5" in {check.source for check in await drawn(engine, now, week)} for week in weeks
    ]
    # Drawn by the week's own order alone, it is not there every week.
    assert not all(seen)
