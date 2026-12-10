"""The rhythms producer, which suggests quiet hours for a stream whose problems keep to a daily or
weekly slot, and its applier."""

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.rhythms import KIND, RHYTHMS, _Rhythm
from panoptes.store import quiet_hours
from panoptes.store.notify import set_notification_settings
from panoptes.store.settings import set_pipeline_settings
from panoptes.store.suggestions import (
    APPLIERS,
    PANOPTES,
    Outcome,
    Proposed,
    Status,
    TrialApplier,
    TrialEnd,
    accept,
    end_trial,
    get,
    keep,
    undo,
)
from seed import DAY, H, Seed

SKIPPED = (
    "Rhythms needs four weeks of history. Keep runs, deliveries and model calls for at least 30 "
    "days on the Watching page."
)
WAITING = "Rhythms starts once it has kept four weeks of history."
GONE = "This stream is no longer there."
ALREADY = "It already has quiet hours."
STALE = "What this was based on has changed since it was suggested, so no quiet hours were set."
UNDO_REMOVED = "These quiet hours have already been removed."
SINCE = "learning.rhythms_since_ms"


def at_three(ms: int) -> int:
    """03:00 UTC on the day of `ms`."""
    return ms // DAY * DAY + 3 * H


@pytest.fixture
def now(clock: Clock) -> int:
    return at_three(clock())


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def kept_since(engine: AsyncEngine, since_ms: int | None) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.settings).where(schema.settings.c.key == SINCE))
        if since_ms is not None:
            await conn.execute(sa.insert(schema.settings).values(key=SINCE, value=since_ms))


async def since(engine: AsyncEngine) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                sa.select(schema.settings.c.value).where(schema.settings.c.key == SINCE)
            )
        ).scalar()


async def zone(engine: AsyncEngine, name: str) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": name})


@pytest.fixture(autouse=True)
async def history(engine: AsyncEngine, now: int) -> None:
    await zone(engine, "UTC")
    await kept_since(engine, now - 30 * DAY)


def at(now: int, days_back: int, hour: int) -> int:
    """The UTC hour `hour` of the day `days_back` days before the day of `now`."""
    return now // DAY * DAY - days_back * DAY + hour * H


async def write(
    engine: AsyncEngine,
    stream: int,
    now: int,
    candidates: Mapping[int, int],
    *,
    unread: Collection[int] = (),
    days: int = 28,
) -> None:
    """Every hour of the `days` days before today read whole, but for `unread`, with
    `candidates` in the hours named."""
    start = now // DAY * DAY - days * DAY
    read = [
        {"stream_id": stream, "hour_ms": hour}
        for hour in range(start, now // DAY * DAY, H)
        if hour not in unread
    ]
    async with engine.begin() as conn:
        await conn.execute(sa.insert(schema.stream_read_hours).prefix_with("OR IGNORE"), read)
        if candidates:
            await conn.execute(
                sa.insert(schema.stream_hours),
                [
                    {"stream_id": stream, "hour_ms": hour, "events": count, "candidates": count}
                    for hour, count in candidates.items()
                ],
            )


async def problem(
    seed: Seed, source: int, stream: int, hours: Collection[int], **values: Any
) -> int:
    """A log issue of the stream seen in the hours named."""
    issue = await seed.issue(source, stream, values.pop("title", "job failed"), **values)
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.issue_hours),
            [{"issue_id": issue, "hour_ms": hour, "count": 3} for hour in hours],
        )
    return issue


async def rhythm(
    seed: Seed,
    now: int,
    bursts: Collection[int],
    *,
    name: str = "backup",
    size: int = 3,
    noise: Mapping[int, int] | None = None,
    unread: Collection[int] = (),
    source: int | None = None,
    **values: Any,
) -> tuple[int, int]:
    """A stream with `size` candidates in each burst hour and a log issue seen in them."""
    if source is None:
        source = await seed.source(f"host {name}")
    stream = await seed.stream(source, name, **values)
    await write(
        seed.engine, stream, now, {b: size for b in bursts} | dict(noise or {}), unread=unread
    )
    await problem(seed, source, stream, bursts)
    return source, stream


async def proposed(engine: AsyncEngine, now: int) -> list[Proposed]:
    produced = await RHYTHMS(engine, now)
    assert produced.skipped is None
    return produced.proposed


async def revision(engine: AsyncEngine, suggestion_id: int) -> int:
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
    assert found is not None
    return found.revision


def nightly(now: int) -> list[int]:
    """02:00 on six of the last seven days."""
    return [at(now, days, 2) for days in (1, 2, 3, 4, 5, 7)]


async def test_a_nightly_burst_suggests_daily_quiet_hours(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source, stream = await rhythm(seed, now, nightly(now))
    [only] = await proposed(engine, now)
    assert only.dedupe_key == f"stream:{stream}"
    assert (only.source_id, only.stream_id) == (source, stream)
    assert only.proposal == {"weekdays": 127, "start_minute": 90, "minutes": 120}
    assert only.title == "Quiet hours for backup, every day 01:30–03:30"
    assert only.why == (
        "Problems in bursts between 02:00 and 03:00 on 6 of the last 7 days, and little at other "
        "times."
    )
    assert only.evidence == {
        "stream_id": stream,
        "rhythm": "daily",
        "slot_start_minute": 120,
        "slot_hours": 1,
        "days": 6,
        "outside_share": 0.0,
    }
    assert only.strength == pytest.approx(6 / 5)


async def test_four_of_seven_days_is_not_enough(engine: AsyncEngine, seed: Seed, now: int) -> None:
    await rhythm(seed, now, [at(now, days, 2) for days in (1, 2, 4, 6)])
    assert await proposed(engine, now) == []


async def test_five_of_seven_days_is_enough(engine: AsyncEngine, seed: Seed, now: int) -> None:
    await rhythm(seed, now, [at(now, days, 2) for days in (1, 2, 4, 6, 7)])
    [only] = await proposed(engine, now)
    assert only.evidence["days"] == 5


async def test_two_candidates_are_no_burst(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    await write(engine, stream, now, {hour: 2 for hour in nightly(now)})
    await problem(seed, source, stream, nightly(now))
    assert await proposed(engine, now) == []


async def test_a_drifting_job_gets_a_two_hour_slot(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    bursts = [at(now, days, 2) for days in (1, 2, 3)] + [at(now, days, 3) for days in (4, 5, 6)]
    await rhythm(seed, now, bursts)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 90, "minutes": 180}
    assert only.title == "Quiet hours for backup, every day 01:30–04:30"
    assert only.why.startswith("Problems in bursts between 02:00 and 04:00 on 6 of the last 7 days")
    assert only.evidence["slot_hours"] == 2


async def test_the_shortest_slot_wins_then_the_most_days_then_the_earliest(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    # The slot found has 100 candidates in each burst, so that the others stay under the share.
    five = [at(now, days, 2) for days in (1, 2, 3, 4, 5)]
    _, shortest = await rhythm(
        seed, now, five, name="shortest", size=100, noise={at(now, 6, 3): 3, at(now, 7, 3): 3}
    )
    six = [at(now, days, 5) for days in (1, 2, 3, 4, 5, 6)]
    _, most = await rhythm(seed, now, six, name="most", size=100, noise={hour: 3 for hour in five})
    _, earliest = await rhythm(
        seed,
        now,
        five,
        name="earliest",
        size=100,
        noise={at(now, days, 5): 3 for days in (1, 2, 3, 4, 5)},
    )
    found = {p.stream_id: p.evidence for p in await proposed(engine, now)}
    assert (found[shortest]["slot_start_minute"], found[shortest]["slot_hours"]) == (120, 1)
    assert (found[most]["slot_start_minute"], found[most]["days"]) == (300, 6)
    assert (found[earliest]["slot_start_minute"], found[earliest]["days"]) == (120, 5)


async def test_a_longer_slot_wins_when_the_shortest_has_noise_outside(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    # 02:00 alone holds five days but leaves the 03:00 bursts outside, six of 21 candidates.
    bursts = [at(now, days, 2) for days in (1, 2, 3, 4, 5)] + [at(now, 6, 3), at(now, 7, 3)]
    await rhythm(seed, now, bursts)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 90, "minutes": 180}
    assert (only.evidence["slot_hours"], only.evidence["days"]) == (2, 7)


async def test_a_weekly_burst_suggests_weekly_quiet_hours(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    sundays = [
        at(now, days, 4)
        for days in range(1, 29)
        if datetime.fromtimestamp(at(now, days, 4) / 1000, UTC).weekday() == 6
    ]
    assert len(sundays) == 4
    _, stream = await rhythm(seed, now, sundays)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 1 << 6, "start_minute": 210, "minutes": 120}
    assert only.title == "Quiet hours for backup, Sundays 03:30–05:30"
    assert only.why == (
        "Problems in bursts on Sundays between 04:00 and 05:00 in 4 of the last 4 weeks, and "
        "little at other times."
    )
    assert only.evidence == {
        "stream_id": stream,
        "rhythm": "weekly",
        "slot_start_minute": 240,
        "slot_hours": 1,
        "weekday": 6,
        "weeks": 4,
        "outside_share": 0.0,
    }
    assert only.strength == pytest.approx(4 / 3)


async def test_two_of_four_weeks_is_not_enough(engine: AsyncEngine, seed: Seed, now: int) -> None:
    sundays = [
        at(now, days, 4)
        for days in range(1, 29)
        if datetime.fromtimestamp(at(now, days, 4) / 1000, UTC).weekday() == 6
    ]
    await rhythm(seed, now, sundays[:2])
    assert await proposed(engine, now) == []


async def test_noise_outside_the_slot_stops_it(engine: AsyncEngine, seed: Seed, now: int) -> None:
    # 30 candidates in each of six bursts, and one in each of a number of other hours.
    bursts = nightly(now)
    others = [at(now, days, hour) for days in (1, 2, 3, 4, 5, 6, 7) for hour in (10, 14, 18, 22)]
    source = await seed.source()
    loud = await seed.stream(source, "loud")
    await write(engine, loud, now, {b: 30 for b in bursts} | {o: 1 for o in others[:23]})
    await problem(seed, source, loud, bursts)
    assert await proposed(engine, now) == []  # 23 of 203, over 11 %
    quiet = await seed.stream(source, "quiet")
    await write(engine, quiet, now, {b: 30 for b in bursts} | {o: 1 for o in others[:18]})
    await problem(seed, source, quiet, bursts)
    [only] = await proposed(engine, now)  # 18 of 198, about 9 %
    assert only.stream_id == quiet
    assert only.evidence["outside_share"] == pytest.approx(18 / 198, abs=0.001)


async def test_noise_before_the_last_seven_days_does_not_count_for_a_daily_slot(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await rhythm(seed, now, nightly(now), noise={at(now, 10, 12): 2, at(now, 20, 12): 2})
    [only] = await proposed(engine, now)
    assert only.evidence["outside_share"] == 0.0


async def test_unread_hours_are_not_evidence(engine: AsyncEngine, seed: Seed, now: int) -> None:
    bursts = nightly(now)
    await rhythm(seed, now, bursts, name="unread bursts", unread=bursts[:2])
    assert await proposed(engine, now) == []
    outside = [at(now, days, hour) for days in range(1, 8) for hour in range(24) if hour != 2]
    unread = outside[: len(outside) // 4 + 1]
    await rhythm(seed, now, bursts, name="partly read", unread=unread)
    assert await proposed(engine, now) == []
    _, enough = await rhythm(
        seed, now, bursts, name="mostly read", unread=outside[: len(outside) // 5]
    )
    [only] = await proposed(engine, now)
    assert only.stream_id == enough


async def test_candidates_in_unread_hours_are_not_noise(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    caught_up = at(now, 3, 12)
    _, stream = await rhythm(seed, now, nightly(now), noise={caught_up: 100}, unread=[caught_up])
    [only] = await proposed(engine, now)
    assert only.stream_id == stream


async def test_a_slot_longer_than_four_hours_is_no_rhythm(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    # One burst on each of five days, from 02:00 to 06:00: only five hours hold all of them.
    bursts = [at(now, days, 1 + days) for days in range(1, 6)]
    await rhythm(seed, now, bursts)
    assert await proposed(engine, now) == []


async def test_bursts_that_raised_no_issue_are_not_suggested(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    await write(engine, stream, now, {b: 3 for b in nightly(now)})
    assert await proposed(engine, now) == []
    await problem(seed, source, stream, [at(now, 3, 12)], title="elsewhere")
    await problem(seed, source, stream, nightly(now), title="crash", hard_rule=True)
    await seed.observation(source, stream, "restarts")
    assert await proposed(engine, now) == []
    await problem(seed, source, stream, [at(now, 3, 2)], title="in the slot")
    assert len(await proposed(engine, now)) == 1


async def test_an_issue_counts_only_in_a_busy_hour_read_whole(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    unread = at(now, 6, 2)
    await write(engine, stream, now, {b: 3 for b in [*nightly(now), unread]}, unread=[unread])
    issue = await problem(seed, source, stream, [unread])
    assert await proposed(engine, now) == []
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issue_hours)
            .where(schema.issue_hours.c.issue_id == issue)
            .values(hour_ms=at(now, 3, 2))
        )
    assert len(await proposed(engine, now)) == 1


async def test_a_slot_across_midnight(engine: AsyncEngine, seed: Seed, now: int) -> None:
    await rhythm(seed, now, [at(now, days, 23) for days in (1, 2, 3, 4, 5, 7)])
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 1350, "minutes": 120}
    assert only.title == "Quiet hours for backup, every day 22:30–00:30"
    assert only.why.startswith("Problems in bursts between 23:00 and 00:00 on 6 of the last 7")


async def test_a_two_hour_slot_across_midnight(engine: AsyncEngine, seed: Seed, now: int) -> None:
    bursts = [at(now, days, 23) for days in (5, 6, 7)] + [at(now, days, 0) for days in (1, 2, 3)]
    await rhythm(seed, now, bursts)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 1350, "minutes": 180}


async def test_a_weekly_slot_at_midnight_moves_the_start_day(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    mondays = [
        at(now, days, 0)
        for days in range(1, 29)
        if datetime.fromtimestamp(at(now, days, 0) / 1000, UTC).weekday() == 0
    ]
    assert len(mondays) == 4
    await rhythm(seed, now, mondays)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 1 << 6, "start_minute": 1410, "minutes": 120}
    assert only.title == "Quiet hours for backup, Sundays 23:30–01:30"
    assert only.why.startswith("Problems in bursts on Mondays between 00:00 and 01:00 in 4 of")


async def test_local_zone(engine: AsyncEngine) -> None:
    # 15 July 2027, 03:00 UTC: the whole window is in British Summer Time.
    now = int(datetime(2027, 7, 15, 3, tzinfo=UTC).timestamp() * 1000)
    seed = Seed(engine, now)
    await zone(engine, "Europe/London")
    await kept_since(engine, now - 30 * DAY)
    await rhythm(seed, now, [at(now, days, 1) for days in (1, 2, 3, 4, 5, 7)])
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 90, "minutes": 120}
    assert only.why.startswith("Problems in bursts between 02:00 and 03:00")


async def test_a_half_hour_zone(engine: AsyncEngine, seed: Seed, now: int) -> None:
    # Asia/Kolkata is five and a half hours ahead, so the hour from 20:00 UTC runs from 01:30 to
    # 02:30 local on the next day.
    await zone(engine, "Asia/Kolkata")
    source, stream = await rhythm(seed, now, [at(now, days, 20) for days in (2, 3, 4, 5, 6, 8)])
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 60, "minutes": 120}
    assert only.title == "Quiet hours for backup, every day 01:00–03:00"
    assert only.why.startswith("Problems in bursts between 01:30 and 02:30 on 6 of the last 7")
    assert only.evidence["slot_start_minute"] == 90
    suggestion_id = await seed.suggestion(
        KIND,
        only.dedupe_key,
        title=only.title,
        why=only.why,
        proposal=only.proposal,
        evidence=only.evidence,
        source_id=source,
        stream_id=stream,
    )
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    [made] = await rows(engine)
    assert (made.weekdays, made.start_minute, made.minutes) == (127, 60, 120)


async def test_a_45_minute_zone(engine: AsyncEngine, seed: Seed, now: int) -> None:
    # Asia/Kathmandu is five hours and 45 minutes ahead: 20:00 UTC is 01:45 local.
    await zone(engine, "Asia/Kathmandu")
    await rhythm(seed, now, [at(now, days, 20) for days in (2, 3, 4, 5, 6, 8)])
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 75, "minutes": 120}
    assert only.title == "Quiet hours for backup, every day 01:15–03:15"
    assert only.why.startswith("Problems in bursts between 01:45 and 02:45 on 6 of the last 7")


async def test_a_weekly_slot_after_midnight_in_a_half_hour_zone(engine: AsyncEngine) -> None:
    # 15 July 2027 is a Thursday. 19:00 UTC on a Sunday is 00:30 on the Monday in Kolkata, so the
    # margin reaches back to midnight and no further.
    now = utc(2027, 7, 15, 3)
    seed = Seed(engine, now)
    await zone(engine, "Asia/Kolkata")
    await kept_since(engine, now - 30 * DAY)
    await rhythm(seed, now, [utc(2027, 6, 20, 19), *(utc(2027, 7, d, 19) for d in (4, 11))])
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 1, "start_minute": 0, "minutes": 120}
    assert only.title == "Quiet hours for backup, Mondays 00:00–02:00"
    assert only.why.startswith("Problems in bursts on Mondays between 00:30 and 01:30 in 3 of")


def test_a_margin_before_midnight_moves_the_day_whatever_the_offset() -> None:
    # A slot at 00:15 on a Monday, as in a zone 15 minutes past the hour, starts on the Sunday.
    rhythm = _Rhythm(weekly=True, start=0, minute=15, hours=1, count=3, outside_share=0.0)
    assert rhythm.slot_minute == 15
    assert rhythm.proposal == {"weekdays": 1 << 6, "start_minute": 1425, "minutes": 120}


async def test_streams_skipped(engine: AsyncEngine, seed: Seed, now: int) -> None:
    bursts = nightly(now)
    await rhythm(seed, now, bursts, name="gone", gone=True)
    await rhythm(seed, now, bursts, name="ignored", ignored=True)
    await rhythm(seed, now, bursts, name="pinned", pin="ignore")
    _, own = await rhythm(seed, now, bursts, name="own hours")
    shared, _ = await rhythm(seed, now, bursts, name="source hours")
    async with engine.begin() as conn:
        for scope in ({"stream_id": own}, {"source_id": shared}):
            await quiet_hours.add(
                conn,
                **scope,
                weekdays=1,
                start_minute=600,
                minutes=60,
                now_ms=now,
                origin="owner",
            )
    _, kept = await rhythm(seed, now, bursts, name="kept", pin="digest")
    [only] = await proposed(engine, now)
    assert only.stream_id == kept


async def test_a_stream_the_owner_ignores_whole_is_skipped(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, muted = await rhythm(seed, now, nightly(now), name="muted")
    await seed.insert(
        schema.ignore_rules, kind="stream", stream_id=muted, value="muted", created_ms=now
    )
    assert await proposed(engine, now) == []


async def test_a_long_name_is_cut(engine: AsyncEngine, seed: Seed, now: int) -> None:
    await rhythm(seed, now, nightly(now), name="x" * 81)
    [only] = await proposed(engine, now)
    assert only.title == f"Quiet hours for {'x' * 79}…, every day 01:30–03:30"


async def test_short_retention_skips_with_a_sentence(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await rhythm(seed, now, nightly(now))
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 29})
    produced = await RHYTHMS(engine, now)
    assert (produced.skipped, produced.proposed) == (SKIPPED, [])
    assert await since(engine) is None
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 30})
    await kept_since(engine, now - 30 * DAY)
    assert len(await proposed(engine, now)) == 1


async def test_waits_until_the_marker_covers_the_window(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await kept_since(engine, None)
    first = now - 29 * DAY
    produced = await RHYTHMS(engine, first)
    assert (produced.skipped, produced.proposed) == (WAITING, [])
    assert await since(engine) == first
    await rhythm(seed, now, nightly(now))
    # The window begins at midnight 28 days before today, which is after 03:00 on the first night
    # only from the 29th day on.
    produced = await RHYTHMS(engine, first + 28 * DAY)
    assert (produced.skipped, produced.proposed) == (WAITING, [])
    assert await since(engine) == first
    assert len(await proposed(engine, now)) == 1


async def offered(engine: AsyncEngine, seed: Seed, now: int) -> tuple[int, int, int]:
    source, stream = await rhythm(seed, now, nightly(now))
    [only] = await proposed(engine, now)
    suggestion_id = await seed.suggestion(
        KIND,
        only.dedupe_key,
        title=only.title,
        why=only.why,
        proposal=only.proposal,
        evidence=only.evidence,
        source_id=source,
        stream_id=stream,
    )
    return source, stream, suggestion_id


async def rows(engine: AsyncEngine) -> list[quiet_hours.QuietHours]:
    async with engine.connect() as conn:
        return await quiet_hours.listing(conn)


async def refused(engine: AsyncEngine, suggestion_id: int, now_ms: int, sentence: str) -> None:
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now_ms)
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, sentence)


async def test_accept_creates_hours_and_undo_removes_them(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    [made] = await rows(engine)
    assert (made.stream_id, made.source_id, made.origin) == (stream, None, "suggestion")
    assert (made.weekdays, made.start_minute, made.minutes) == (127, 90, 120)
    assert decided.suggestion is not None
    assert decided.suggestion.applied == {"quiet_hours_id": made.id}
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert await rows(engine) == []


async def test_accept_refuses_when_the_rhythm_changed(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    later = now + 7 * DAY
    await write(engine, stream, later, {}, days=7)
    await refused(engine, suggestion_id, later, STALE)
    assert await rows(engine) == []


async def test_accept_refuses_once_retention_is_short_or_history_unkept(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, first = await offered(engine, seed, now)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 29})
    await refused(engine, first, now, STALE)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 30})
    second = await seed.suggestion(
        KIND,
        "stream:second",
        proposal={"weekdays": 127, "start_minute": 90, "minutes": 120},
        evidence={"stream_id": stream},
    )
    await kept_since(engine, now - 27 * DAY)
    await refused(engine, second, now, STALE)
    assert await rows(engine) == []


async def test_accept_refuses_when_the_zone_changed(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, _, suggestion_id = await offered(engine, seed, now)
    await zone(engine, "Asia/Tokyo")
    await refused(engine, suggestion_id, now, STALE)


async def test_accept_refuses_gone_stream_and_existing_hours(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source, stream, suggestion_id = await offered(engine, seed, now)
    await seed.update(schema.streams, stream, gone=True)
    await refused(engine, suggestion_id, now, GONE)

    loose = await seed.suggestion(
        KIND, "stream:loose", proposal={"weekdays": 127}, evidence={"stream_id": stream + 100}
    )
    await refused(engine, loose, now, GONE)

    await seed.update(schema.streams, stream, gone=False)
    again = await seed.suggestion(
        KIND, "stream:again", proposal={"weekdays": 127}, evidence={"stream_id": stream}
    )
    async with engine.begin() as conn:
        await quiet_hours.add(
            conn,
            source_id=source,
            weekdays=1,
            start_minute=0,
            minutes=60,
            now_ms=now,
            origin="owner",
        )
    await refused(engine, again, now, ALREADY)
    assert len(await rows(engine)) == 1


@pytest.mark.parametrize("change", [{"ignored": True}, {"pin": "ignore", "pin_origin": "owner"}])
async def test_accept_refuses_a_stream_ignored_since(
    engine: AsyncEngine, seed: Seed, now: int, change: dict[str, Any]
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    await seed.update(schema.streams, stream, **change)
    await refused(engine, suggestion_id, now, STALE)
    assert await rows(engine) == []


async def test_accept_refuses_a_stream_the_owner_ignored_whole_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    await seed.insert(
        schema.ignore_rules, kind="stream", stream_id=stream, value="backup", created_ms=now
    )
    await refused(engine, suggestion_id, now, STALE)
    assert await rows(engine) == []


def utc(year: int, month: int, day: int, hour: int) -> int:
    return int(datetime(year, month, day, hour, tzinfo=UTC).timestamp() * 1000)


async def test_a_window_over_the_clocks_going_forward(engine: AsyncEngine) -> None:
    # 28 March 2027 has no 02:00 in London, so the job at 02:00 local skips it; before it 02:00
    # local is 02:00 UTC, and after it 01:00 UTC.
    now = utc(2027, 3, 31, 3)
    seed = Seed(engine, now)
    await zone(engine, "Europe/London")
    await kept_since(engine, now - 30 * DAY)
    bursts = [utc(2027, 3, day, 2) for day in (24, 25, 26, 27)]
    bursts += [utc(2027, 3, day, 1) for day in (29, 30)]
    await rhythm(seed, now, bursts)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 90, "minutes": 120}
    assert only.evidence["days"] == 6


@pytest.mark.parametrize("both", [True, False])
async def test_a_window_over_the_clocks_going_back(engine: AsyncEngine, both: bool) -> None:
    # 01:00 comes twice in London on 31 October 2027, at 00:00 and 01:00 UTC, and is one day's.
    now = utc(2027, 11, 3, 3)
    seed = Seed(engine, now)
    await zone(engine, "Europe/London")
    await kept_since(engine, now - 30 * DAY)
    bursts = [utc(2027, 10, day, 0) for day in (27, 28, 29, 30)] + [utc(2027, 10, 31, 1)]
    if both:
        bursts.append(utc(2027, 10, 31, 0))
    await rhythm(seed, now, bursts)
    [only] = await proposed(engine, now)
    assert only.proposal == {"weekdays": 127, "start_minute": 30, "minutes": 120}
    assert only.evidence["days"] == 5


async def test_undo_after_the_owner_removed_them(engine: AsyncEngine, seed: Seed, now: int) -> None:
    _, _, suggestion_id = await offered(engine, seed, now)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    [made] = await rows(engine)
    async with engine.begin() as conn:
        assert await quiet_hours.remove(conn, made.id)
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert (undone.outcome, undone.sentence) == (Outcome.NOT_APPLICABLE, UNDO_REMOVED)


def test_registered() -> None:
    assert RHYTHMS in registry.producers(BOX)
    assert RHYTHMS.name == "rhythms"
    assert KIND == "quiet_hours"
    assert KIND in APPLIERS


async def on_trial(engine: AsyncEngine, seed: Seed, now: int) -> tuple[int, int]:
    """A nightly job's quiet hours, set by Panoptes alone on trial."""
    source, stream = await rhythm(seed, now, [at(now, days, 2) for days in range(1, 8)])
    [only] = await proposed(engine, now)
    suggestion_id = await seed.suggestion(
        KIND,
        only.dedupe_key,
        title=only.title,
        why=only.why,
        proposal=only.proposal,
        evidence=only.evidence,
        source_id=source,
        stream_id=stream,
    )
    decided = await accept(
        engine, suggestion_id, 0, now, by=PANOPTES, trial_until_ms=now + 14 * DAY
    )
    assert decided.outcome is Outcome.DONE
    return stream, suggestion_id


async def trial_standing(engine: AsyncEngine, suggestion_id: int) -> bool:
    applier = APPLIERS[KIND]
    assert isinstance(applier, TrialApplier)
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None and found.applied is not None
        return await applier.standing(conn, found, found.applied)


async def test_hours_panoptes_set_alone_on_trial_are_marked_as_such(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, suggestion_id = await on_trial(engine, seed, now)
    [made] = await rows(engine)
    assert made.origin == "trial"
    assert await trial_standing(engine, suggestion_id)


async def test_keeping_the_trial_makes_the_hours_a_suggestion_the_owner_accepted(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, suggestion_id = await on_trial(engine, seed, now)
    kept = await keep(engine, suggestion_id, await revision(engine, suggestion_id), now + DAY)
    assert kept.outcome is Outcome.DONE
    [made] = await rows(engine)
    assert made.origin == "suggestion"
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 2 * DAY)
    assert undone.outcome is Outcome.DONE
    assert await rows(engine) == []


async def test_undoing_the_trial_removes_the_hours(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, suggestion_id = await on_trial(engine, seed, now)
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + DAY)
    assert undone.suggestion is not None and undone.suggestion.status is Status.DISMISSED
    assert await rows(engine) == []


async def test_hours_the_owner_removed_end_the_trial_as_changed(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, suggestion_id = await on_trial(engine, seed, now)
    [made] = await rows(engine)
    async with engine.begin() as conn:
        assert await quiet_hours.remove(conn, made.id)
    assert not await trial_standing(engine, suggestion_id)
    async with engine.begin() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None
        ended = await end_trial(conn, found, TrialEnd.WORSE, now + DAY)
    assert ended.suggestion is not None and ended.suggestion.trial_end == "changed"


async def test_a_trial_that_got_worse_removes_the_hours(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, suggestion_id = await on_trial(engine, seed, now)
    async with engine.begin() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None
        ended = await end_trial(conn, found, TrialEnd.WORSE, now + DAY)
    assert ended.outcome is Outcome.DONE
    assert await rows(engine) == []
