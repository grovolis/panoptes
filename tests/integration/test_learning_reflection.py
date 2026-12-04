"""The weekly reflection: which week it reflects on, its marker, and what the week holds of the
verdicts beside what the owner did with them. Against a migrated database; every name is
synthetic."""

from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.digest.schedule import instant
from panoptes.learning.reflection import (
    KIND,
    SINCE,
    Floor,
    Gathered,
    Week,
    WeekStream,
    advance,
    due,
    gather,
    pin_stands,
    read_marker,
    retained,
    week_before,
    week_words,
)
from panoptes.store.settings import set_pipeline_settings
from panoptes.store.suggestions import CAPS
from seed import DAY, H, Seed

LONDON = ZoneInfo("Europe/London")
# Monday 7 December 2026, the night after the week of 30 November.
NOW = instant(date(2026, 12, 7), time(3, 30), LONDON)
WEEK = week_before(NOW, LONDON)


@pytest.fixture
def seed(engine: AsyncEngine) -> Seed:
    return Seed(engine, NOW)


async def event(seed: Seed, issue_id: int, kind: str, at_ms: int, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


async def read(
    engine: AsyncEngine, stream: int, week: Week = WEEK, hours: int | None = None
) -> None:
    every = list(range(week.from_ms, week.to_ms, H))
    rows = [{"stream_id": stream, "hour_ms": hour} for hour in every[:hours]]
    async with engine.begin() as conn:
        await conn.execute(sa.insert(schema.stream_read_hours), rows)


async def watched(seed: Seed, name: str = "app", **values: Any) -> tuple[int, int]:
    """A source and a stream read whole all week."""
    source = await seed.source(name=f"host-{name}")
    stream = await seed.stream(source, name, **values)
    await read(seed.engine, stream)
    return source, stream


async def seen(seed: Seed, issue_id: int, hour_ms: int) -> None:
    await seed.put(schema.issue_hours, issue_id=issue_id, hour_ms=hour_ms, count=3)


async def verdicted(seed: Seed, source: int, stream: int, title: str, **values: Any) -> int:
    """A log issue with a verdict, seen in the week."""
    issue = await seed.issue(
        source,
        stream,
        title,
        **({"verdict": {"base": "alert", "summary": "x"}, "topic": "disk"} | values),
    )
    await seen(seed, issue, WEEK.from_ms + 2 * DAY)
    return issue


async def muted_alert(seed: Seed, source: int, stream: int, title: str, day: int = 2) -> int:
    """An issue that alerted in the week, and that the owner then muted."""
    issue = await verdicted(seed, source, stream, title)
    await event(seed, issue, "alert_sent", WEEK.from_ms + day * DAY)
    await event(seed, issue, "muted", WEEK.from_ms + day * DAY + H, by="owner")
    return issue


async def quietened(seed: Seed, name: str = "app", **values: Any) -> tuple[int, int, list[int]]:
    """A stream read whole all week, with two alerted issues the owner muted."""
    source, stream = await watched(seed, name, **values)
    first = await muted_alert(seed, source, stream, f"{name} first", day=2)
    second = await muted_alert(seed, source, stream, f"{name} second", day=3)
    return source, stream, [first, second]


async def gathered(engine: AsyncEngine, now_ms: int = NOW) -> Gathered | None:
    async with engine.connect() as conn:
        return await gather(conn, WEEK, now_ms)


async def only(engine: AsyncEngine, now_ms: int = NOW) -> WeekStream:
    found = await gathered(engine, now_ms)
    assert found is not None
    [stream] = found.streams
    return stream


async def stands(engine: AsyncEngine, stream: int, pin: str, now_ms: int) -> bool:
    async with engine.connect() as conn:
        return await pin_stands(conn, stream, pin, WEEK, now_ms)


def test_the_kind_has_its_own_cap() -> None:
    assert CAPS[KIND] == 5


def test_the_week_is_the_last_whole_one() -> None:
    expected = Week(
        from_ms=instant(date(2026, 11, 30), time(0, 0), LONDON),
        to_ms=instant(date(2026, 12, 7), time(0, 0), LONDON),
        first=date(2026, 11, 30),
        last=date(2026, 12, 6),
    )
    assert expected == WEEK
    assert week_words(WEEK) == "30 November to 6 December"
    assert week_before(instant(date(2026, 12, 13), time(23, 0), LONDON), LONDON) == WEEK


def test_a_week_the_clocks_change_is_as_long_as_it_was() -> None:
    week = week_before(instant(date(2026, 3, 30), time(3, 30), LONDON), LONDON)
    assert week.first == date(2026, 3, 23)
    assert week.to_ms - week.from_ms == 167 * H


def test_the_week_is_bounded_by_local_midnights() -> None:
    kolkata = ZoneInfo("Asia/Kolkata")
    week = week_before(NOW, kolkata)
    for bound in (week.from_ms, week.to_ms):
        local = datetime.fromtimestamp(bound / 1000, kolkata)
        assert (local.weekday(), local.time()) == (0, time(0, 0))
    assert week.to_ms <= NOW < week.to_ms + 7 * DAY


def test_a_week_is_due_once() -> None:
    assert due(None, WEEK)
    assert not due(WEEK.to_ms, WEEK)
    assert due(WEEK.to_ms - 7 * DAY, WEEK)
    # A change of zone can move the week's end by hours, never into a second week.
    assert not due(WEEK.to_ms - 5 * DAY, WEEK)


async def test_the_marker_moves_to_the_weeks_end(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        assert await read_marker(conn) is None
        await advance(conn, WEEK)
        assert await read_marker(conn) == WEEK.to_ms


@pytest.mark.parametrize("raw", ["{not json", '"12"', "true", "1.5", "[1]"])
async def test_a_marker_that_is_not_an_integer_is_none(engine: AsyncEngine, raw: str) -> None:
    async with engine.begin() as conn:
        await conn.exec_driver_sql("INSERT INTO settings (key, value) VALUES (?, ?)", (SINCE, raw))
        assert await read_marker(conn) is None


async def test_retained_needs_two_weeks_of_runs_and_resolved_issues(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 14, "keep_resolved_days": 14})
        assert await retained(conn)
        await set_pipeline_settings(conn, {"keep_runs_days": 13})
        assert not await retained(conn)
        await set_pipeline_settings(conn, {"keep_runs_days": 14, "keep_resolved_days": 13})
        assert not await retained(conn)


async def test_gather_gives_the_streams_verdicts_and_what_the_owner_did(seed: Seed) -> None:
    source, stream, [first, second] = await quietened(seed)
    found = await gathered(seed.engine)
    assert found is not None
    assert found.week == WEEK
    [one] = found.streams
    assert (one.stream_id, one.source_id, one.host, one.name, one.image) == (
        stream,
        source,
        "host-app",
        "app",
        "example/app:1.0",
    )
    assert (one.pin, one.pin_origin) == (None, None)
    assert one.acted == 2
    assert one.floor == Floor(2, 2, 0)
    assert one.may_pin == "digest"
    # The newest action first.
    assert [i.issue_id for i in one.issues] == [second, first]
    issue = one.issues[0]
    assert (issue.title, issue.topic, issue.severity, issue.alerted, issue.did) == (
        "app second",
        "disk",
        "alert",
        True,
        ("muted",),
    )
    assert found.facts == ()
    assert found.unlabelled == frozenset()


async def test_issues_with_no_verdict_to_compare_are_left_out(seed: Seed) -> None:
    source, stream, kept = await quietened(seed)
    observation = await seed.observation(source, stream, "restart", verdict={"base": "alert"})
    hard = await verdicted(seed, source, stream, "out of memory", hard_rule=True)
    untriaged = await seed.issue(source, stream, "untriaged")
    for issue in (observation, hard, untriaged):
        await seen(seed, issue, WEEK.from_ms + 4 * DAY)
        await event(seed, issue, "muted", WEEK.from_ms + 4 * DAY, by="owner")
    one = await only(seed.engine)
    assert sorted(i.issue_id for i in one.issues) == sorted(kept)
    assert one.acted == 2


async def test_an_issue_seen_only_the_week_before_is_left_out(seed: Seed) -> None:
    source, stream, kept = await quietened(seed)
    earlier = await seed.issue(source, stream, "last week", verdict={"base": "digest"})
    await seen(seed, earlier, WEEK.from_ms - 2 * DAY)
    await event(seed, earlier, "muted", WEEK.from_ms - DAY, by="owner")
    one = await only(seed.engine)
    assert sorted(i.issue_id for i in one.issues) == sorted(kept)


async def test_an_issue_acted_on_in_the_week_counts_though_not_seen_in_it(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    earlier = await seed.issue(source, stream, "last week", verdict={"base": "digest"})
    await seen(seed, earlier, WEEK.from_ms - 2 * DAY)
    await event(seed, earlier, "resolved", WEEK.from_ms + DAY, by="owner")
    one = await only(seed.engine)
    assert one.acted == 3
    assert one.issues[-1].issue_id == earlier
    assert one.issues[-1].did == ("resolved",)
    assert not one.issues[-1].alerted


async def test_a_rule_or_a_pass_muting_an_issue_is_no_action(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    by_rule = await verdicted(seed, source, stream, "by rule")
    await event(seed, by_rule, "muted", WEEK.from_ms + 4 * DAY, by="rule")
    by_pass = await verdicted(seed, source, stream, "by pass")
    await event(seed, by_pass, "muted", WEEK.from_ms + 4 * DAY, by="pass")
    one = await only(seed.engine)
    assert one.acted == 2
    assert {i.issue_id: i.did for i in one.issues}[by_rule] == ()
    assert {i.issue_id: i.did for i in one.issues}[by_pass] == ()


async def test_what_the_owner_did_is_told_once_each_in_order(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    issue = await verdicted(seed, source, stream, "busy")
    for offset, kind in ((1, "muted"), (2, "muted"), (3, "resolved")):
        await event(seed, issue, kind, WEEK.from_ms + offset * DAY, by="owner")
    one = await only(seed.engine)
    assert {i.issue_id: i.did for i in one.issues}[issue] == ("muted", "resolved")


async def test_the_last_pin_is_told_where_it_fell(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    issue = await verdicted(seed, source, stream, "pinned")
    await event(seed, issue, "pinned", WEEK.from_ms + DAY, by="owner", pin="alert")
    await event(seed, issue, "muted", WEEK.from_ms + 2 * DAY, by="owner")
    await event(seed, issue, "pinned", WEEK.from_ms + 3 * DAY, by="owner", pin="digest")
    cleared = await verdicted(seed, source, stream, "cleared")
    await event(seed, cleared, "pinned", WEEK.from_ms + DAY, by="owner", pin="ignore")
    await event(seed, cleared, "pinned", WEEK.from_ms + 2 * DAY, by="owner", pin=None)
    one = await only(seed.engine)
    did = {i.issue_id: i.did for i in one.issues}
    assert did[issue] == ("muted", "pinned digest")
    assert did[cleared] == ("unpinned",)


async def test_streams_not_read_most_of_the_week_or_ignored_are_left_out(seed: Seed) -> None:
    _, stream, _ = await quietened(seed)
    source = await seed.source(name="host-patchy")
    patchy = await seed.stream(source, "patchy")
    await read(seed.engine, patchy, hours=100)
    for title in ("patchy first", "patchy second"):
        await muted_alert(seed, source, patchy, title)
    await quietened(seed, "hidden", ignored=True)
    assert (await only(seed.engine)).stream_id == stream


async def test_streams_are_ordered_by_issues_acted_on(seed: Seed) -> None:
    _, fewer, _ = await quietened(seed, "fewer")
    source, more, _ = await quietened(seed, "more")
    await muted_alert(seed, source, more, "more third")
    found = await gathered(seed.engine)
    assert found is not None
    assert [s.stream_id for s in found.streams] == [more, fewer]


async def test_a_stream_the_owner_did_nothing_about_is_not_sent(seed: Seed) -> None:
    _, stream, _ = await quietened(seed)
    source, idle = await watched(seed, "idle")
    await verdicted(seed, source, idle, "idle issue")
    found = await gathered(seed.engine)
    assert found is not None
    assert [s.stream_id for s in found.streams] == [stream]


async def test_one_issue_acted_on_is_not_worth_a_request(seed: Seed) -> None:
    source, stream = await watched(seed)
    await muted_alert(seed, source, stream, "alone")
    await verdicted(seed, source, stream, "watched only")
    assert await gathered(seed.engine) is None


async def test_no_stream_in_the_week_is_nothing_to_ask(seed: Seed) -> None:
    assert await gathered(seed.engine) is None


async def test_under_half_the_alerts_quietened_offers_no_pin(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    for n in range(3):
        issue = await verdicted(seed, source, stream, f"loud {n}")
        await event(seed, issue, "alert_sent", WEEK.from_ms + 4 * DAY)
    one = await only(seed.engine)
    assert one.floor == Floor(5, 2, 0)
    assert one.may_pin is None


async def pinned_to_alert(seed: Seed) -> tuple[int, int]:
    """A stream with one issue the owner pinned to alert in the week, still so, and one they
    resolved."""
    source, stream = await watched(seed)
    issue = await verdicted(seed, source, stream, "wanted", pin="alert")
    await event(seed, issue, "pinned", WEEK.from_ms + 2 * DAY, by="owner", pin="alert")
    resolved = await verdicted(seed, source, stream, "fixed")
    await event(seed, resolved, "resolved", WEEK.from_ms + 3 * DAY, by="owner")
    return stream, issue


async def clear(seed: Seed, issue: int, at_ms: int) -> None:
    await event(seed, issue, "pinned", at_ms, by="owner", pin=None)
    await seed.update(schema.issues, issue, pin=None)


async def test_an_issue_pinned_to_alert_offers_the_stream_alert(seed: Seed) -> None:
    _, issue = await pinned_to_alert(seed)
    one = await only(seed.engine)
    assert one.floor == Floor(0, 0, 1)
    assert one.may_pin == "alert"
    await clear(seed, issue, WEEK.from_ms + 4 * DAY)
    one = await only(seed.engine)
    assert one.floor == Floor(0, 0, 0)
    assert one.may_pin is None


async def test_quietened_and_pinned_to_alert_at_once_offers_neither(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    issue = await verdicted(seed, source, stream, "wanted", pin="alert")
    await event(seed, issue, "pinned", WEEK.from_ms + 4 * DAY, by="owner", pin="alert")
    one = await only(seed.engine)
    assert one.floor == Floor(2, 2, 1)
    assert one.may_pin is None


async def test_a_pin_the_owner_chose_is_never_offered_over(seed: Seed) -> None:
    await quietened(seed, pin="alert")
    one = await only(seed.engine)
    assert one.pin_origin == "owner"
    assert one.may_pin is None


async def test_a_stream_already_given_the_pin_is_not_offered_it(seed: Seed) -> None:
    await quietened(seed, pin="digest", pin_origin="suggestion")
    assert (await only(seed.engine)).may_pin is None


async def test_an_open_calibration_card_offers_no_pin(seed: Seed) -> None:
    _, stream, _ = await quietened(seed)
    await seed.suggestion("calibration", f"stream:{stream}", stream_id=stream)
    assert (await only(seed.engine)).may_pin is None


@pytest.mark.parametrize(
    ("kind", "key", "status", "days", "offered"),
    [
        ("reflection", "pin:{}", "dismissed", 10, False),
        ("reflection", "pin:{}", "lapsed", 10, False),
        ("calibration", "stream:{}", "dismissed", 10, False),
        ("reflection", "pin:{}", "dismissed", 91, True),
        ("reflection", "pin:{}", "expired", 10, True),
    ],
)
async def test_a_pin_dismissed_in_the_last_90_days_is_not_offered(
    seed: Seed, kind: str, key: str, status: str, days: int, offered: bool
) -> None:
    _, stream, _ = await quietened(seed)
    await seed.suggestion(
        kind,
        key.format(stream),
        stream_id=stream,
        status=status,
        decided_ms=NOW - days * DAY,
        created_ms=NOW - (days + 1) * DAY,
    )
    assert (await only(seed.engine)).may_pin == ("digest" if offered else None)


async def fact(seed: Seed, text: str, **values: Any) -> int:
    return await seed.insert(
        schema.facts,
        text=text,
        created_ms=NOW - 20 * DAY,
        origin="owner",
        counted_from_ms=NOW - 20 * DAY,
        **values,
    )


async def test_facts_another_card_would_remove_or_a_removal_dismissed_go_unlabelled(
    seed: Seed,
) -> None:
    source, stream, _ = await quietened(seed)
    stale = await fact(seed, "Backups run at night.", source_id=source)
    dismissed = await fact(seed, "Restarts on Sundays.", source_id=source, stream_id=stream)
    long_ago = await fact(seed, "Logs are verbose.", source_id=source, stream_id=stream)
    plain = await fact(seed, "The hub is at home.")
    await seed.suggestion("stale_fact", f"fact:{stale}", proposal={"delete_facts": [stale]})
    for fact_id, days in ((dismissed, 10), (long_ago, 91)):
        await seed.suggestion(
            KIND,
            f"fact:{fact_id}",
            proposal={"action": "remove", "fact_id": fact_id},
            status="dismissed",
            decided_ms=NOW - days * DAY,
        )
    found = await gathered(seed.engine)
    assert found is not None
    assert [f.id for f in found.facts] == [stale, dismissed, long_ago, plain]
    assert found.unlabelled == frozenset({stale, dismissed})


async def test_a_digest_pin_stands_until_the_owner_wants_an_issue_alerted(seed: Seed) -> None:
    _, stream, [first, _] = await quietened(seed)
    later = NOW + 2 * DAY
    assert await stands(seed.engine, stream, "digest", later)
    assert not await stands(seed.engine, stream, "alert", later)
    await event(seed, first, "pinned", NOW + DAY, by="owner", pin="alert")
    assert not await stands(seed.engine, stream, "digest", later)


async def test_an_alert_pin_stands_until_the_issue_is_cleared(seed: Seed) -> None:
    stream, issue = await pinned_to_alert(seed)
    later = NOW + 2 * DAY
    assert await stands(seed.engine, stream, "alert", later)
    await clear(seed, issue, NOW + DAY)
    assert not await stands(seed.engine, stream, "alert", later)


def test_a_week_the_clocks_go_back_is_an_hour_longer() -> None:
    week = week_before(instant(date(2026, 10, 26), time(3, 30), LONDON), LONDON)
    assert (week.first, week.last) == (date(2026, 10, 19), date(2026, 10, 25))
    assert week.to_ms - week.from_ms == 169 * H


async def test_the_week_takes_its_first_instant_and_not_its_end(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    at_start = await verdicted(seed, source, stream, "at start")
    await event(seed, at_start, "resolved", WEEK.from_ms, by="owner")
    at_end = await verdicted(seed, source, stream, "at end")
    await event(seed, at_end, "resolved", WEEK.to_ms, by="owner")
    one = await only(seed.engine)
    assert one.acted == 3
    did = {i.issue_id: i.did for i in one.issues}
    assert (did[at_start], did[at_end]) == (("resolved",), ())


async def test_an_alert_pin_lowered_in_the_week_withholds_the_digest(seed: Seed) -> None:
    source, stream, _ = await quietened(seed)
    issue = await verdicted(seed, source, stream, "changed mind", pin="digest")
    await event(seed, issue, "pinned", WEEK.from_ms + 4 * DAY, by="owner", pin="alert")
    await event(seed, issue, "pinned", WEEK.from_ms + 5 * DAY, by="owner", pin="digest")
    one = await only(seed.engine)
    assert one.floor == Floor(2, 2, 0)
    assert one.may_pin is None
    assert not await stands(seed.engine, stream, "digest", NOW)


async def test_an_alert_pin_after_the_week_withholds_the_digest(seed: Seed) -> None:
    _, stream, [first, _] = await quietened(seed)
    await event(seed, first, "pinned", WEEK.to_ms + H, by="owner", pin="alert")
    await seed.update(schema.issues, first, pin="alert")
    one = await only(seed.engine)
    assert one.floor == Floor(2, 2, 0)
    assert one.may_pin is None
    assert not await stands(seed.engine, stream, "digest", NOW)
