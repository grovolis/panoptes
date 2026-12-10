"""The scorecard: every alert delivered in a period and what became of it, read from the issues'
events as they are stored."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store.scorecard import (
    Alert,
    Scorecard,
    Service,
    mostly_quietened,
    read_alerts,
    read_scorecard,
)
from seed import DAY, MIN, H, Seed


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def event(seed: Seed, issue_id: int, kind: str, at_ms: int, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


async def alert(seed: Seed, issue_id: int, at_ms: int) -> None:
    await event(seed, issue_id, "alert_sent", at_ms, notification_id=1)


async def alerted(seed: Seed, source: int, stream: int | None, title: str, **values: Any) -> int:
    """An issue that alerted five days ago."""
    issue = await seed.issue(source, stream, title, **values)
    await alert(seed, issue, seed.now_ms - 5 * DAY)
    return issue


async def quietened(seed: Seed, source: int, stream: int, title: str) -> int:
    issue = await alerted(seed, source, stream, title)
    await event(seed, issue, "muted", seed.now_ms - 4 * DAY, by="owner")
    return issue


async def cleared(seed: Seed, source: int, stream: int, title: str) -> int:
    issue = await alerted(seed, source, stream, title, status="resolved")
    await event(seed, issue, "resolved", seed.now_ms - 4 * DAY)
    return issue


async def alerts(engine: AsyncEngine, now: int, days: int = 30, **how: Any) -> list[Alert]:
    async with engine.connect() as conn:
        return await read_alerts(conn, now - days * DAY, now, **how)


async def only(engine: AsyncEngine, now: int) -> Alert:
    [found] = await alerts(engine, now)
    return found


async def card(engine: AsyncEngine, now: int, days: int = 30, kept: int = 90) -> Scorecard:
    async with engine.connect() as conn:
        return await read_scorecard(conn, now_ms=now, days=days, keep_resolved_days=kept)


async def row(engine: AsyncEngine, now: int) -> Service:
    [found] = (await card(engine, now)).services
    return found


@pytest.fixture
async def app(seed: Seed) -> tuple[int, int]:
    source = await seed.source("nas")
    return source, await seed.stream(source, "app")


async def test_an_alert_nothing_followed_needed_the_owner(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    issue = await alerted(seed, source, stream, "disk full")
    assert await only(engine, now) == Alert(
        issue_id=issue,
        source_id=source,
        stream_id=stream,
        at_ms=now - 5 * DAY,
        tunable=True,
        outcome="needed",
        by=None,
    )


@pytest.mark.parametrize(
    ("kind", "detail"),
    [("muted", {}), ("ignored", {}), ("pinned", {"pin": "digest"}), ("pinned", {"pin": "ignore"})],
)
async def test_an_alert_the_owner_then_quietened_counts_against_panoptes(
    engine: AsyncEngine,
    seed: Seed,
    now: int,
    app: tuple[int, int],
    kind: str,
    detail: dict[str, Any],
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, kind, now - 4 * DAY, by="owner", **detail)
    found = await only(engine, now)
    assert (found.outcome, found.by) == ("quietened", kind)


async def test_an_action_recorded_before_events_said_who_acted_was_the_owners(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "muted", now - 4 * DAY)
    assert (await only(engine, now)).outcome == "quietened"


async def test_one_mute_answers_every_alert_of_the_issue_before_it(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "resolved", now - 4 * DAY)
    await event(seed, issue, "returned", now - 3 * DAY)
    await alert(seed, issue, now - 3 * DAY)
    await event(seed, issue, "muted", now - 2 * DAY, by="owner")
    assert [a.outcome for a in await alerts(engine, now)] == ["quietened", "quietened"]


async def test_a_mute_before_the_alert_says_nothing_about_it(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "disk full")
    await event(seed, issue, "muted", now - 6 * DAY, by="owner")
    assert (await only(engine, now)).outcome == "needed"


@pytest.mark.parametrize("detail", [{}, {"by": "quiet_hours"}, {"by": "maintenance"}])
async def test_an_alert_whose_problem_stopped_with_nothing_from_the_owner_cleared_alone(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], detail: dict[str, Any]
) -> None:
    issue = await alerted(seed, *app, "upstream timed out")
    await event(seed, issue, "resolved", now - 4 * DAY, **detail)
    found = await only(engine, now)
    assert (found.outcome, found.by) == ("cleared", None)


async def test_an_assistants_note_is_not_the_owners_action(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "upstream timed out")
    await event(seed, issue, "acknowledged", now - 4 * DAY - H, by="assistant", grant=1, name="a")
    await event(seed, issue, "muted", now - 4 * DAY - MIN, by="assistant")
    await event(seed, issue, "resolved", now - 4 * DAY)
    assert (await only(engine, now)).outcome == "cleared"


async def test_an_alert_the_owner_resolved_needed_them(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "disk full")
    await event(seed, issue, "resolved", now - 4 * DAY, by="owner")
    assert (await only(engine, now)).outcome == "needed"


@pytest.mark.parametrize(
    ("kind", "detail"),
    [("pinned", {"pin": "alert"}), ("pinned", {"pin": None}), ("unmuted", {}), ("reopened", {})],
)
async def test_a_problem_the_owner_touched_before_it_stopped_needed_them(
    engine: AsyncEngine,
    seed: Seed,
    now: int,
    app: tuple[int, int],
    kind: str,
    detail: dict[str, Any],
) -> None:
    issue = await alerted(seed, *app, "disk full")
    await event(seed, issue, kind, now - 4 * DAY - H, by="owner", **detail)
    await event(seed, issue, "resolved", now - 4 * DAY)
    assert (await only(engine, now)).outcome == "needed"


async def test_a_quietening_after_it_cleared_still_counts_against_panoptes(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "resolved", now - 4 * DAY)
    await event(seed, issue, "ignored", now - 3 * DAY, by="owner")
    assert (await only(engine, now)).outcome == "quietened"


async def test_hard_rules_and_health_are_counted_and_marked_as_outside_tuning(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    await alerted(seed, source, stream, "log")
    await alerted(seed, source, stream, "killed for memory", hard_rule=True)
    obs = await seed.observation(source, stream, "restart_loop")
    await alert(seed, obs, now - 5 * DAY)
    host = await seed.observation(source, None, "unreachable")
    await alert(seed, host, now - 5 * DAY)
    found = await alerts(engine, now)
    assert sorted(a.tunable for a in found) == [False, False, False, True]
    assert [a.stream_id for a in found if a.issue_id == host] == [None]
    tunable = await alerts(engine, now, tunable_only=True)
    assert [a.tunable for a in tunable] == [True]


async def test_only_the_window_and_the_streams_asked_for_are_read(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    other = await seed.stream(source, "db")
    old = await seed.issue(source, stream, "old")
    await alert(seed, old, now - 40 * DAY)
    await alerted(seed, source, stream, "new")
    await alerted(seed, source, other, "elsewhere")
    assert len(await alerts(engine, now)) == 2
    assert len(await alerts(engine, now, days=60)) == 3
    assert [a.stream_id for a in await alerts(engine, now, stream_ids=[other])] == [other]


async def test_what_the_owner_did_after_the_window_ended_is_not_read(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "muted", now - 4 * DAY, by="owner")
    async with engine.connect() as conn:
        [found] = await read_alerts(conn, now - 30 * DAY, now - 4 * DAY - 1)
    assert found.outcome == "needed"


def test_mostly_quietened_is_three_alerts_or_more_and_four_in_five() -> None:
    assert mostly_quietened(3, 3)
    assert mostly_quietened(5, 4)
    assert not mostly_quietened(2, 2)
    assert not mostly_quietened(5, 3)
    assert not mostly_quietened(0, 0)


async def test_a_hub_that_sent_nothing_has_an_empty_card(engine: AsyncEngine, now: int) -> None:
    found = await card(engine, now)
    assert (found.alerts, found.needed, found.quietened, found.cleared) == (0, 0, 0, 0)
    assert found.services == []
    assert found.raised == 0
    assert [w.alerts for w in found.weeks] == [0] * 8


async def test_the_card_counts_each_alert_once_by_what_became_of_it(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    for n in range(3):
        await quietened(seed, source, stream, f"cache pruned {n}")
    await cleared(seed, source, stream, "upstream timed out")
    await alerted(seed, source, stream, "disk full")
    await seed.issue(source, stream, "never alerted")
    found = await card(engine, now)
    assert (found.days, found.kept_days) == (30, 90)
    assert (found.alerts, found.needed, found.quietened, found.cleared) == (5, 1, 3, 1)
    assert found.raised == 6


async def test_the_period_bounds_the_totals_and_the_rows(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    old = await seed.issue(source, stream, "old", first_seen_ms=now - 21 * DAY)
    await alert(seed, old, now - 20 * DAY)
    await alerted(seed, source, stream, "new")
    week = await card(engine, now, days=7)
    assert (week.alerts, week.raised) == (1, 1)
    assert [s.alerts for s in week.services] == [1]
    month = await card(engine, now)
    assert (month.alerts, month.raised) == (2, 2)


async def test_a_service_is_a_stream_named_with_its_host(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    await alerted(seed, source, stream, "disk full")
    found = await row(engine, now)
    assert (found.source.id, found.source.name) == (source, "nas")
    assert found.stream is not None
    assert (found.stream.id, found.stream.name) == (stream, "app")
    assert (found.alerts, found.needed, found.quietened, found.cleared) == (1, 1, 0, 0)
    assert (found.fixed, found.reading, found.pin, found.origin) == (0, "right", None, None)


async def test_a_problem_of_the_host_itself_has_a_row_of_its_own(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    issue = await seed.observation(source, None, "unreachable", hard_rule=True)
    await alert(seed, issue, now - 5 * DAY)
    found = await row(engine, now)
    assert found.stream is None
    assert (found.alerts, found.fixed, found.reading) == (1, 1, "fixed")


async def test_the_rows_come_the_most_quietened_first(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source("nas")
    quiet = await seed.stream(source, "zeta")
    busy = await seed.stream(source, "beta")
    calm = await seed.stream(source, "alpha")
    await quietened(seed, source, quiet, "noise")
    for n in range(2):
        await alerted(seed, source, busy, f"real {n}")
    await alerted(seed, source, calm, "real")
    found = await card(engine, now)
    assert [s.stream.name for s in found.services if s.stream is not None] == [
        "zeta",
        "beta",
        "alpha",
    ]


async def test_the_reading_of_a_service_none_of_whose_alerts_was_quietened_is_right(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    await alerted(seed, *app, "disk full")
    await cleared(seed, *app, "upstream timed out")
    assert (await row(engine, now)).reading == "right"


async def test_some_quietened_is_mixed_and_most_of_three_or_more_is_loud(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    await quietened(seed, source, stream, "noise 0")
    await alerted(seed, source, stream, "real")
    assert (await row(engine, now)).reading == "mixed"
    for n in range(1, 4):
        await quietened(seed, source, stream, f"noise {n}")
    assert (await row(engine, now)).reading == "loud"


async def test_the_reading_is_of_the_alerts_learning_may_tune_alone(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    for n in range(3):
        issue = await alerted(seed, source, stream, f"killed {n}", hard_rule=True)
        await event(seed, issue, "muted", now - 4 * DAY, by="owner")
    found = await row(engine, now)
    assert (found.alerts, found.quietened, found.fixed, found.reading) == (3, 3, 3, "fixed")
    await alerted(seed, source, stream, "disk full")
    found = await row(engine, now)
    assert (found.alerts, found.fixed, found.reading) == (4, 3, "right")


@pytest.mark.parametrize("pin", ["digest", "alert"])
async def test_an_open_calibration_suggestion_is_the_reading(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], pin: str
) -> None:
    source, stream = app
    await quietened(seed, source, stream, "noise")
    await seed.suggestion(
        "calibration", f"stream:{stream}", stream_id=stream, proposal={"pin": pin}
    )
    assert (await row(engine, now)).reading == f"suggested_{pin}"


async def test_a_decided_suggestion_or_one_of_another_kind_is_not_the_reading(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    await quietened(seed, source, stream, "noise")
    await seed.suggestion(
        "calibration",
        f"stream:{stream}",
        stream_id=stream,
        proposal={"pin": "digest"},
        status="dismissed",
    )
    await seed.suggestion("quiet_hours", f"stream:{stream}", stream_id=stream)
    assert (await row(engine, now)).reading == "mixed"


@pytest.mark.parametrize("origin", ["owner", "suggestion"])
async def test_a_pinned_stream_says_so_and_who_pinned_it(
    engine: AsyncEngine, seed: Seed, now: int, origin: str
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "app", pin="digest", pin_origin=origin)
    for n in range(3):
        await quietened(seed, source, stream, f"noise {n}")
    found = await row(engine, now)
    assert (found.reading, found.pin, found.origin) == ("pinned", "digest", origin)


async def test_the_weeks_run_oldest_first_and_end_now(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    recent = await quietened(seed, source, stream, "noise")
    await alert(seed, recent, now - 6 * DAY)
    old = await seed.issue(source, stream, "old")
    await alert(seed, old, now - 50 * DAY)
    found = (await card(engine, now, days=7)).weeks
    assert len(found) == 8
    assert [w.from_ms for w in found] == [now - n * 7 * DAY for n in range(8, 0, -1)]
    assert [(w.alerts, w.quietened) for w in found] == [(1, 0), *[(0, 0)] * 6, (2, 2)]


async def test_an_alert_on_the_edge_of_two_weeks_is_counted_once(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await seed.issue(*app, "edge")
    await alert(seed, issue, now - 7 * DAY)
    found = (await card(engine, now, days=90)).weeks
    assert sum(w.alerts for w in found) == 1
    assert found[-1].alerts == 1


@pytest.mark.parametrize(("kept", "weeks"), [(7, 1), (20, 2), (55, 7), (56, 8), (365, 8)])
async def test_only_the_weeks_whose_history_is_kept_are_shown(
    engine: AsyncEngine, now: int, kept: int, weeks: int
) -> None:
    found = await card(engine, now, kept=kept)
    assert found.kept_days == kept
    assert len(found.weeks) == weeks


@pytest.mark.parametrize("why", ["will_fix", "not_mine"])
async def test_a_mute_that_says_the_owner_is_dealing_with_it_is_no_quietening(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], why: str
) -> None:
    issue = await alerted(seed, *app, "disk full")
    await event(seed, issue, "muted", now - 4 * DAY, by="owner", why=why)
    # The alert was right, and stays so when the problem then stops.
    assert (await only(engine, now)).outcome == "needed"
    await event(seed, issue, "resolved", now - 3 * DAY)
    assert (await only(engine, now)).outcome == "needed"


@pytest.mark.parametrize("why", ["expected", "noise", None])
async def test_a_mute_for_any_other_reason_is_a_quietening(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int], why: str | None
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    detail = {} if why is None else {"why": why}
    await event(seed, issue, "muted", now - 4 * DAY, by="owner", **detail)
    assert (await only(engine, now)).outcome == "quietened"


async def test_a_later_plain_mute_still_quietens_after_one_that_did_not(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "muted", now - 4 * DAY, by="owner", why="will_fix")
    await event(seed, issue, "muted", now - 3 * DAY, by="owner", why="noise")
    assert (await only(engine, now)).outcome == "quietened"


async def test_an_ignore_is_a_quietening_whatever_it_says(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    issue = await alerted(seed, *app, "cache pruned")
    await event(seed, issue, "ignored", now - 4 * DAY, by="owner", why="not_mine")
    assert (await only(engine, now)).outcome == "quietened"


async def test_an_alert_asked_about_afterwards_is_looked_into_and_keeps_its_outcome(
    engine: AsyncEngine, seed: Seed, now: int, app: tuple[int, int]
) -> None:
    source, stream = app
    asked = await alerted(seed, source, stream, "disk full")
    before = await alerted(seed, source, stream, "disk slow")
    for issue_id, at_ms in ((asked, now - 4 * DAY), (before, now - 6 * DAY)):
        thread = await seed.insert(
            schema.conversations,
            issue_id=issue_id,
            member_ids=[issue_id],
            data="{}",
            privacy="standard",
            hidden={},
            model="synthetic-model",
            created_ms=at_ms,
            updated_ms=at_ms,
        )
        await seed.insert(
            schema.conversation_turns,
            conversation_id=thread,
            role="owner",
            text="Why?",
            at_ms=at_ms,
        )
    found = await card(engine, now)
    # Asked before its alert was sent, the other was not looked into after it.
    assert (found.alerts, found.looked_into, found.needed) == (2, 1, 2)
