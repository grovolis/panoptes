"""The calibration producer, which suggests pinning a stream to the digest or to alert from what
the owner does with its alerts, and its applier."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.calibration import CALIBRATION, KIND, _tally, offer_now
from panoptes.store import actions
from panoptes.store.housekeeping import housekeep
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
    dismiss,
    end_trial,
    get,
    keep,
    undo,
)
from seed import DAY, MIN, H, Seed

STALE = (
    "What this was based on has changed since it was suggested, so the pin has been left as it is."
)
SKIPPED = (
    "Calibration needs 30 days of history. Keep a resolved issue's history for at least 30 days "
    "on the Watching page."
)

WAITING = "Calibration starts once it has kept 30 days of history."
SINCE = "learning.calibration_since_ms"


@pytest.fixture
def now(clock: Clock) -> int:
    return clock()


@pytest.fixture
def seed(engine: AsyncEngine, now: int) -> Seed:
    return Seed(engine, now)


async def kept_since(engine: AsyncEngine, since_ms: int | None) -> None:
    """When the hub began keeping 30 days of history, as the nightly run records it."""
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


@pytest.fixture(autouse=True)
async def history(engine: AsyncEngine, now: int) -> None:
    # Most tests are of a hub that has long kept its history.
    await kept_since(engine, now - 30 * DAY)


async def proposed(engine: AsyncEngine, now: int) -> list[Proposed]:
    produced = await CALIBRATION(engine, now)
    assert produced.skipped is None
    return produced.proposed


async def revision(engine: AsyncEngine, suggestion_id: int) -> int:
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
    assert found is not None
    return found.revision


async def planned(seed: Seed, issue_id: int, at_ms: int, role: str = "sent") -> int:
    """An alert the notifier planned, before any channel has delivered it."""
    notification = await seed.notification("alert", at_ms)
    await seed.put(
        schema.notification_issues, notification_id=notification, issue_id=issue_id, role=role
    )
    return notification


async def delivered(seed: Seed, issue_id: int, notification: int, at_ms: int) -> None:
    await event(seed, issue_id, "alert_sent", at_ms, notification_id=notification)


async def alert(seed: Seed, issue_id: int, at_ms: int) -> None:
    """An alert planned and delivered at once."""
    await delivered(seed, issue_id, await planned(seed, issue_id, at_ms), at_ms)


async def event(seed: Seed, issue_id: int, kind: str, at_ms: int, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


async def quieted(
    seed: Seed, source: int, stream: int, title: str, kind: str, **detail: Any
) -> int:
    """An issue that alerted five days ago and that the owner then acted on."""
    issue = await seed.issue(source, stream, title)
    await alert(seed, issue, seed.now_ms - 5 * DAY)
    await event(seed, issue, kind, seed.now_ms - 4 * DAY, by="owner", **detail)
    return issue


async def alerted(seed: Seed, source: int, stream: int, title: str, **values: Any) -> int:
    issue = await seed.issue(source, stream, title, **values)
    await alert(seed, issue, seed.now_ms - 5 * DAY)
    return issue


async def pinned_alert(seed: Seed, source: int, stream: int, title: str) -> int:
    issue = await seed.issue(source, stream, title, pin="alert")
    await event(seed, issue, "pinned", seed.now_ms - 3 * DAY, pin="alert", by="owner")
    return issue


async def stream_pin(engine: AsyncEngine, stream: int) -> tuple[str | None, str | None]:
    s = schema.streams.c
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(s.pin, s.pin_origin).where(s.id == stream))).one()
    return row.pin, row.pin_origin


async def offered(engine: AsyncEngine, seed: Seed, now: int) -> tuple[int, int, int]:
    """A stream quieted three times, and its suggestion stored as the nightly run stores it."""
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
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


async def test_three_quieted_alerts_suggest_the_digest(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted", until_ms=now + DAY)
    await quieted(seed, source, stream, "b", "muted")
    await quieted(seed, source, stream, "c", "ignored")
    [only] = await proposed(engine, now)
    assert only.dedupe_key == f"stream:{stream}"
    assert (only.source_id, only.stream_id) == (source, stream)
    assert only.proposal == {"pin": "digest"}
    assert only.evidence == {
        "stream_id": stream,
        "pin_before": None,
        "origin_before": None,
        "alerts": 3,
        "muted": 2,
        "ignored": 1,
        "lowered": 0,
    }
    assert only.strength == 3
    assert only.title == "Send the log issues of app to the digest only"
    assert only.why == "3 alerts in 30 days; after 3 of them you muted or ignored the issue."


async def test_the_tally_counts_only_what_falls_in_the_window_it_is_given(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await alert(seed, await seed.issue(source, stream, "old"), now - 10 * DAY)
    await alert(seed, await seed.issue(source, stream, "new"), now - 2 * DAY)
    async with engine.connect() as conn:
        assert (await _tally(conn, now))[stream].alerts == 2
        assert (await _tally(conn, now, since_ms=now - 7 * DAY))[stream].alerts == 1


async def test_the_share_is_at_least_80_percent(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    enough = await seed.stream(source, "enough")
    short = await seed.stream(source, "short")
    for n in range(4):
        await quieted(seed, source, enough, f"enough {n}", "muted")
    await alerted(seed, source, enough, "enough left")
    for n in range(3):
        await quieted(seed, source, short, f"short {n}", "muted")
    await alerted(seed, source, short, "short left 1")
    await alerted(seed, source, short, "short left 2")
    [only] = await proposed(engine, now)
    assert only.stream_id == enough
    assert only.why == "5 alerts in 30 days; after 4 of them you muted the issue."


async def test_two_alerts_are_not_enough(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "ignored")
    assert await proposed(engine, now) == []


async def test_each_alert_of_an_issue_counts(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "a")
    for days in (9, 7, 5):
        await alert(seed, issue, now - days * DAY)
        await event(seed, issue, "muted", now - days * DAY + MIN, by="owner")
    await planned(seed, issue, now - 3 * DAY, role="cool_down")
    [only] = await proposed(engine, now)
    assert (only.evidence["alerts"], only.evidence["muted"]) == (3, 3)


async def test_one_mute_after_three_alerts_is_said_truthfully(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "a")
    for days in (9, 7, 5):
        await alert(seed, issue, now - days * DAY)
    await event(seed, issue, "muted", now - 4 * DAY, by="owner")
    [only] = await proposed(engine, now)
    assert (only.evidence["alerts"], only.evidence["muted"]) == (3, 3)
    assert only.why == "3 alerts in 30 days; after 3 of them you muted the issue."


async def test_hard_rules_and_observations_are_not_counted(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    hard = await seed.issue(source, stream, "crash", hard_rule=True)
    await alert(seed, hard, now - 5 * DAY)
    await event(seed, hard, "muted", now - 4 * DAY, by="owner")
    observation = await seed.observation(source, stream, "restarts")
    await alert(seed, observation, now - 5 * DAY)
    await event(seed, observation, "ignored", now - 4 * DAY, by="owner")
    assert await proposed(engine, now) == []
    # And they do not dilute the share either.
    await quieted(seed, source, stream, "c", "muted")
    await alerted(seed, source, stream, "crash 2", hard_rule=True)
    await alerted(seed, source, stream, "crash 3", hard_rule=True)
    [only] = await proposed(engine, now)
    assert only.evidence["alerts"] == 3


async def test_an_action_before_the_alert_does_not_count(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    early = await alerted(seed, source, stream, "c")
    await event(seed, early, "muted", now - 6 * DAY, by="owner")
    assert await proposed(engine, now) == []


async def test_an_alert_never_delivered_does_not_count(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    undelivered = await seed.issue(source, stream, "c")
    notification = await planned(seed, undelivered, now - 5 * DAY)
    await event(seed, undelivered, "muted", now - 4 * DAY, by="owner")
    assert await proposed(engine, now) == []
    await delivered(seed, undelivered, notification, now - 5 * DAY + H)
    [only] = await proposed(engine, now)
    assert only.evidence["alerts"] == 3


async def test_a_mute_before_the_delivery_does_not_count(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    late = await seed.issue(source, stream, "c")
    notification = await planned(seed, late, now - 5 * DAY)
    await event(seed, late, "muted", now - 5 * DAY + MIN, by="owner")
    await delivered(seed, late, notification, now - 5 * DAY + H)
    assert await proposed(engine, now) == []


async def test_alerts_older_than_30_days_are_not_counted(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    old = await seed.issue(source, stream, "c")
    await alert(seed, old, now - 30 * DAY - 1)
    await event(seed, old, "muted", now - 29 * DAY, by="owner")
    assert await proposed(engine, now) == []
    await alert(seed, old, now - 30 * DAY)
    [only] = await proposed(engine, now)
    assert only.evidence["alerts"] == 3


async def test_a_pin_lower_counts_and_is_named(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "pinned", pin="digest")
    await quieted(seed, source, stream, "c", "pinned", pin="ignore")
    raised = await quieted(seed, source, stream, "d", "pinned", pin="alert")
    assert await proposed(engine, now) == []
    await event(seed, raised, "ignored", now - 2 * DAY, by="owner")
    [only] = await proposed(engine, now)
    assert only.evidence == {
        "stream_id": stream,
        "pin_before": None,
        "origin_before": None,
        "alerts": 4,
        "muted": 1,
        "ignored": 1,
        "lowered": 2,
    }
    assert only.why == (
        "4 alerts in 30 days; after 4 of them you muted, ignored or lowered the pin of the issue."
    )


async def test_one_pin_lower_is_named_alone(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(2):
        await quieted(seed, source, stream, f"m {n}", "muted")
    await quieted(seed, source, stream, "p", "pinned", pin="digest")
    [only] = await proposed(engine, now)
    assert "after 3 of them you muted or lowered the pin of the issue." in only.why


async def test_a_pin_without_a_by_is_the_owners_and_a_suggestions_is_not(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await quieted(seed, source, stream, "a", "muted")
    await quieted(seed, source, stream, "b", "muted")
    older = await alerted(seed, source, stream, "c")
    await event(seed, older, "pinned", now - 4 * DAY, pin="digest", by="suggestion")
    assert await proposed(engine, now) == []
    await event(seed, older, "pinned", now - 3 * DAY, pin="digest")
    [only] = await proposed(engine, now)
    assert only.evidence["lowered"] == 1


async def test_two_issues_pinned_to_alert_suggest_alert(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await pinned_alert(seed, source, stream, "a")
    cleared = await seed.issue(source, stream, "cleared")
    await event(seed, cleared, "pinned", now - 3 * DAY, pin="alert", by="owner")
    await event(seed, cleared, "pinned", now - 2 * DAY, pin=None, by="owner")
    assert await proposed(engine, now) == []
    await pinned_alert(seed, source, stream, "b")
    [only] = await proposed(engine, now)
    assert only.dedupe_key == f"stream:{stream}"
    assert (only.source_id, only.stream_id) == (source, stream)
    assert only.proposal == {"pin": "alert"}
    assert only.evidence == {
        "stream_id": stream,
        "pin_before": None,
        "origin_before": None,
        "pinned": 2,
    }
    assert only.strength == 2
    assert only.title == "Alert on every log issue from app"
    assert only.why == "You pinned 2 of its issues to alert in the last 30 days."


async def test_an_alert_pin_out_of_the_window_or_on_a_hard_rule_does_not_count(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await pinned_alert(seed, source, stream, "a")
    old = await seed.issue(source, stream, "old", pin="alert")
    await event(seed, old, "pinned", now - 31 * DAY, pin="alert", by="owner")
    hard = await seed.issue(source, stream, "crash", pin="alert", hard_rule=True)
    await event(seed, hard, "pinned", now - 3 * DAY, pin="alert", by="owner")
    assert await proposed(engine, now) == []


async def test_an_owner_pin_is_never_overruled(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    for pin in ("alert", "digest", "ignore"):
        quiet = await seed.stream(source, f"quiet {pin}", pin=pin)
        for n in range(3):
            await quieted(seed, source, quiet, f"{pin} {n}", "muted")
        loud = await seed.stream(source, f"loud {pin}", pin=pin)
        await pinned_alert(seed, source, loud, f"{pin} a")
        await pinned_alert(seed, source, loud, f"{pin} b")
    assert await proposed(engine, now) == []


async def test_a_suggested_pin_can_be_turned_round(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    turned = await seed.stream(source, "turned", pin="digest", pin_origin="suggestion")
    await pinned_alert(seed, source, turned, "a")
    await pinned_alert(seed, source, turned, "b")
    again = await seed.stream(source, "again", pin="digest", pin_origin="suggestion")
    for n in range(3):
        await quieted(seed, source, again, f"again {n}", "muted")
    [only] = await proposed(engine, now)
    assert only.stream_id == turned
    assert only.proposal == {"pin": "alert"}
    assert (only.evidence["pin_before"], only.evidence["origin_before"]) == (
        "digest",
        "suggestion",
    )


async def test_both_at_once_suggest_nothing(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"quiet {n}", "muted")
    await pinned_alert(seed, source, stream, "a")
    await pinned_alert(seed, source, stream, "b")
    assert await proposed(engine, now) == []


async def test_gone_streams_are_left_out(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    quiet = await seed.stream(source, "quiet", gone=True)
    for n in range(3):
        await quieted(seed, source, quiet, f"quiet {n}", "muted")
    loud = await seed.stream(source, "loud", gone=True)
    await pinned_alert(seed, source, loud, "a")
    await pinned_alert(seed, source, loud, "b")
    assert await proposed(engine, now) == []


async def test_a_long_name_is_cut(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "x" * 81)
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    [only] = await proposed(engine, now)
    assert only.title == f"Send the log issues of {'x' * 79}… to the digest only"


async def test_short_retention_skips_with_a_sentence(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 29})
    produced = await CALIBRATION(engine, now)
    assert (produced.skipped, produced.proposed) == (SKIPPED, [])
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 30})
    await kept_since(engine, now - 30 * DAY)
    assert len(await proposed(engine, now)) == 1


async def test_the_retention_of_runs_does_not_matter(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 7})
    assert len(await proposed(engine, now)) == 1


async def test_the_first_night_waits_for_30_days_of_history(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await kept_since(engine, None)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    produced = await CALIBRATION(engine, now)
    assert (produced.skipped, produced.proposed) == (WAITING, [])
    assert await since(engine) == now
    produced = await CALIBRATION(engine, now + 30 * DAY - 1)
    assert (produced.skipped, produced.proposed) == (WAITING, [])
    assert await since(engine) == now
    for n in range(3):
        issue = await seed.issue(source, stream, f"later {n}")
        await alert(seed, issue, now + 25 * DAY)
        await event(seed, issue, "muted", now + 26 * DAY, by="owner")
    [only] = await proposed(engine, now + 30 * DAY)
    assert only.stream_id == stream


async def test_lowering_and_raising_retention_starts_the_wait_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    assert len(await proposed(engine, now)) == 1
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 7})
    assert (await CALIBRATION(engine, now)).skipped == SKIPPED
    assert await since(engine) is None
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 30})
    produced = await CALIBRATION(engine, now + 1)
    assert (produced.skipped, produced.proposed) == (WAITING, [])
    assert await since(engine) == now + 1


async def test_history_pruned_before_retention_was_raised_suggests_nothing(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    # Five alerts, of which the owner quieted three; the two unanswered ones were of issues
    # resolved ten days ago, whose events a seven-day retention deletes.
    await kept_since(engine, None)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    for n in range(2):
        await alerted(
            seed, source, stream, f"left {n}", status="resolved", resolved_ms=now - 10 * DAY
        )
    assert (await CALIBRATION(engine, now)).skipped == WAITING
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 7})
    assert (await CALIBRATION(engine, now)).skipped == SKIPPED
    await housekeep(engine, now)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 30})
    produced = await CALIBRATION(engine, now + DAY)
    assert (produced.skipped, produced.proposed) == (WAITING, [])


@pytest.mark.parametrize("kept_for", [30 * DAY - 1, None])
async def test_accept_refuses_until_30_days_of_history_were_kept(
    engine: AsyncEngine, seed: Seed, now: int, kept_for: int | None
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    await kept_since(engine, None if kept_for is None else now - kept_for)
    await refused(engine, suggestion_id, now)
    assert await stream_pin(engine, stream) == (None, None)


async def test_accept_sets_a_suggested_pin_and_undo_puts_back_the_old(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert decided.outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == ("digest", "suggestion")
    c = schema.stream_changes.c
    async with engine.connect() as conn:
        changes = list(
            await conn.execute(
                sa.select(c.kind, c.detail).where(c.stream_id == stream).order_by(c.id)
            )
        )
    assert [tuple(row) for row in changes] == [
        ("pinned", {"pin": "digest", "from": None, "by": "suggestion"})
    ]
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert undone.outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == (None, None)


async def test_undo_puts_back_an_earlier_suggested_pin(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin="suggestion")
    await pinned_alert(seed, source, stream, "a")
    await pinned_alert(seed, source, stream, "b")
    [only] = await proposed(engine, now)
    suggestion_id = await seed.suggestion(
        KIND, only.dedupe_key, proposal=only.proposal, evidence=only.evidence
    )
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == ("alert", "suggestion")
    assert (
        await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    ).outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == ("digest", "suggestion")


async def test_accept_refuses_when_the_pin_changed(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    async with engine.begin() as conn:
        await actions.set_stream_pin(conn, stream, "ignore", now)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now + 1)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "Its pin has been changed since this was suggested.",
    )
    assert await stream_pin(engine, stream) == ("ignore", "owner")


async def test_accept_refuses_a_gone_or_deleted_stream(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    await seed.update(schema.streams, stream, gone=True)
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This stream is no longer there.",
    )
    assert await stream_pin(engine, stream) == (None, None)

    # Not tied to the stream, since deleting a stream deletes the suggestions about it.
    loose = await seed.suggestion(
        KIND,
        "stream:loose",
        proposal={"pin": "digest"},
        evidence={"stream_id": stream, "pin_before": None, "origin_before": None},
    )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream))
    decided = await accept(engine, loose, await revision(engine, loose), now)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This stream is no longer there.",
    )


async def test_undo_refuses_when_the_pin_changed_since(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    assert (
        await accept(engine, suggestion_id, await revision(engine, suggestion_id), now)
    ).outcome is Outcome.DONE
    async with engine.begin() as conn:
        await actions.set_stream_pin(conn, stream, "alert", now + 1)
    decided = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 2)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "Its pin has been changed since, so it has been left as it is.",
    )
    assert await stream_pin(engine, stream) == ("alert", "owner")


async def test_undo_refuses_once_a_later_suggestion_set_the_same_pin(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, first = await offered(engine, seed, now)
    assert (await accept(engine, first, await revision(engine, first), now)).outcome is Outcome.DONE
    async with engine.begin() as conn:
        await actions.set_stream_pin(conn, stream, None, now + 1)
    [again] = await proposed(engine, now + 2)
    second = await seed.suggestion(
        KIND, "stream:again", proposal=again.proposal, evidence=again.evidence, stream_id=stream
    )
    assert (
        await accept(engine, second, await revision(engine, second), now + 2)
    ).outcome is Outcome.DONE
    decided = await undo(engine, first, await revision(engine, first), now + 3)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "Its pin has been changed since, so it has been left as it is.",
    )
    assert await stream_pin(engine, stream) == ("digest", "suggestion")
    async with engine.connect() as conn:
        found = await get(conn, second)
    assert found is not None and found.status is Status.ACCEPTED


async def test_undo_refuses_a_deleted_stream(engine: AsyncEngine, seed: Seed, now: int) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin="suggestion")
    # Not tied to the stream, since deleting a stream deletes the suggestions about it.
    loose = await seed.suggestion(
        KIND,
        "stream:loose",
        status="accepted",
        decided_ms=now,
        proposal={"pin": "digest"},
        evidence={"stream_id": stream, "pin_before": None, "origin_before": None},
        applied={"pin": None, "origin": None},
    )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == stream))
    decided = await undo(engine, loose, await revision(engine, loose), now + 1)
    assert (decided.outcome, decided.sentence) == (
        Outcome.NOT_APPLICABLE,
        "This can no longer be undone.",
    )


async def refused(engine: AsyncEngine, suggestion_id: int, now_ms: int) -> None:
    decided = await accept(engine, suggestion_id, await revision(engine, suggestion_id), now_ms)
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, STALE)


async def test_accept_refuses_once_the_alerts_have_aged_out(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    # The alerts were five days old when it was suggested.
    await refused(engine, suggestion_id, now + 25 * DAY + 1)
    assert await stream_pin(engine, stream) == (None, None)


async def test_accept_refuses_when_the_owner_has_since_asked_for_alerts(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source, stream, suggestion_id = await offered(engine, seed, now)
    await pinned_alert(seed, source, stream, "a")
    await pinned_alert(seed, source, stream, "b")
    await refused(engine, suggestion_id, now)
    assert await stream_pin(engine, stream) == (None, None)


async def test_accept_refuses_once_retention_is_under_30_days(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_resolved_days": 29})
    await refused(engine, suggestion_id, now)
    assert await stream_pin(engine, stream) == (None, None)


async def test_accept_refuses_an_alert_pin_when_an_issue_pin_was_cleared(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    first = await pinned_alert(seed, source, stream, "a")
    await pinned_alert(seed, source, stream, "b")
    [only] = await proposed(engine, now)
    suggestion_id = await seed.suggestion(
        KIND, only.dedupe_key, proposal=only.proposal, evidence=only.evidence, stream_id=stream
    )
    async with engine.begin() as conn:
        assert await actions.set_pin(conn, first, None, now)
    await refused(engine, suggestion_id, now + 1)
    assert await stream_pin(engine, stream) == (None, None)


def test_registered() -> None:
    assert CALIBRATION in registry.producers(BOX)
    assert KIND in APPLIERS


async def on_trial(engine: AsyncEngine, seed: Seed, now: int) -> tuple[int, int]:
    """A stream Panoptes sent to the digest alone, on trial for two weeks."""
    _, stream, suggestion_id = await offered(engine, seed, now)
    decided = await accept(
        engine, suggestion_id, 0, now, by=PANOPTES, trial_until_ms=now + 14 * DAY
    )
    assert decided.outcome is Outcome.DONE
    return stream, suggestion_id


async def standing(engine: AsyncEngine, suggestion_id: int) -> bool:
    applier = APPLIERS[KIND]
    assert isinstance(applier, TrialApplier)
    async with engine.connect() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None and found.applied is not None
        return await applier.standing(conn, found, found.applied)


async def test_a_pin_panoptes_set_alone_on_trial_is_marked_as_one(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    assert await stream_pin(engine, stream) == ("digest", "trial")
    assert await standing(engine, suggestion_id)


async def test_the_owners_acceptance_is_no_trial(engine: AsyncEngine, seed: Seed, now: int) -> None:
    _, stream, suggestion_id = await offered(engine, seed, now)
    assert (await accept(engine, suggestion_id, 0, now)).outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == ("digest", "suggestion")


async def test_keeping_a_trial_makes_its_pin_a_suggestion_the_owner_accepted(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    kept = await keep(engine, suggestion_id, await revision(engine, suggestion_id), now + DAY)
    assert kept.outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == ("digest", "suggestion")
    # Still the same change, so Undo takes it back.
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + 2 * DAY)
    assert undone.outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == (None, None)


async def test_keeping_a_trial_binds_an_issue_that_had_got_worse_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    async with engine.connect() as conn:
        source_id = await conn.scalar(
            sa.select(schema.streams.c.source_id).where(schema.streams.c.id == stream)
        )
    assert source_id is not None
    worse = await seed.issue(
        source_id,
        stream,
        "worse",
        status="open",
        escalated_ms=now - H,
        severity="alert",
        verdict={"base": "alert"},
    )
    await keep(engine, suggestion_id, await revision(engine, suggestion_id), now + DAY)
    async with engine.connect() as conn:
        severity = await conn.scalar(
            sa.select(schema.issues.c.severity).where(schema.issues.c.id == worse)
        )
    assert severity == "digest"


async def test_undoing_a_trial_takes_the_pin_back(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    undone = await undo(engine, suggestion_id, await revision(engine, suggestion_id), now + DAY)
    assert undone.outcome is Outcome.DONE
    assert undone.suggestion is not None and undone.suggestion.status is Status.DISMISSED
    assert await stream_pin(engine, stream) == (None, None)


async def test_a_trial_that_got_worse_takes_the_pin_back(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    async with engine.begin() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None
        ended = await end_trial(conn, found, TrialEnd.WORSE, now + DAY)
    assert ended.outcome is Outcome.DONE
    assert await stream_pin(engine, stream) == (None, None)


@pytest.mark.parametrize("pin", ["alert", "digest", None])
async def test_a_pin_the_owner_set_by_hand_is_no_longer_the_trials(
    engine: AsyncEngine, seed: Seed, now: int, pin: str | None
) -> None:
    stream, suggestion_id = await on_trial(engine, seed, now)
    async with engine.begin() as conn:
        await actions.set_stream_pin(conn, stream, pin, now + H)
    assert not await standing(engine, suggestion_id)
    async with engine.begin() as conn:
        found = await get(conn, suggestion_id)
        assert found is not None
        ended = await end_trial(conn, found, TrialEnd.WORSE, now + DAY)
    assert ended.suggestion is not None and ended.suggestion.trial_end == "changed"
    # What the owner chose stands.
    assert await stream_pin(engine, stream) == (pin, None if pin is None else "owner")


async def test_a_stream_on_trial_is_not_proposed_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await on_trial(engine, seed, now)
    assert await proposed(engine, now + DAY) == []


async def test_undo_never_puts_back_a_pin_whose_trial_the_change_ended(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    stream, trial = await on_trial(engine, seed, now)
    louder = await seed.suggestion(
        KIND,
        f"stream:{stream}:alert",
        proposal={"pin": "alert"},
        evidence={"stream_id": stream, "pin_before": "digest", "origin_before": "trial"},
        stream_id=stream,
    )
    async with engine.begin() as conn:
        found = await get(conn, louder)
        assert found is not None
        pinned = await actions.set_stream_pin(conn, stream, "alert", now + H, origin="suggestion")
        assert pinned is not None
        applied = {"pin": "digest", "origin": "trial", "change_id": pinned.change_id}
        await APPLIERS[KIND].undo(conn, found, applied, now + 2 * H)
    # The trial ended when its pin was replaced, so nothing is left to end a pin put back.
    assert await stream_pin(engine, stream) == (None, None)
    assert not await standing(engine, trial)


async def offered_now(engine: AsyncEngine, stream: int, now: int) -> Any:
    async with engine.begin() as conn:
        return await offer_now(conn, stream, now)


async def test_the_offer_is_made_the_moment_the_owners_action_makes_it_true(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    # No month of kept history yet: the nightly producer would still be waiting.
    await kept_since(engine, None)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(2):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    assert await offered_now(engine, stream, now) is None
    await quieted(seed, source, stream, "issue 2", "muted")
    found = await offered_now(engine, stream, now)
    assert found is not None
    assert (found.kind, found.status, found.proposal) == (KIND, Status.OPEN, {"pin": "digest"})
    assert found.title == "Send the log issues of app to the digest only"
    assert found.why == "3 alerts in 30 days; after 3 of them you muted the issue."
    assert found.evidence["in_context"] is True
    assert (found.source_id, found.stream_id) == (source, stream)
    # Asked again after another mute, it is the same card and not a second.
    again = await offered_now(engine, stream, now + MIN)
    assert again is not None and again.id == found.id


async def test_the_owner_accepts_the_offer_without_the_wait_for_a_month_of_history(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    await kept_since(engine, None)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    found = await offered_now(engine, stream, now)
    assert found is not None
    decided = await accept(engine, found.id, found.revision, now + MIN)
    assert decided.outcome is Outcome.DONE
    # The owner's own acceptance: for good, and no trial.
    assert await stream_pin(engine, stream) == ("digest", "suggestion")


async def test_a_suggestion_the_night_made_still_waits_for_the_history(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    _, _, suggestion_id = await offered(engine, seed, now)
    await kept_since(engine, None)
    decided = await accept(engine, suggestion_id, 0, now)
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, STALE)


async def test_no_offer_where_the_producer_would_make_none(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    for name, values in (
        ("owners", {"pin": "alert"}),
        ("already", {"pin": "digest", "pin_origin": "suggestion"}),
        ("on trial", {"pin": "digest", "pin_origin": "trial"}),
        ("gone", {"gone": True}),
    ):
        stream = await seed.stream(source, name, **values)
        for n in range(3):
            await quieted(seed, source, stream, f"{name} {n}", "muted")
        assert await offered_now(engine, stream, now) is None, name
    both = await seed.stream(source, "both")
    for n in range(3):
        await quieted(seed, source, both, f"both {n}", "muted")
    for n in range(2):
        await pinned_alert(seed, source, both, f"wanted {n}")
    # Quietened and asked for more at once: neither is the safer guess.
    assert await offered_now(engine, both, now) is None
    assert await offered_now(engine, 999, now) is None


async def test_just_this_once_is_remembered_and_the_offer_is_not_made_again(
    engine: AsyncEngine, seed: Seed, now: int
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(3):
        await quieted(seed, source, stream, f"issue {n}", "muted")
    found = await offered_now(engine, stream, now)
    assert found is not None
    async with engine.begin() as conn:
        await dismiss(conn, found.id, found.revision, now + MIN)
    assert await offered_now(engine, stream, now + DAY) is None
    assert await offered_now(engine, stream, now + 89 * DAY) is None
