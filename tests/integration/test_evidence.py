"""What the hub knows that suggests an issue matters, read before the owner quietens it."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store.evidence import Evidence, covered, read_evidence
from seed import DAY, MIN, H, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def event(seed: Seed, issue: int, at_ms: int, kind: str, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue, at_ms=at_ms, type=kind, detail=detail)


async def told(seed: Seed, issue: int, **how: Any) -> Evidence:
    async with seed.engine.connect() as conn:
        return (await read_evidence(conn, [issue], now_ms=seed.now_ms, **how))[issue]


async def place(seed: Seed, title: str = "WARN retrying", **values: Any) -> tuple[int, int, int]:
    source = await seed.source("web-1")
    stream = await seed.stream(source, "caddy")
    onset = seed.now_ms - 3 * DAY
    issue = await seed.issue(
        source,
        stream,
        title,
        **(
            {
                "status": "open",
                "first_seen_ms": onset,
                "onset_ms": onset,
                "episode_started_ms": onset,
            }
            | values
        ),
    )
    return source, stream, issue


async def test_an_issue_with_nothing_to_it(seed: Seed) -> None:
    _, _, issue = await place(seed)
    found = await told(seed, issue)
    assert not found.matters
    assert (found.alerts, found.outages, found.beside, found.worse) == (None, None, None, None)
    assert (found.days_seen, found.returns) == (0, 0)


async def test_no_such_issue_is_left_out(seed: Seed) -> None:
    async with seed.engine.connect() as conn:
        assert await read_evidence(conn, [404], now_ms=seed.now_ms) == {}
        assert await read_evidence(conn, [], now_ms=seed.now_ms) == {}


async def test_what_it_did_before(seed: Seed) -> None:
    _, _, issue = await place(seed, hard_rule=True)
    for days in (40, 2):
        await event(seed, issue, seed.now_ms - days * DAY, "alert_sent")
    await event(seed, issue, seed.now_ms - DAY, "escalated")
    await event(seed, issue, seed.now_ms - 4 * DAY, "resolved", by="owner", why="will_fix")
    await event(seed, issue, seed.now_ms - 3 * DAY, "returned")
    found = await told(seed, issue, noted={issue})
    assert found.alerts is not None and found.worse is not None
    assert (found.alerts.times, found.alerts.latest_ms) == (2, seed.now_ms - 2 * DAY)
    assert found.alerts_30d == 1
    assert (found.worse.times, found.worse.latest_ms) == (1, seed.now_ms - DAY)
    assert found.always_raised and found.will_fix and found.fix_noted
    assert found.returns == 1
    assert found.matters


async def test_an_assistants_words_are_not_the_owners(seed: Seed) -> None:
    _, _, issue = await place(seed)
    await event(seed, issue, seed.now_ms - DAY, "resolved", by="assistant", why="will_fix")
    assert not (await told(seed, issue)).matters


async def test_the_days_it_was_seen_on(seed: Seed) -> None:
    _, _, issue = await place(seed)
    for back in (1 * H, 2 * H, 3 * DAY, 20 * DAY):
        hour = seed.now_ms - back
        await seed.put(schema.issue_hours, issue_id=issue, hour_ms=hour - hour % H, count=1)
    found = await told(seed, issue)
    # Two hours of one stretch of 24, one three days back, and one before the fortnight.
    assert found.days_seen == 2


async def test_a_pass_that_told_of_it_late_is_not_when_it_began(seed: Seed) -> None:
    _, _, issue = await place(seed)
    db = await seed.source("db-1")
    told_ms = seed.now_ms - 3 * DAY + 50 * MIN
    await event(seed, issue, told_ms, "created")
    await seed.insert(schema.outages, source_id=db, start_ms=told_ms, end_ms=told_ms + H)
    assert (await told(seed, issue)).outages is None


async def test_how_near_it_began_to_what_alerted_is_told(seed: Seed) -> None:
    source, stream, issue = await place(seed)
    onset = seed.now_ms - 3 * DAY
    before = await seed.issue(source, stream, "ERROR disk full")
    far = await seed.issue(source, stream, "ERROR upstream")
    story = await seed.insert(schema.stories, began_ms=onset, created_ms=onset)
    for member, gap in ((issue, 0), (before, 55), (far, 61)):
        await seed.put(
            schema.story_members,
            story_id=story,
            issue_id=member,
            onset_ms=onset - gap * MIN,
            joined_by="late",
        )
    await event(seed, far, onset, "alert_sent")
    assert (await told(seed, issue)).beside is None
    await event(seed, before, onset, "alert_sent")
    found = (await told(seed, issue)).beside
    assert found is not None
    assert (found.issue_id, found.together) == (before, False)


async def test_it_began_as_a_host_went_out_of_reach(seed: Seed) -> None:
    _, stream, issue = await place(seed)
    db = await seed.source("db-1")
    onset = seed.now_ms - 3 * DAY
    # Kept a few minutes apart by a window: one beginning.
    for began in (onset + 4 * MIN, seed.now_ms - DAY):
        await seed.insert(
            schema.issue_windows,
            issue_id=issue,
            stream_id=stream,
            onset_ms=began,
            lines=[[began, "WARN retrying"]],
            before=0,
            after=0,
            last_ms=began,
            created_ms=began,
        )
    for start in (onset + 3 * MIN, seed.now_ms - DAY - 5 * MIN, seed.now_ms - 2 * DAY):
        await seed.insert(schema.outages, source_id=db, start_ms=start, end_ms=start + H)
    found = await told(seed, issue)
    assert found.outages is not None
    assert (found.outages.times, found.outages.host) == (2, "db-1")
    assert found.outages.latest_ms == seed.now_ms - DAY


async def test_an_outage_too_far_away_or_of_maintenance_is_no_sign(seed: Seed) -> None:
    _, _, issue = await place(seed)
    db = await seed.source("db-1")
    nas = await seed.source("nas")
    onset = seed.now_ms - 3 * DAY
    await seed.insert(schema.outages, source_id=nas, start_ms=onset + 6 * MIN, end_ms=onset + H)
    await seed.insert(schema.outages, source_id=db, start_ms=onset + MIN, end_ms=onset + H)
    window = await seed.insert(
        schema.maintenance_windows, start_ms=onset, end_ms=onset + H, limit_ms=onset + 2 * H
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=db,
        kind="boot",
        at_ms=onset,
        detected_ms=onset,
        detail={},
    )
    assert (await told(seed, issue)).outages is None


async def test_the_hosts_own_issue_for_being_out_of_reach_says_nothing_of_itself(
    seed: Seed,
) -> None:
    source = await seed.source("db-1")
    onset = seed.now_ms - DAY
    issue = await seed.observation(source, None, "unreachable", onset_ms=onset)
    await seed.insert(schema.outages, source_id=source, start_ms=onset)
    assert (await told(seed, issue)).outages is None


async def test_it_began_with_something_that_alerted(seed: Seed) -> None:
    source, stream, issue = await place(seed)
    onset = seed.now_ms - 3 * DAY
    other = await seed.issue(source, stream, "ERROR disk full", topic="Disk full")
    calm = await seed.issue(source, stream, "WARN slow")
    for began, alerted in ((onset, True), (onset + DAY, False)):
        story = await seed.insert(schema.stories, began_ms=began, created_ms=began)
        for member in (issue, other, calm):
            await seed.put(
                schema.story_members,
                story_id=story,
                issue_id=member,
                onset_ms=began,
                joined_by="together",
            )
        if alerted:
            await event(seed, other, began + 10 * MIN, "alert_sent")
    # Long after they began, so not of that time.
    await event(seed, calm, onset + DAY + 30 * H, "alert_sent")
    found = await told(seed, issue)
    assert found.beside is not None
    assert (found.beside.times, found.beside.issue_id) == (1, other)
    assert found.beside.name == "Disk full"
    assert found.beside.together
    # Its own alert is told as its own.
    theirs = await told(seed, other)
    assert theirs.beside is None and theirs.alerts is not None


async def test_what_a_rule_covers_with_what_matters_first(seed: Seed) -> None:
    source, stream, quiet = await place(seed, "WARN retrying job 1")
    loud = await seed.issue(source, stream, "WARN retrying job 2", status="resolved")
    await event(seed, loud, seed.now_ms - 2 * DAY, "alert_sent")
    by_line = await seed.issue(source, stream, "ERROR upstream", status="open")
    await seed.insert(
        schema.issue_samples, issue_id=by_line, at_ms=seed.now_ms, slot="recent", text="retrying it"
    )
    long_ago = seed.now_ms - 31 * DAY
    await seed.issue(source, stream, "retrying old", last_seen_ms=long_ago, status="resolved")
    await seed.observation(source, stream, "retrying health")
    other = await seed.stream(source, "app")
    elsewhere = await seed.issue(source, other, "retrying elsewhere", status="open")
    async with seed.engine.connect() as conn:
        everywhere = await covered(conn, now_ms=seed.now_ms, pattern="retrying")
        here = await covered(conn, now_ms=seed.now_ms, pattern="retrying", stream_id=stream)
        whole = await covered(conn, now_ms=seed.now_ms, stream_id=other, rule=True)
    assert set(everywhere.ids) == {quiet, loud, by_line, elsewhere}
    assert (everywhere.issues, everywhere.open, everywhere.alerts) == (4, 3, 1)
    assert everywhere.services == ["app on web-1", "caddy on web-1"]
    assert [named.id for named, _ in everywhere.worth] == [loud]
    assert not everywhere.cut_short
    assert set(here.ids) == {quiet, loud, by_line}
    assert whole.ids == [elsewhere]


async def test_the_open_issues_are_read_before_the_resolved(
    seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, stream, _ = await place(seed, "retrying 1", status="resolved")
    still = await seed.issue(source, stream, "retrying 2", status="open")
    from panoptes.store import evidence

    # The clock is read to set the deadline, then before each chunk and each text.
    ticks = iter([0.0, 0.0, 0.0])
    monkeypatch.setattr(evidence, "_monotonic", lambda: next(ticks, 99.0))
    async with seed.engine.connect() as conn:
        found = await covered(conn, now_ms=seed.now_ms, pattern="retrying")
    assert found.ids == [still]
    assert found.cut_short


async def test_a_pin_on_a_service_leaves_an_issue_with_its_own(seed: Seed) -> None:
    source, stream, issue = await place(seed)
    await seed.issue(source, stream, "pinned", pin="alert")
    health = await seed.observation(source, stream, "health")
    async with seed.engine.connect() as conn:
        found = await covered(conn, now_ms=seed.now_ms, stream_id=stream, rule=False)
    assert set(found.ids) == {issue, health}


async def test_a_pattern_that_runs_out_of_time_says_so(
    seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await place(seed)
    from panoptes.pipeline import patterns

    def slow(*_: object) -> bool:
        raise TimeoutError

    monkeypatch.setattr(patterns, "search", slow)
    async with seed.engine.connect() as conn:
        found = await covered(conn, now_ms=seed.now_ms, pattern="retrying")
    assert found.issues == 0 and found.cut_short
