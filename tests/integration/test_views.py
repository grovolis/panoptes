"""What the dashboard and the issue pages read, from rows written straight into the database."""

import dataclasses
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store import views
from panoptes.store.views import (
    MUTED_FOREVER,
    Dashboard,
    Fold,
    IssuePage,
    Need,
    Ref,
    Totals,
    can_wait_issue_ids,
    hosts_fold_key,
    issue_detail,
    issue_row,
    list_issues,
    need_issue_ids,
    read_dashboard,
    read_needs,
    source_states,
)
from panoptes.triage.actions import Action, fits
from seed import DAY, MIN, H, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def dashboard(seed: Seed, day_start_ms: int | None = None) -> Dashboard:
    async with seed.engine.connect() as conn:
        return await read_dashboard(
            conn,
            now_ms=seed.now_ms,
            day_start_ms=seed.now_ms - DAY if day_start_ms is None else day_start_ms,
            interval_seconds=300,
        )


async def test_verdict_is_empty_without_a_source(seed: Seed) -> None:
    d = await dashboard(seed)
    assert d.verdict.state == "empty"
    assert (d.verdict.sources, d.verdict.streams, d.verdict.needs) == (0, 0, 0)
    assert d.sources == [] and d.needs == [] and d.activity == []


async def test_verdict_is_reading_until_the_first_run_finishes(seed: Seed) -> None:
    source = await seed.source()
    await seed.stream(source, "app")
    d = await dashboard(seed)
    assert d.verdict.state == "reading"
    assert (d.verdict.last_run_ms, d.verdict.next_run_ms) == (None, None)
    # Even with something wrong already stored, the verdict waits for a finished run.
    await seed.issue(source, None, "ERROR left over")
    assert (await dashboard(seed)).verdict.state == "reading"
    await seed.run(seed.now_ms - MIN, finished_ms=None)
    assert (await dashboard(seed)).verdict.state == "reading"


async def test_verdict_is_quiet_after_a_run_with_nothing_wrong(seed: Seed) -> None:
    source = await seed.source()
    await seed.stream(source, "app")
    started = seed.now_ms - 2 * MIN
    await seed.run(started)
    v = (await dashboard(seed)).verdict
    assert v.state == "quiet"
    assert (v.needs, v.streams, v.sources) == (0, 1, 1)
    assert v.last_run_ms == started + 2_000
    assert v.next_run_ms == started + 300_000
    assert v.learning == []


async def test_a_disabled_source_is_not_watching(seed: Seed) -> None:
    source = await seed.source(enabled=False)
    await seed.stream(source, "app")
    await seed.issue(source, None, "ERROR from before it was turned off")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert d.verdict.state == "empty"
    assert d.needs == []
    assert [s.state for s in d.sources] == ["off"]


async def test_unreachable_source_is_attention_and_listed_first(seed: Seed) -> None:
    near = await seed.source("near")
    far = await seed.source(
        "far", unreachable_since_ms=seed.now_ms - 3 * MIN, last_error="Docker refused."
    )
    stream = await seed.stream(near, "app")
    await seed.observation(near, stream, "restart_loop", hard_rule=True, status="open")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert d.verdict.state == "attention" and d.verdict.needs == 2
    first = d.needs[0]
    assert first.reason == "unreachable"
    assert (first.source.id, first.source.name, first.stream) == (far, "far", None)
    assert first.issue_id is None
    assert first.since_ms == seed.now_ms - 3 * MIN
    assert first.error == "Docker refused."
    assert [s.state for s in d.sources] == ["attention", "unreachable"]
    assert d.sources[1].error == "Docker refused."


async def test_a_stream_that_could_not_be_read_needs_attention(seed: Seed) -> None:
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 3 * MIN, last_error="Gone.")
    near = await seed.source("near")
    off = await seed.source("off", enabled=False)
    app = await seed.stream(near, "app")
    broken = await seed.stream(
        near, "broken", last_listed_ms=seed.now_ms - 4 * MIN, last_error="The log broke off."
    )
    # An ignored or vanished stream is not read anyway, and a source turned off is not watched.
    await seed.stream(near, "skipped", ignored=True, last_error="Old.")
    await seed.stream(near, "old", gone=True, last_error="Old.")
    await seed.stream(off, "elsewhere", last_error="Old.")
    # While its source is out of reach, the source's own row stands for the stream.
    await seed.stream(far, "behind", last_error="Old.")
    await seed.issue(near, app, "ERROR counted", status="worse", escalated_ms=seed.now_ms - MIN)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert d.verdict.state == "attention" and d.verdict.needs == 3
    assert [n.reason for n in d.needs] == ["unreachable", "unread", "worse"]
    unread = d.needs[1]
    assert unread.title == "The stream could not be read"
    assert (unread.source, unread.stream) == (Ref(near, "near"), Ref(broken, "broken"))
    assert unread.since_ms == seed.now_ms - 4 * MIN
    assert (unread.error, unread.issue_id, unread.muted) == ("The log broke off.", None, False)
    src = {s.name: s for s in d.sources}
    assert src["near"].state == "attention"
    streams = {s.name: s for s in src["near"].streams}
    assert (streams["broken"].state, streams["broken"].error) == ("unread", "The log broke off.")
    assert (streams["app"].error, streams["skipped"].state, streams["old"].state) == (
        None,
        "ignored",
        "gone",
    )


async def test_unread_alone_turns_a_quiet_verdict_to_attention(seed: Seed) -> None:
    source = await seed.source()
    await seed.stream(source, "app", last_error="The log broke off.")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert (d.verdict.state, d.verdict.needs, d.needs_more) == ("attention", 1, 0)
    assert [s.state for s in d.sources] == ["attention"]


async def test_unreachable_past_its_threshold_is_one_row_with_its_issue(seed: Seed) -> None:
    source = await seed.source(unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    issue = await seed.observation(
        source, None, "unreachable", hard_rule=True, title="The host cannot be reached"
    )
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    [row] = d.needs
    assert (row.reason, row.issue_id, row.title) == (
        "unreachable",
        issue,
        "The host cannot be reached",
    )
    assert row.muted is False
    # Muted or pinned to ignore, the host is still not being read: the row stays, and says so.
    await seed.update(schema.issues, issue, muted_until_ms=seed.now_ms + H)
    d = await dashboard(seed)
    assert d.verdict.state == "attention"
    [row] = d.needs
    assert (row.reason, row.issue_id, row.muted) == ("unreachable", issue, True)
    await seed.update(schema.issues, issue, muted_until_ms=None, pin="ignore")
    [row] = (await dashboard(seed)).needs
    assert (row.reason, row.muted) == ("unreachable", False)


async def test_hard_rule_during_learning_is_attention_and_log_issues_are_not(seed: Seed) -> None:
    source = await seed.source(learning_until_ms=seed.now_ms + DAY)
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR while learning", during_learning=True)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert d.verdict.state == "learning" and d.needs == []
    loop = await seed.observation(
        source, stream, "restart_loop", hard_rule=True, during_learning=True
    )
    d = await dashboard(seed)
    assert d.verdict.state == "attention"
    assert [(n.reason, n.issue_id) for n in d.needs] == [("hard_rule", loop)]


async def test_learning_verdict_names_each_learning_source(seed: Seed) -> None:
    until = seed.now_ms + 2 * DAY
    first = await seed.source("first", learning_until_ms=until)
    second = await seed.source("second", learning_until_ms=until + H)
    await seed.source("learnt")
    await seed.source("off", learning_until_ms=until, enabled=False)
    await seed.run(seed.now_ms - MIN)
    v = (await dashboard(seed)).verdict
    assert v.state == "learning"
    assert [(s.source_id, s.name, s.until_ms) for s in v.learning] == [
        (first, "first", until),
        (second, "second", until + H),
    ]


async def test_needs_order_and_exclusions(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    quiet = await seed.stream(source, "cron")
    t = seed.now_ms - 10 * MIN
    silent = await seed.observation(source, quiet, "silent", last_seen_ms=t + 9 * MIN)
    new_warning = await seed.issue(source, stream, "WARNING a", level=30, last_seen_ms=t + 8 * MIN)
    new_old = await seed.issue(source, stream, "ERROR b", level=40, last_seen_ms=t + MIN)
    new_recent = await seed.issue(
        source, stream, "ERROR c", level=40, status="new", last_seen_ms=t + 2 * MIN
    )
    returned = await seed.issue(source, stream, "ERROR d", status="returned", last_seen_ms=t)
    worse = await seed.issue(source, stream, "ERROR e", status="worse", last_seen_ms=t)
    hard = await seed.observation(source, stream, "unhealthy", hard_rule=True, status="open")
    # Left out: resolved, muted for a while or for good, pinned to ignore, open and not worse.
    await seed.issue(source, stream, "ERROR resolved", status="resolved")
    await seed.issue(source, stream, "ERROR muted", muted_until_ms=seed.now_ms + MIN)
    await seed.issue(source, stream, "ERROR muted for good", muted_until_ms=MUTED_FOREVER)
    await seed.issue(source, stream, "ERROR ignored", pin="ignore")
    await seed.issue(source, stream, "ERROR open", status="open")
    # A mute that has lapsed counts again.
    lapsed = await seed.issue(
        source, stream, "ERROR lapsed", muted_until_ms=seed.now_ms - MIN, level=10
    )
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.issue_id for n in d.needs] == [
        hard,
        worse,
        returned,
        new_recent,
        new_old,
        new_warning,
        lapsed,
        silent,
    ]
    assert [n.reason for n in d.needs] == [
        "hard_rule",
        "worse",
        "returned",
        "new",
        "untriaged",
        "untriaged",
        "untriaged",
        "silent",
    ]
    assert d.needs_more == 0 and d.verdict.needs == 8
    row = d.needs[1]
    assert (row.source.name, row.stream is not None and row.stream.name) == ("nas", "app")
    assert (row.level, row.count, row.error) == (40, 1, None)
    states = {s.name: s.state for s in d.sources[0].streams}
    assert states == {"app": "attention", "cron": "silent"}


async def test_untriaged_has_its_own_reason_and_ranks_with_new(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    t = seed.now_ms - 10 * MIN
    fresh = await seed.issue(
        source, stream, "ERROR fresh", level=40, status="new", last_seen_ms=t + MIN
    )
    waiting = await seed.issue(
        source, stream, "ERROR waiting", level=40, status="untriaged", last_seen_ms=t + 2 * MIN
    )
    await seed.run(seed.now_ms - MIN)
    needs = (await dashboard(seed)).needs
    assert [(n.issue_id, n.reason) for n in needs] == [
        (waiting, "untriaged"),
        (fresh, "new"),
    ]


async def test_needs_capped_at_20_with_a_count_of_the_rest(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for n in range(25):
        await seed.issue(source, stream, f"ERROR number {n}")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert len(d.needs) == 20
    assert d.needs_more == 5
    assert d.verdict.needs == 25


async def test_pipeline_sums_runs_since_day_start(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    day_start = seed.now_ms - 6 * H
    await seed.run(day_start - MIN, events_read=1_000, candidates=100, patterns=50)
    # Both runs saw the same pattern, and each counted it.
    await seed.run(
        day_start,
        events_read=10,
        candidates=4,
        patterns=1,
        known_or_ignored=2,
        ignored_events=2,
        known_events=1,
    )
    await seed.run(
        day_start + H, events_read=5, candidates=1, patterns=1, new_issues=1, ignored_events=1
    )
    # A run still going has not counted anything yet.
    await seed.run(day_start + 2 * H, finished_ms=None, events_read=99, patterns=9)
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.patterns.insert().values(
                stream_id=stream,
                fingerprint="0" * 32,
                level=40,
                count=5,
                first_seen_ms=day_start - DAY,
                last_seen_ms=day_start + H,
            )
        )
    d = await dashboard(seed, day_start)
    p = d.pipeline
    assert (p.events_read, p.candidates, p.patterns, p.known_or_ignored, p.new_issues) == (
        15,
        5,
        1,
        2,
        1,
    )
    # The candidate lines that fell away, summed as the others are; the run before today and
    # the one still going add nothing.
    assert (p.ignored_events, p.known_events) == (3, 1)
    assert p.runs == 2
    assert p.patterns == d.kpis.patterns_today


async def test_every_stream_is_listed_with_its_heartbeat(seed: Seed) -> None:
    source = await seed.source()
    hour = seed.now_ms - seed.now_ms % H
    app = await seed.stream(source, "app", last_event_ms=seed.now_ms - 30_000)
    await seed.hours(app, hour, 40)
    await seed.hours(app, hour - H, 60)
    await seed.hours(app, hour - 30 * H, 7)
    await seed.stream(source, "skipped", ignored=True)
    await seed.stream(source, "journal", logs_available=False, log_driver="syslog")
    await seed.stream(source, "old", gone=True)
    await seed.stream(source, "fresh", checkpoint=None, last_event_ms=None)
    await seed.issue(source, app, "ERROR counted", status="open")
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.patterns.insert(),
            [
                {
                    "stream_id": app,
                    "fingerprint": f"{n:032x}",
                    "level": 40,
                    "count": 1,
                    "first_seen_ms": seed.now_ms - 2 * DAY,
                    "last_seen_ms": seed.now_ms - (n * 10 * H),
                }
                for n in range(4)
            ],
        )
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    [src] = d.sources
    streams = {s.name: s for s in src.streams}
    assert list(streams) == ["app", "fresh", "journal", "skipped", "old"]
    covered = 1 - (seed.now_ms % H) / H
    assert streams["app"].events_per_hour == 40 + round(60 * covered)
    assert streams["app"].last_event_ms == seed.now_ms - 30_000
    assert (streams["app"].state, streams["app"].open_issues) == ("reading", 1)
    assert streams["skipped"].state == "ignored"
    assert streams["skipped"].no_logs == "ignored (labelled panoptes.ignore=true)"
    assert streams["journal"].state == "no_logs"
    assert streams["journal"].no_logs is not None and "syslog" in streams["journal"].no_logs
    assert streams["old"].state == "gone"
    assert streams["fresh"].state == "not_read"
    assert src.events_per_hour == streams["app"].events_per_hour
    assert (src.state, src.open_issues, src.last_read_ms) == (
        "healthy",
        1,
        seed.now_ms - MIN,
    )
    k = d.kpis
    assert (k.streams_watched, k.streams_total, k.open_issues) == (2, 4, 1)
    assert k.events_today == 100
    # Seen at 0, 10 and 20 hours ago; the one seen 30 hours ago is not today's.
    assert k.patterns_today == 3
    assert d.verdict.streams == 2


async def test_a_source_not_listed_yet_is_not_read(seed: Seed) -> None:
    await seed.source(last_ok_ms=None)
    await seed.run(seed.now_ms - MIN)
    assert [s.state for s in (await dashboard(seed)).sources] == ["not_read"]


async def test_activity_is_the_ten_newest_in_words(seed: Seed) -> None:
    source = await seed.source(
        "nas", unreachable_since_ms=seed.now_ms - 3 * MIN, last_error="Refused."
    )
    stream = await seed.stream(source, "zigbee2mqtt")
    media = await seed.stream(source, "jellyfin")
    issue = await seed.issue(source, stream, "Device not responding")
    for n, kind in enumerate(["created", "escalated", "resolved", "returned"]):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=seed.now_ms - (20 - n) * MIN,
            type=kind,
            detail={},
        )
    await seed.insert(
        schema.stream_changes,
        stream_id=media,
        at_ms=seed.now_ms - 2 * MIN,
        kind="image_changed",
        detail={"image": "example/media:2"},
    )
    for n in range(8):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=seed.now_ms - (100 + n) * MIN,
            type="created",
            detail={},
        )
    d = await dashboard(seed)
    assert len(d.activity) == 10
    first = [(a.kind, a.text, a.issue_id) for a in d.activity[:6]]
    assert first == [
        ("change", "jellyfin image changed", None),
        ("source", "docker · nas could not be read", None),
        ("issue", 'zigbee2mqtt: "Device not responding" came back', issue),
        ("issue", 'zigbee2mqtt: "Device not responding" was resolved', issue),
        ("issue", 'zigbee2mqtt: "Device not responding" got worse', issue),
        ("issue", 'zigbee2mqtt: "Device not responding" appeared', issue),
    ]
    assert [a.at_ms for a in d.activity] == sorted((a.at_ms for a in d.activity), reverse=True)


async def test_activity_says_which_version_a_stream_updated_from_and_to(seed: Seed) -> None:
    source = await seed.source("ha", kind="home_assistant")
    core = await seed.stream(source, "Home Assistant Core")
    await seed.insert(
        schema.stream_changes,
        stream_id=core,
        at_ms=seed.now_ms - MIN,
        kind="updated",
        detail={"from": "2026.1.2", "to": "2026.2.0"},
    )
    await seed.insert(
        schema.stream_changes,
        stream_id=core,
        at_ms=seed.now_ms - 2 * MIN,
        kind="updated",
        detail={},
    )
    activity = (await dashboard(seed)).activity
    assert [(a.kind, a.text) for a in activity[:2]] == [
        ("change", "Home Assistant Core updated from 2026.1.2 to 2026.2.0"),
        ("change", "Home Assistant Core updated"),
    ]


async def test_a_home_assistant_source_with_the_default_name_is_not_named_twice(
    seed: Seed,
) -> None:
    await seed.source(
        "Home Assistant",
        kind="home_assistant",
        unreachable_since_ms=seed.now_ms,
        learning_until_ms=seed.now_ms + DAY,
    )
    activity = (await dashboard(seed)).activity
    assert [a.text for a in activity] == ["Home Assistant could not be read"]


async def test_a_home_assistant_source_is_named_by_its_kind(seed: Seed) -> None:
    source = await seed.source(
        "house",
        kind="home_assistant",
        unreachable_since_ms=seed.now_ms,
        learning_until_ms=seed.now_ms + DAY,
    )
    await seed.stream(source, "Home Assistant Core")
    activity = (await dashboard(seed)).activity
    assert [a.text for a in activity] == ["Home Assistant · house could not be read"]


async def test_issue_list_filters_and_pages(seed: Seed) -> None:
    near = await seed.source("near")
    far = await seed.source("far")
    stream = await seed.stream(near, "app")
    ids = [await seed.issue(near, stream, f"ERROR {n}") for n in range(5)]
    warning = await seed.issue(near, stream, "WARNING w", level=30)
    resolved = await seed.issue(near, stream, "ERROR done", status="resolved")
    loop = await seed.observation(far, None, "unreachable", hard_rule=True)

    async def page(**query: object) -> tuple[list[int], int | None]:
        async with seed.engine.connect() as conn:
            found = await list_issues(conn, now_ms=seed.now_ms, **query)  # type: ignore[arg-type]
        return [i.id for i in found.issues], found.next

    assert await page() == ([loop, warning, *reversed(ids)], None)
    assert await page(status="resolved") == ([resolved], None)
    assert await page(status="all", limit=3) == ([loop, resolved, warning], warning)
    assert await page(status="all", limit=3, before_id=warning) == (
        [ids[4], ids[3], ids[2]],
        ids[2],
    )
    assert await page(status="all", limit=3, before_id=ids[2]) == ([ids[1], ids[0]], None)
    assert await page(source_id=far) == ([loop], None)
    assert await page(kind="observation") == ([loop], None)
    # Observations carry no level, so the level filter, which is about log patterns, keeps them.
    assert await page(min_level=40) == ([loop, *reversed(ids)], None)


async def test_issue_row_says_how_it_is_muted(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    for_a_while = await seed.issue(source, stream, "ERROR a", muted_until_ms=seed.now_ms + H)
    for_good = await seed.issue(source, stream, "ERROR b", muted_until_ms=MUTED_FOREVER)
    lapsed = await seed.issue(source, stream, "ERROR c", muted_until_ms=seed.now_ms - H)
    async with seed.engine.connect() as conn:
        rows = {r.id: r for r in (await list_issues(conn, now_ms=seed.now_ms)).issues}
    assert (rows[for_a_while].muted, rows[for_a_while].muted_until_ms) == (
        True,
        seed.now_ms + H,
    )
    assert (rows[for_good].muted, rows[for_good].muted_until_ms) == (True, None)
    assert (rows[lapsed].muted, rows[lapsed].muted_until_ms) == (False, seed.now_ms - H)


async def test_issue_detail_has_24_hours_with_zeros_and_its_changes(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "db")
    first_seen = seed.now_ms - 3 * DAY
    issue = await seed.issue(
        source, stream, "ERROR x", first_seen_ms=first_seen, baseline_per_hour=1.5
    )
    hour = seed.now_ms - seed.now_ms % H
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.issue_hours.insert(),
            [
                {"issue_id": issue, "hour_ms": hour, "count": 3},
                {"issue_id": issue, "hour_ms": hour - 5 * H, "count": 2},
                {"issue_id": issue, "hour_ms": hour - 24 * H, "count": 9},
            ],
        )
    await seed.insert(
        schema.issue_samples, issue_id=issue, at_ms=first_seen, slot="first", text="ERROR x 1"
    )
    for n in range(60):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=first_seen + n * MIN,
            type="created" if n == 0 else "returned",
            detail={},
        )
    for at, stream_id in [
        (first_seen - 8 * DAY, stream),
        (first_seen - 6 * DAY, stream),
        (first_seen - 6 * DAY, other),
    ]:
        await seed.insert(
            schema.stream_changes, stream_id=stream_id, at_ms=at, kind="created", detail={}
        )
    for n in range(12):
        await seed.insert(
            schema.stream_changes,
            stream_id=stream,
            at_ms=first_seen + n * H,
            kind="image_changed",
            detail={"image": f"example/app:{n}"},
        )
    async with seed.engine.connect() as conn:
        detail = await issue_detail(conn, issue, now_ms=seed.now_ms)
    assert detail is not None
    assert detail.issue.id == issue
    assert [(s.at_ms, s.slot, s.text) for s in detail.samples] == [
        (first_seen, "first", "ERROR x 1")
    ]
    assert len(detail.hours) == 24
    assert detail.hours[-1].hour_ms == hour and detail.hours[-1].count == 3
    assert detail.hours[0].hour_ms == hour - 23 * H
    assert detail.hours[-6].count == 2
    assert sum(h.count for h in detail.hours) == 5
    assert detail.baseline_per_hour == 1.5
    assert len(detail.events) == 50
    assert detail.events[0].at_ms == first_seen + 59 * MIN
    assert len(detail.changes) == 10
    assert detail.changes[0].detail == {"image": "example/app:11"}
    assert all(c.at_ms >= first_seen - 7 * DAY for c in detail.changes)


async def test_unknown_issue_has_no_detail(seed: Seed) -> None:
    async with seed.engine.connect() as conn:
        assert await issue_detail(conn, 404, now_ms=seed.now_ms) is None


async def test_unreachable_sources_fill_the_needs_before_any_issue(seed: Seed) -> None:
    for n in range(21):
        await seed.source(f"host{n}", unreachable_since_ms=seed.now_ms - (30 - n) * MIN)
    source = await seed.source("near")
    await seed.issue(source, None, "ERROR x")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.source.name for n in d.needs] == [f"host{n}" for n in range(20)]
    assert d.needs_more == 2 and d.verdict.needs == 22


async def test_a_worse_issue_is_needed_since_it_got_worse(seed: Seed) -> None:
    source = await seed.source()
    escalated = seed.now_ms - 7 * MIN
    await seed.issue(source, None, "ERROR x", status="worse", escalated_ms=escalated)
    await seed.run(seed.now_ms - MIN)
    [row] = (await dashboard(seed)).needs
    assert (row.reason, row.since_ms) == ("worse", escalated)


async def test_one_issue_row_by_id(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x")
    async with seed.engine.connect() as conn:
        row = await issue_row(conn, issue, now_ms=seed.now_ms)
        missing = await issue_row(conn, issue + 1, now_ms=seed.now_ms)
    assert row is not None and (row.id, row.title, row.stream) == (issue, "ERROR x", None)
    assert missing is None


async def test_open_alert_issue_is_in_needs_with_its_episode_reason(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    t = seed.now_ms - H
    alert: dict[str, object] = {"status": "open", "severity": "alert"}
    first = await seed.issue(source, stream, "ERROR first", **alert)
    back = await seed.issue(
        source,
        stream,
        "ERROR back",
        first_seen_ms=t - DAY,
        episode_started_ms=t,
        last_seen_ms=t + MIN,
        **alert,
    )
    escalated = await seed.issue(
        source,
        stream,
        "ERROR escalated",
        first_seen_ms=t - DAY,
        episode_started_ms=t,
        escalated_ms=t + 10 * MIN,
        last_seen_ms=t + 20 * MIN,
        **alert,
    )
    # An escalation from before this episode is not this episode's.
    earlier = await seed.issue(
        source,
        stream,
        "ERROR earlier",
        first_seen_ms=t - DAY,
        episode_started_ms=t,
        escalated_ms=t - MIN,
        **alert,
    )
    await seed.run(seed.now_ms - MIN)
    needs = {n.issue_id: n for n in (await dashboard(seed)).needs}
    assert {i: needs[i].reason for i in needs} == {
        first: "new",
        back: "returned",
        escalated: "worse",
        earlier: "returned",
    }
    assert needs[escalated].since_ms == t + 10 * MIN
    assert needs[back].since_ms == t


async def test_open_digest_issue_is_not_in_needs(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR digest", status="open", severity="digest")
    await seed.issue(source, stream, "ERROR open", status="open")
    await seed.run(seed.now_ms - MIN)
    assert (await dashboard(seed)).needs == []


async def test_an_issue_settled_to_ignore_is_not_in_needs(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "ERROR x", status="worse", severity="ignore")
    await seed.run(seed.now_ms - MIN)
    assert (await dashboard(seed)).needs == []


async def test_stream_pinned_to_ignore_drops_its_issues_from_needs(seed: Seed) -> None:
    source = await seed.source()
    quiet = await seed.stream(source, "noisy", pin="ignore")
    loud = await seed.stream(source, "app", pin="alert")
    await seed.issue(source, quiet, "ERROR untriaged")
    await seed.observation(source, quiet, "unhealthy", hard_rule=True)
    # The issue's own pin beats its stream's.
    kept = await seed.issue(source, quiet, "ERROR pinned", pin="alert")
    other = await seed.issue(source, loud, "ERROR elsewhere")
    whole = await seed.issue(source, None, "ERROR on the source")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert {n.issue_id for n in d.needs} == {kept, other, whole}
    assert len(d.needs) == 3


async def test_a_hard_rule_that_got_worse_is_needed_since_it_got_worse(seed: Seed) -> None:
    source = await seed.source()
    escalated = seed.now_ms - 7 * MIN
    await seed.observation(
        source, None, "restart_loop", hard_rule=True, status="worse", escalated_ms=escalated
    )
    await seed.run(seed.now_ms - MIN)
    [row] = (await dashboard(seed)).needs
    assert (row.reason, row.since_ms) == ("hard_rule", escalated)


async def test_model_alert_needs_attention_as_urgent(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(
        source,
        stream,
        "ERROR x",
        status="open",
        severity="alert",
        verdict={"by": "model", "base": "alert"},
    )
    await seed.run(seed.now_ms - MIN)
    assert [n.reason for n in (await dashboard(seed)).needs] == ["urgent"]


async def test_a_model_digest_raised_by_a_pin_keeps_its_episode_reason(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="alert")
    await seed.issue(
        source,
        stream,
        "ERROR x",
        status="open",
        severity="alert",
        verdict={"by": "model", "base": "digest"},
    )
    await seed.run(seed.now_ms - MIN)
    assert [n.reason for n in (await dashboard(seed)).needs] == ["new"]


async def test_pinned_alert_keeps_its_episode_reason(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(
        source, stream, "ERROR x", status="open", severity="alert", verdict={"by": "owner"}
    )
    await seed.run(seed.now_ms - MIN)
    assert [n.reason for n in (await dashboard(seed)).needs] == ["new"]


async def test_urgent_sorts_after_hard_rule_and_before_worse(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    t = seed.now_ms - 10 * MIN
    model: dict[str, object] = {
        "status": "open",
        "severity": "alert",
        "verdict": {"by": "model", "base": "alert"},
    }
    silent = await seed.observation(source, stream, "silent", last_seen_ms=t + 9 * MIN)
    new = await seed.issue(source, stream, "ERROR a", level=40, status="new", last_seen_ms=t + MIN)
    returned = await seed.issue(source, stream, "ERROR b", status="returned", last_seen_ms=t)
    worse = await seed.issue(source, stream, "ERROR c", status="worse", last_seen_ms=t)
    urgent = await seed.issue(source, stream, "ERROR d", **model)
    hard = await seed.observation(source, stream, "unhealthy", hard_rule=True, status="open")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.issue_id for n in d.needs] == [hard, urgent, worse, returned, new, silent]
    assert [n.reason for n in d.needs] == [
        "hard_rule",
        "urgent",
        "worse",
        "returned",
        "new",
        "silent",
    ]


async def alert_sent(seed: Seed, issue: int, at_ms: int, notification: int = 1) -> None:
    await seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=at_ms,
        type="alert_sent",
        detail={"notification_id": notification},
    )


async def test_need_carries_alert_sent(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    alerted = await seed.issue(source, stream, "ERROR alerted", episode_started_ms=seed.now_ms - H)
    await seed.issue(source, stream, "ERROR quiet", episode_started_ms=seed.now_ms - H)
    await alert_sent(seed, alerted, seed.now_ms - 20 * MIN)
    await alert_sent(seed, alerted, seed.now_ms - 5 * MIN)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert {n.title: n.alert_sent_ms for n in d.needs} == {
        "ERROR alerted": seed.now_ms - 5 * MIN,
        "ERROR quiet": None,
    }
    async with seed.engine.connect() as conn:
        row = await issue_row(conn, alerted, now_ms=seed.now_ms)
        detail = await issue_detail(conn, alerted, now_ms=seed.now_ms)
        page = await list_issues(conn, now_ms=seed.now_ms)
    assert row is not None and detail is not None
    assert row.alert_sent_ms == detail.issue.alert_sent_ms == seed.now_ms - 5 * MIN
    assert {i.title: i.alert_sent_ms for i in page.issues} == {
        "ERROR alerted": seed.now_ms - 5 * MIN,
        "ERROR quiet": None,
    }


async def test_alert_sent_resets_with_a_new_episode(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(
        source, stream, "ERROR back", status="returned", episode_started_ms=seed.now_ms - H
    )
    # Sent in the episode before the one the issue is in now.
    await alert_sent(seed, issue, seed.now_ms - 3 * H)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.alert_sent_ms for n in d.needs] == [None]
    async with seed.engine.connect() as conn:
        row = await issue_row(conn, issue, now_ms=seed.now_ms)
    assert row is not None and row.alert_sent_ms is None
    await alert_sent(seed, issue, seed.now_ms - 10 * MIN)
    assert [n.alert_sent_ms for n in (await dashboard(seed)).needs] == [seed.now_ms - 10 * MIN]


async def test_an_unreachable_source_need_carries_its_alert(seed: Seed) -> None:
    source = await seed.source(
        "far", unreachable_since_ms=seed.now_ms - 30 * MIN, last_error="Refused."
    )
    issue = await seed.observation(
        source,
        None,
        "unreachable",
        hard_rule=True,
        status="open",
        episode_started_ms=seed.now_ms - H,
    )
    await alert_sent(seed, issue, seed.now_ms - 20 * MIN)
    await seed.run(seed.now_ms - MIN)
    assert [n.alert_sent_ms for n in (await dashboard(seed)).needs] == [seed.now_ms - 20 * MIN]


async def notification(
    seed: Seed,
    kind: str,
    statuses: tuple[tuple[str, int | None], ...],
    **values: Any,
) -> int:
    """A notification with a delivery for each status and the time of its attempt."""
    row: dict[str, Any] = {
        "kind": kind,
        "created_ms": seed.now_ms - 30 * MIN,
        "title": "A title",
        "message": {},
    }
    found = await seed.insert(schema.notifications, **(row | values))
    for status, at_ms in statuses:
        await seed.insert(
            schema.deliveries,
            notification_id=found,
            status=status,
            attempts=1,
            sent_ms=at_ms if status == "sent" else None,
            last_attempt_ms=at_ms,
        )
    return found


async def test_activity_says_alert_sent_once(seed: Seed) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "zigbee2mqtt")
    one = await seed.issue(source, stream, "Device not responding")
    two = await seed.issue(source, stream, "Pairing failed")
    sent = await notification(
        seed,
        "alert",
        (("sent", seed.now_ms - 20 * MIN), ("sent", seed.now_ms - 19 * MIN)),
        source_id=source,
        stream_id=stream,
    )
    for issue in (one, two):
        await seed.insert(
            schema.notification_issues, notification_id=sent, issue_id=issue, role="sent"
        )
        await alert_sent(seed, issue, seed.now_ms - 20 * MIN, sent)
    # Not sent yet, or only logged by a dry run: neither is news.
    await notification(seed, "alert", (("pending", None),), stream_id=stream, source_id=source)
    await notification(seed, "alert", (("logged", seed.now_ms - MIN),), stream_id=stream)
    d = await dashboard(seed)
    alerts = [a for a in d.activity if a.kind == "alert"]
    assert [(a.at_ms, a.text, a.issue_id) for a in alerts] == [
        (seed.now_ms - 20 * MIN, "Alert sent: zigbee2mqtt", None)
    ]
    # The per-issue events are the history's; the feed has the one line.
    assert not any(a.kind == "issue" and "alerted" in a.text for a in d.activity)


async def test_activity_names_a_source_wide_and_a_rolled_up_alert(seed: Seed) -> None:
    source = await seed.source("nas")
    await notification(
        seed, "alert", (("sent", seed.now_ms - 20 * MIN),), source_id=source, title="Ignored"
    )
    await notification(
        seed,
        "alert",
        (("sent", seed.now_ms - 10 * MIN),),
        title="3 more problems in the last hour",
    )
    texts = [a.text for a in (await dashboard(seed)).activity if a.kind == "alert"]
    assert texts == ["Alert sent: 3 more problems in the last hour", "Alert sent: docker · nas"]


async def test_activity_has_the_digest_and_failed_deliveries(seed: Seed) -> None:
    async def digest(kind: str, end_ms: int) -> int:
        return await seed.insert(
            schema.digests,
            period_start_ms=end_ms - DAY,
            period_end_ms=end_ms,
            created_ms=end_ms,
            kind=kind,
            items=[],
            counts={},
        )

    summary = await digest("summary", seed.now_ms - DAY)
    clear = await digest("all_clear", seed.now_ms)
    logged = await digest("list", seed.now_ms + DAY)
    await notification(
        seed,
        "digest",
        (("sent", seed.now_ms - 23 * H), ("sent", seed.now_ms - 22 * H)),
        digest_id=summary,
    )
    await notification(seed, "digest", (("sent", seed.now_ms - 5 * MIN),), digest_id=clear)
    # A digest only logged by a dry run was not sent.
    await notification(seed, "digest", (("logged", seed.now_ms - MIN),), digest_id=logged)
    await notification(seed, "notice", (("failed", seed.now_ms - 2 * MIN),))
    # A test the owner asked for answers on the spot, so it is not news.
    await notification(seed, "test", (("failed", seed.now_ms - MIN),))
    found = [
        (a.kind, a.text, a.digest_id) for a in (await dashboard(seed)).activity if a.kind != "issue"
    ]
    assert found == [
        ("delivery", "A notification could not be delivered", None),
        ("digest", "Daily digest sent: all clear", clear),
        ("digest", "Daily digest sent", summary),
    ]


async def test_each_source_carries_its_network_in_the_dashboard_and_the_states(
    seed: Seed,
) -> None:
    await seed.source("db-1", network="Office")
    await seed.source("backup-1")
    d = await dashboard(seed)
    assert {s.name: s.network for s in d.sources} == {"db-1": "Office", "backup-1": None}
    async with seed.engine.connect() as conn:
        states = await source_states(conn, now_ms=seed.now_ms)
    assert {s.name: s.network for s in states} == {"db-1": "Office", "backup-1": None}


# --- what can wait, summaries and folds ----------------------------------------------------------


async def test_can_wait_is_what_is_open_and_not_a_need(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    noisy = await seed.stream(source, "noisy", pin="ignore")
    learning = await seed.source("new", learning_until_ms=seed.now_ms + DAY)
    off = await seed.source("off", enabled=False)
    digest: dict[str, object] = {"status": "open", "severity": "digest"}
    waits = await seed.issue(
        source,
        app,
        "WARNING can wait",
        count=4,
        level=30,
        episode_started_ms=seed.now_ms - H,
        **digest,
    )
    await alert_sent(seed, waits, seed.now_ms - 30 * MIN)
    need = await seed.issue(source, app, "ERROR a need")
    # Left out: muted, pinned or settled to ignore, on a stream pinned to ignore, resolved, a log
    # issue of a source still learning and anything of a source turned off.
    await seed.issue(source, app, "ERROR muted", muted_until_ms=seed.now_ms + H, **digest)
    await seed.issue(source, app, "ERROR pinned", pin="ignore", **digest)
    await seed.issue(source, app, "ERROR settled", status="open", severity="ignore")
    await seed.issue(source, noisy, "ERROR noisy", **digest)
    await seed.issue(source, app, "ERROR resolved", status="resolved", severity="digest")
    await seed.issue(learning, None, "ERROR learning", **digest)
    await seed.issue(off, None, "ERROR off", **digest)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.issue_id for n in d.needs] == [need]
    assert d.can_wait_more == 0
    assert d.can_wait == [
        Need(
            reason="digest",
            title="WARNING can wait",
            issue_id=waits,
            source=Ref(source, "nas"),
            stream=Ref(app, "app"),
            since_ms=seed.now_ms - H,
            count=4,
            level=30,
            error=None,
            muted=False,
            alert_sent_ms=seed.now_ms - 30 * MIN,
            summary=None,
            fold=None,
            folded=1,
        )
    ]


async def test_can_wait_is_five_newest_with_a_count(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    t = seed.now_ms - H
    ids = [
        await seed.issue(
            source,
            stream,
            f"WARNING {n}",
            status="open",
            severity="digest",
            last_seen_ms=t + min(n, 5) * MIN,
        )
        for n in range(7)
    ]
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    # The two seen last at the same time are in the order of their ids, newest first.
    assert [n.issue_id for n in d.can_wait] == [ids[6], ids[5], ids[4], ids[3], ids[2]]
    assert d.can_wait_more == 2
    assert d.needs == [] and d.needs_more == 0


async def test_need_summary(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    long = "The disk\nis " + "nearly full " * 30
    assessed = await seed.issue(
        source, stream, "ERROR assessed", status="new", verdict={"by": "model", "summary": long}
    )
    plain = await seed.issue(source, stream, "ERROR plain")
    unsummarised = await seed.issue(source, stream, "ERROR rule", verdict={"by": "rule"})
    odd = await seed.issue(source, stream, "ERROR odd", verdict={"summary": 7})
    blank = await seed.issue(source, stream, "ERROR blank", verdict={"summary": " \n "})
    waits = await seed.issue(
        source,
        stream,
        "WARNING waits",
        status="open",
        severity="digest",
        verdict={"by": "model", "summary": "  Can wait.  "},
    )
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    summaries = {n.issue_id: n.summary for n in d.needs + d.can_wait}
    assert summaries[assessed] == ("The disk is " + "nearly full " * 30)[:200].strip()
    assert [summaries[i] for i in (plain, unsummarised, odd, blank)] == [None] * 4
    assert summaries[waits] == "Can wait."


async def repairs(seed: Seed, source: int, n: int, status: str = "new") -> list[int]:
    return [
        await seed.observation(source, None, f"repair:sensor:{status}_{i}", status=status)
        for i in range(n)
    ]


async def home_assistant(seed: Seed, name: str = "house") -> int:
    return await seed.source(name, kind="home_assistant")


async def test_twelve_repairs_are_one_need(seed: Seed) -> None:
    house = await home_assistant(seed)
    docker = await seed.source()
    stream = await seed.stream(docker, "app")
    t = seed.now_ms - DAY
    members = [
        await seed.observation(
            house,
            None,
            f"repair:sensor:issue_{i}",
            status="new",
            count=i + 1,
            episode_started_ms=t + i * MIN,
            verdict={"by": "model", "summary": "One repair."},
        )
        for i in range(12)
    ]
    await alert_sent(seed, members[3], seed.now_ms - 40 * MIN)
    await alert_sent(seed, members[7], seed.now_ms - 20 * MIN)
    worse = await seed.issue(docker, stream, "ERROR worse", status="worse")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert [n.issue_id for n in d.needs] == [worse, None]
    assert d.needs[1] == Need(
        reason="new",
        title="12 repairs are open in Home Assistant",
        issue_id=None,
        source=Ref(house, "house"),
        stream=None,
        since_ms=t,
        count=sum(range(1, 13)),
        level=None,
        error=None,
        muted=False,
        alert_sent_ms=seed.now_ms - 20 * MIN,
        summary=None,
        fold=f"{house}:repair:new",
        folded=12,
    )
    assert (d.needs[0].fold, d.needs[0].folded) == (None, 1)
    assert d.verdict.needs == 13
    assert d.needs_more == 0


async def test_two_of_a_kind_are_not_folded(seed: Seed) -> None:
    house = await home_assistant(seed)
    ids = await repairs(seed, house, 2)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert sorted(n.issue_id or 0 for n in d.needs) == ids
    assert [(n.fold, n.folded) for n in d.needs] == [(None, 1)] * 2


async def test_folds_do_not_cross_sources_or_statuses(seed: Seed) -> None:
    house = await home_assistant(seed)
    cabin = await home_assistant(seed, "cabin")
    stream = await seed.stream(house, "Home Assistant Core")
    await repairs(seed, house, 2)
    await repairs(seed, cabin, 2)
    await repairs(seed, house, 2, status="worse")
    # Another check of the same source, and the same check on a stream, are apart too.
    await seed.observation(house, None, "integration:entry_a", status="new")
    for name in "abc":
        await seed.observation(house, stream, f"repair:x:{name}", status="new")
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert len(d.needs) == 10
    assert all(n.fold is None and n.folded == 1 for n in d.needs)
    assert d.verdict.needs == 10 and d.needs_more == 0


async def test_a_fold_takes_one_place_of_the_twenty(seed: Seed) -> None:
    house = await home_assistant(seed)
    docker = await seed.source()
    stream = await seed.stream(docker, "app")
    for n in range(25):
        await seed.issue(docker, stream, f"ERROR number {n}")
    # Worse ranks before untriaged, so the fold is the first row; the member seen longest ago is
    # last among them and is folded at the place of the first.
    await repairs(seed, house, 29, status="worse")
    await seed.observation(house, None, "repair:sensor:late", status="worse", last_seen_ms=0)
    await seed.run(seed.now_ms - MIN)
    d = await dashboard(seed)
    assert len(d.needs) == 20
    assert (d.needs[0].fold, d.needs[0].folded) == (f"{house}:repair:worse", 30)
    assert all(n.fold is None and n.folded == 1 for n in d.needs[1:])
    assert d.verdict.needs == 55
    assert d.needs_more == 55 - 30 - 19


async def seed_every_kind_of_need(seed: Seed) -> None:
    house = await home_assistant(seed)
    await seed.source("far", unreachable_since_ms=seed.now_ms - 3 * MIN, last_error="Gone.")
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    await seed.stream(near, "broken", last_error="The log broke off.")
    await seed.issue(near, app, "ERROR first", status="worse")
    await seed.issue(near, app, "ERROR second")
    for i in range(3):
        await seed.observation(house, None, f"device_offline:light_{i}", status="new")
    await seed.run(seed.now_ms - MIN)


async def test_read_needs_is_the_dashboards_needs(seed: Seed) -> None:
    await seed_every_kind_of_need(seed)
    d = await dashboard(seed)
    async with seed.engine.connect() as conn:
        needs, total = await read_needs(conn, now_ms=seed.now_ms, limit=20)
    assert [n.reason for n in needs] == ["unreachable", "unread", "worse", "untriaged", "new"]
    assert needs[-1].folded == 3
    assert (needs, total) == (d.needs, d.verdict.needs)


async def test_read_needs_keeps_the_total_past_its_limit(seed: Seed) -> None:
    await seed_every_kind_of_need(seed)
    async with seed.engine.connect() as conn:
        needs, total = await read_needs(conn, now_ms=seed.now_ms, limit=1)
    assert len(needs) == 1
    assert total == 7


async def test_the_need_and_can_wait_ids_are_the_dashboards(seed: Seed) -> None:
    await seed_every_kind_of_need(seed)
    far = await seed.source("down", unreachable_since_ms=seed.now_ms - 2 * H)
    # The source's row stands for its own issue, which the row carries.
    own = await seed.observation(far, None, "unreachable", status="open")
    near = await seed.source("calm")
    waits = await seed.issue(near, None, "ERROR slow", status="open", severity="digest")
    off = await seed.source("off", enabled=False)
    await seed.issue(off, None, "ERROR old", status="open", severity="digest")
    d = await dashboard(seed)
    async with seed.engine.connect() as conn:
        needs = await need_issue_ids(conn, now_ms=seed.now_ms)
        waiting = await can_wait_issue_ids(conn, now_ms=seed.now_ms)
    assert own in needs and own not in waiting
    assert {n.issue_id for n in d.needs if n.issue_id is not None} <= needs
    assert len(needs) == d.verdict.needs - 2
    assert waiting == {waits}


async def page_of(seed: Seed, **query: Any) -> IssuePage:
    async with seed.engine.connect() as conn:
        return await list_issues(conn, now_ms=seed.now_ms, **query)


async def totals_of(seed: Seed, **query: Any) -> Totals:
    totals = (await page_of(seed, **query)).totals
    assert totals is not None
    return totals


async def test_an_issue_row_carries_its_summary_and_fold(seed: Seed) -> None:
    house = await home_assistant(seed)
    docker = await seed.source()
    stream = await seed.stream(docker, "app")
    long = "The disk\nis " + "nearly full " * 30
    assessed = await seed.issue(docker, stream, "ERROR assessed", verdict={"summary": long})
    odd = await seed.issue(docker, stream, "ERROR odd", verdict={"summary": 7})
    members = await repairs(seed, house, 3)
    lone = await seed.observation(house, None, "unreachable", status="new")
    rows = {r.id: r for r in (await page_of(seed)).issues}
    assert rows[assessed].summary == ("The disk is " + "nearly full " * 30)[:200].strip()
    assert (rows[assessed].fold, rows[odd].summary, rows[odd].fold) == (None, None, None)
    assert {rows[m].fold for m in members} == {f"{house}:repair:new"}
    assert rows[lone].fold is None


async def test_folds_count_every_page_not_this_one(seed: Seed) -> None:
    house = await home_assistant(seed)
    await repairs(seed, house, 12)
    found = await page_of(seed, limit=5)
    assert len(found.issues) == 5
    assert found.folds == [
        Fold(
            key=f"{house}:repair:new",
            label="12 repairs are open in Home Assistant",
            count=12,
            hosts=1,
        )
    ]
    later = await page_of(seed, limit=5, before_id=found.next)
    assert later.folds == found.folds


async def test_two_repairs_give_no_fold(seed: Seed) -> None:
    house = await home_assistant(seed)
    await repairs(seed, house, 2)
    found = await page_of(seed)
    assert found.folds == []
    assert {r.fold for r in found.issues} == {f"{house}:repair:new"}


async def test_a_filter_that_leaves_one_member_gives_no_fold(seed: Seed) -> None:
    house = await home_assistant(seed)
    await repairs(seed, house, 4)
    await seed.observation(house, None, "repair:sensor:lobby", status="new", title="Lobby unit")
    assert len((await page_of(seed)).folds) == 1
    assert (await page_of(seed, q="lobby")).folds == []
    assert (await page_of(seed, kind="log")).folds == []


async def test_resolved_issues_give_no_fold(seed: Seed) -> None:
    house = await home_assistant(seed)
    await repairs(seed, house, 4, status="resolved")
    assert (await page_of(seed, status="resolved")).folds == []
    assert (await page_of(seed, status="all")).folds == []


async def test_a_fold_counts_at_most_the_scan(seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    house = await home_assistant(seed)
    await repairs(seed, house, 6)
    monkeypatch.setattr(views, "MAX_FOLD_SCAN", 4)
    assert [f.count for f in (await page_of(seed)).folds] == [4]


async def test_totals_are_the_hubs_whatever_the_filters(seed: Seed) -> None:
    house = await home_assistant(seed)
    docker = await seed.source()
    await seed.source("idle")
    stream = await seed.stream(docker, "app")
    await repairs(seed, house, 3)
    await seed.issue(docker, stream, "ERROR new")
    await seed.issue(docker, stream, "WARNING waits", status="open", severity="digest")
    await seed.issue(docker, stream, "ERROR muted", muted_until_ms=MUTED_FOREVER)
    await seed.issue(docker, stream, "ERROR done", status="resolved")
    want = Totals(open=6, hosts=2, needs=4, can_wait=1)

    def whole(totals: Totals) -> Totals:
        # The counts by group follow the filters; the rest are the hub's.
        return dataclasses.replace(
            totals, buckets={}, types={}, suggested_ignores=0, suggestions=0, unread=0, down=0
        )

    assert whole(await totals_of(seed)) == want
    filtered = await totals_of(seed, status="resolved", source_id=house, q="none")
    assert whole(filtered) == want


async def test_totals_count_the_needs_the_dashboard_counts(seed: Seed) -> None:
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    await seed.observation(
        far, None, "unreachable", hard_rule=True, title="The host cannot be reached"
    )
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    await seed.stream(near, "broken", last_error="The log broke off.")
    await seed.issue(near, app, "ERROR counted")
    d = await dashboard(seed)
    assert [n.reason for n in d.needs] == ["unreachable", "unread", "untriaged"]
    totals = await totals_of(seed)
    assert totals.needs == d.verdict.needs == 3


async def test_a_row_carries_its_suggestions_reason(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(
        source,
        stream,
        "ERROR x",
        status="open",
        verdict={"by": "model", "action": "mute_week", "action_reason": "  Client\n disconnects. "},
    )
    async with seed.engine.connect() as conn:
        row = await issue_row(conn, issue, now_ms=seed.now_ms)
    assert row is not None
    assert (row.action, row.action_reason) == ("mute_week", "Client disconnects.")


async def test_a_reason_is_left_out_when_its_action_is_not_shown(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.observation(
        source,
        None,
        "unhealthy",
        status="open",
        verdict={"by": "model", "action": "ignore_pattern", "action_reason": "Noise."},
    )
    async with seed.engine.connect() as conn:
        row = await issue_row(conn, issue, now_ms=seed.now_ms)
    assert row is not None
    assert (row.action, row.action_reason) == (None, None)


async def test_a_hard_rule_is_never_offered_an_ignore(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    found = []
    for action in ("ignore_pattern", "pin_ignore", "mute_hour"):
        issue = await seed.observation(
            source,
            stream,
            f"restart_loop_{action}",
            status="open",
            hard_rule=True,
            verdict={"by": "model", "action": action, "action_reason": "Steered."},
        )
        async with seed.engine.connect() as conn:
            row = await issue_row(conn, issue, now_ms=seed.now_ms)
        assert row is not None
        found.append(row.action)
    assert found == [None, None, "mute_hour"]


async def test_a_row_carries_its_baseline(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    set_ = await seed.issue(source, stream, "ERROR a", baseline_per_hour=3.0)
    unset = await seed.issue(source, stream, "ERROR b")
    async with seed.engine.connect() as conn:
        with_baseline = await issue_row(conn, set_, now_ms=seed.now_ms)
        without = await issue_row(conn, unset, now_ms=seed.now_ms)
    assert with_baseline is not None and without is not None
    assert (with_baseline.baseline_per_hour, without.baseline_per_hour) == (3.0, None)


@pytest.mark.parametrize("action", list(Action))
@pytest.mark.parametrize("kind", ["log", "observation"])
@pytest.mark.parametrize("has_stream", [True, False])
@pytest.mark.parametrize("muted", [True, False])
@pytest.mark.parametrize("hard_rule", [True, False])
async def test_the_sql_twin_agrees_with_fits(
    seed: Seed, action: Action, kind: str, has_stream: bool, muted: bool, hard_rule: bool
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app") if has_stream else None
    values: dict[str, Any] = {
        "status": "open",
        "verdict": {"by": "model", "action": action.value},
        "hard_rule": hard_rule,
    }
    if muted:
        values["muted_until_ms"] = seed.now_ms + H
    if kind == "log":
        issue = await seed.issue(source, stream, "ERROR x", **values)
    else:
        issue = await seed.observation(source, stream, "unhealthy", **values)
    async with seed.engine.connect() as conn:
        chosen = set(
            (
                await conn.execute(select(schema.issues.c.id).where(views._suggested(seed.now_ms)))
            ).scalars()
        )
    want = fits(
        action, kind=kind, stream_id=stream, status="open", muted=muted, hard_rule=hard_rule
    )
    assert (issue in chosen) == want


async def test_the_sql_twin_never_suggests_a_value_that_is_not_an_action(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(
        source, stream, "ERROR x", status="open", verdict={"by": "model", "action": "reboot"}
    )
    async with seed.engine.connect() as conn:
        chosen = (
            await conn.execute(select(schema.issues.c.id).where(views._suggested(seed.now_ms)))
        ).all()
    assert chosen == []


async def test_suggestions_leave_set_aside_out(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms

    def verdict(action: str) -> dict[str, str]:
        return {"by": "model", "action": action}

    for n, action in enumerate(["mute_day", "pin_alert", "resolve"]):
        await seed.issue(
            source, app, f"ERROR {n}", status="open", severity="digest", verdict=verdict(action)
        )
    await seed.issue(
        source,
        app,
        "ERROR muted",
        status="open",
        verdict=verdict("pin_digest"),
        muted_until_ms=now + H,
    )
    await seed.issue(
        source,
        app,
        "ERROR noise",
        status="open",
        severity="ignore",
        verdict=verdict("ignore_pattern"),
    )
    totals = await totals_of(seed)
    assert (totals.suggestions, totals.suggested_ignores) == (3, 1)


async def test_a_suggested_page_keeps_each_row_in_its_group(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    await seed.issue(source, app, "ERROR a", status="open", topic="Tunnel", last_seen_ms=now - MIN)
    older = await seed.issue(
        source,
        app,
        "ERROR b",
        status="open",
        topic="Tunnel",
        last_seen_ms=now - 5 * H,
        verdict={"by": "model", "action": "mute_week"},
    )
    page = await page_of(seed, bucket="live", suggested=True)
    assert [row.id for row in page.issues] == [older]
    assert len((await page_of(seed, bucket="live")).issues) == 2


async def event(seed: Seed, issue: int, kind: str, at_ms: int) -> None:
    await seed.insert(schema.issue_events, issue_id=issue, at_ms=at_ms, type=kind, detail={})


@pytest.mark.parametrize("news", ["escalated", "returned", "alert_sent"])
async def test_since_counts_each_issue_once(seed: Seed, news: str) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    since = seed.now_ms - 2 * H
    seen = seed.now_ms - 5 * MIN
    # Needs: one first seen after the look, one with news after it.
    await seed.issue(
        source, app, "ERROR fresh", hard_rule=True, status="open", first_seen_ms=since + MIN
    )
    worse = await seed.issue(
        source, app, "ERROR worse", hard_rule=True, status="open", first_seen_ms=since - 3 * DAY
    )
    await event(seed, worse, news, since + 5 * MIN)
    # Needs with nothing new since: an old escalation, and an event that is not news.
    old = await seed.issue(
        source, app, "ERROR old", hard_rule=True, status="open", first_seen_ms=since - 3 * DAY
    )
    await event(seed, old, "escalated", since - H)
    await event(seed, old, "created", since + MIN)
    # New: placed live, and not set aside.
    await seed.issue(
        source,
        app,
        "WARNING new",
        status="open",
        severity="digest",
        first_seen_ms=since + 30 * MIN,
        last_seen_ms=seen,
    )
    await seed.issue(
        source,
        app,
        "WARNING noise",
        status="open",
        pin="ignore",
        first_seen_ms=since + 30 * MIN,
        last_seen_ms=seen,
    )
    # Stopped: past 12 hours only after the look, and long before it.
    await seed.issue(
        source, app, "WARNING lately", status="open", severity="digest", last_seen_ms=since - 11 * H
    )
    await seed.issue(
        source, app, "WARNING ages", status="open", severity="digest", last_seen_ms=since - 3 * DAY
    )
    totals = await totals_of(seed, since=since)
    assert totals.since == {"needs": 2, "new": 1, "stopped": 1}


async def test_since_in_the_future_counts_nothing(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    await seed.issue(source, app, "ERROR need", hard_rule=True, status="open")
    await seed.issue(
        source,
        app,
        "WARNING stopped",
        status="open",
        severity="digest",
        last_seen_ms=seed.now_ms - 13 * H,
    )
    totals = await totals_of(seed, since=seed.now_ms + H)
    assert totals.since == {"needs": 0, "new": 0, "stopped": 0}


async def test_since_follows_the_lists_filters(seed: Seed) -> None:
    near = await seed.source("near")
    far = await seed.source("far")
    since = seed.now_ms - 2 * H
    for source in (near, far):
        stream = await seed.stream(source, "app")
        await seed.issue(
            source, stream, "ERROR fresh", hard_rule=True, status="open", first_seen_ms=since + MIN
        )
    totals = await totals_of(seed, since=since, source_id=near)
    assert totals.since == {"needs": 1, "new": 0, "stopped": 0}


async def test_the_list_has_no_since_unless_asked(seed: Seed) -> None:
    assert (await totals_of(seed)).since is None


# --- one pattern on several hosts -------------------------------------------------------------

PATTERN = "ERROR connection reset by peer"


async def hosts_open(seed: Seed, title: str, *names: str, **values: Any) -> list[int]:
    """One open log issue of `title` on each named host, in a stream of its own."""
    found = []
    for name in names:
        source = await seed.source(name)
        stream = await seed.stream(source, "web-1")
        found.append(await seed.issue(source, stream, title, **({"status": "open"} | values)))
    return found


async def test_one_pattern_on_two_hosts_is_one_set(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    now_issue = await seed.issue(
        db, await seed.stream(db, "web-1"), PATTERN, status="open", last_seen_ms=seed.now_ms
    )
    old = await seed.issue(
        store,
        await seed.stream(store, "web-1"),
        PATTERN,
        status="open",
        last_seen_ms=seed.now_ms - 5 * H,
    )
    key = hosts_fold_key(PATTERN)
    assert key == "hosts:" + PATTERN
    page = await page_of(seed)
    assert {row.id: row.fold for row in page.issues} == {now_issue: key, old: key}
    assert [f for f in page.folds if f.key.startswith("hosts:")] == [Fold(key, PATTERN, 2, 2)]
    live = await page_of(seed, bucket="live")
    assert [row.id for row in live.issues] == [now_issue, old]
    assert Fold(key, PATTERN, 2, 2) in live.folds
    assert (await page_of(seed, bucket="wait")).issues == []


async def test_a_topic_shared_on_its_host_wins(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    db_app = await seed.stream(db, "web-1")
    t1 = await seed.issue(db, db_app, "ERROR t1", status="open", topic="Pool")
    t2 = await seed.issue(db, db_app, "ERROR t2", status="open", topic="Pool")
    other = await seed.issue(store, await seed.stream(store, "web-1"), "ERROR t1", status="open")
    page = await page_of(seed)
    topic = "topic:pool"
    assert {row.id: row.fold for row in page.issues} == {t1: topic, t2: topic, other: None}
    [fold] = [f for f in page.folds if f.key == topic]
    assert (fold.count, fold.hosts) == (2, 1)
    assert not [f for f in page.folds if f.key.startswith("hosts:")]
    live = await page_of(seed, bucket="live")
    assert not [f for f in live.folds if f.key.startswith("hosts:")]


async def test_a_topic_shared_across_hosts_folds_once(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    a = await seed.issue(
        db, await seed.stream(db, "backup"), "ERROR a", status="open", topic="Backups failing"
    )
    b = await seed.issue(
        store, await seed.stream(store, "job"), "ERROR b", status="open", topic="BACKUPS failing"
    )
    for query in ({}, {"bucket": "live"}):
        page = await page_of(seed, **query)
        rows = {row.id: row for row in page.issues}
        key = "topic:backups failing"
        assert (rows[a].fold, rows[b].fold) == (key, key)
        assert (rows[a].related, rows[b].related) == (1, 1)
        assert [f.key for f in page.folds] == [key]
        assert page.folds[0].count == 2
        assert page.folds[0].hosts == 2


async def test_source_wide_observations_never_share_a_topic_across_hosts(seed: Seed) -> None:
    down = []
    for name in ("db-1", "store-2"):
        source = await seed.source(name)
        down.append(
            await seed.observation(source, None, "unreachable", status="open", topic="Host down")
        )
    for query in ({}, {"bucket": "live"}):
        page = await page_of(seed, **query)
        rows = {row.id: row for row in page.issues}
        assert [(rows[d].fold, rows[d].related) for d in down] == [(None, 0), (None, 0)]
        assert page.folds == []
    async with seed.engine.connect() as conn:
        detail = await issue_detail(conn, down[0], now_ms=seed.now_ms)
    assert detail is not None and detail.related == []


async def test_related_issues_lists_other_hosts(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    a = await seed.issue(db, await seed.stream(db, "backup"), "ERROR a", topic="Backups failing")
    b = await seed.issue(store, await seed.stream(store, "job"), "ERROR b", topic="backups failing")
    await seed.observation(store, None, "unreachable", status="open", topic="Backups failing")
    async with seed.engine.connect() as conn:
        detail = await issue_detail(conn, a, now_ms=seed.now_ms)
    assert detail is not None
    assert [(r.id, r.source.name) for r in detail.related] == [(b, "store-2")]
    assert detail.issue.related == 1


async def test_a_hosts_fold_never_reaches_into_needs_or_aside(seed: Seed) -> None:
    [muted] = await hosts_open(seed, PATTERN, "db-1", muted_until_ms=seed.now_ms + H)
    [need] = await hosts_open(seed, PATTERN, "store-2", hard_rule=True)
    [live] = await hosts_open(seed, PATTERN, "web-1", last_seen_ms=seed.now_ms - 20 * H)
    pages = {b: await page_of(seed, bucket=b) for b in ("needs", "aside", "stopped", "live")}
    assert [row.id for row in pages["needs"].issues] == [need]
    assert [row.id for row in pages["aside"].issues] == [muted]
    assert [row.id for row in pages["stopped"].issues] == [live]
    assert pages["live"].issues == []
    for page in pages.values():
        assert not [f for f in page.folds if f.key.startswith("hosts:")]


async def test_two_needs_or_two_set_aside_never_make_a_hosts_fold(seed: Seed) -> None:
    await hosts_open(seed, PATTERN, "db-1", "store-2", hard_rule=True)
    await hosts_open(seed, PATTERN, "web-3", "edge-4", muted_until_ms=seed.now_ms + H)
    for query in ({"bucket": "needs"}, {"bucket": "aside"}, {}):
        page = await page_of(seed, **query)
        assert page.issues
        assert [row.fold for row in page.issues] == [None] * len(page.issues)
        assert page.folds == []


async def test_a_topic_shared_in_needs_or_set_aside_never_folds(seed: Seed) -> None:
    db = await seed.source("db-1")
    stream = await seed.stream(db, "web-1")
    for title in ("ERROR a", "ERROR b"):
        await seed.issue(db, stream, title, status="open", hard_rule=True, topic="Pool")
    store = await seed.source("store-2")
    other = await seed.stream(store, "web-1")
    for title in ("ERROR c", "ERROR d"):
        await seed.issue(
            store, other, title, status="open", topic="Disk", muted_until_ms=seed.now_ms + H
        )
    for query in ({"bucket": "needs"}, {"bucket": "aside"}, {}):
        page = await page_of(seed, **query)
        assert page.issues
        assert [row.fold for row in page.issues] == [None] * len(page.issues)
        assert page.folds == []


async def test_a_row_never_names_a_fold_its_page_does_not_list(seed: Seed) -> None:
    db = await seed.source("db-1")
    stream = await seed.stream(db, "web-1")
    # The topic's other issue needs the owner, so the live one has no fold to join.
    await seed.issue(db, stream, "ERROR a", status="open", hard_rule=True, topic="Pool")
    live = await seed.issue(db, stream, "ERROR b", status="open", topic="Pool")
    store = await seed.source("store-2")
    await seed.issue(
        store,
        await seed.stream(store, "web-1"),
        PATTERN,
        status="open",
        muted_until_ms=seed.now_ms + H,
    )
    await seed.issue(db, stream, PATTERN, status="open")
    for query in ({}, {"bucket": "live"}):
        page = await page_of(seed, **query)
        listed = {fold.key for fold in page.folds}
        assert any(row.id == live for row in page.issues)
        assert [row.fold for row in page.issues if row.fold not in listed | {None}] == []


async def test_two_streams_of_one_host_do_not_fold_by_title(seed: Seed) -> None:
    db = await seed.source("db-1")
    for name in ("web-1", "web-2"):
        await seed.issue(db, await seed.stream(db, name), PATTERN, status="open")
    page = await page_of(seed)
    assert [row.fold for row in page.issues] == [None, None]
    assert page.folds == []


async def test_observations_never_fold_across_hosts(seed: Seed) -> None:
    for name in ("db-1", "store-2"):
        source = await seed.source(name)
        stream = await seed.stream(source, "web-1")
        await seed.observation(source, stream, "restart_loop", status="open")
        await seed.observation(source, None, "integration:mqtt", status="open")
    page = await page_of(seed)
    assert not [row for row in page.issues if (row.fold or "").startswith("hosts:")]
    assert page.folds == []


async def test_filtered_to_one_host_there_is_no_hosts_fold(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    await seed.issue(db, await seed.stream(db, "web-1"), PATTERN, status="open")
    await seed.issue(store, await seed.stream(store, "web-1"), PATTERN, status="open")
    for query in ({"source_id": db}, {"source_id": db, "bucket": "live"}):
        assert (await page_of(seed, **query)).folds == []


@pytest.mark.parametrize("hidden", ["muted", "severity"])
async def test_a_hosts_fold_counts_exactly_the_rows_that_carry_its_key(
    seed: Seed, hidden: str
) -> None:
    a, b = await hosts_open(seed, PATTERN, "db-1", "store-2", severity="digest")
    c_source = await seed.source("web-1")
    c_stream = await seed.stream(c_source, "web-1")
    c = await seed.issue(
        c_source, c_stream, PATTERN, status="open", severity="digest", topic="Pool"
    )
    # The sibling that puts c in its host's topic fold, out of the page's sight.
    sibling = {"muted_until_ms": seed.now_ms + H} if hidden == "muted" else {"severity": "alert"}
    await seed.issue(
        c_source, c_stream, "ERROR pool exhausted", status="open", topic="Pool", **sibling
    )
    query: dict[str, Any] = {"bucket": "live"}
    if hidden == "severity":
        query["severity"] = "digest"
    page = await page_of(seed, **query)
    key = hosts_fold_key(PATTERN)
    carrying = sorted(row.id for row in page.issues if row.fold == key)
    assert carrying == sorted([a, b])
    # Its topic's only sibling is out of sight, so no fold is listed for it to name.
    assert {row.id: row.fold for row in page.issues}[c] is None
    [fold] = [f for f in page.folds if f.key == key]
    assert fold.count == len(carrying)


async def test_a_source_wide_observation_does_not_share_a_topic(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    a = await seed.issue(db, await seed.stream(db, "web-1"), PATTERN, status="open", topic="Pool")
    b = await seed.issue(store, await seed.stream(store, "web-1"), PATTERN, status="open")
    await seed.observation(db, None, "unreachable", status="open", topic="Pool")
    key = hosts_fold_key(PATTERN)
    for query in ({}, {"bucket": "live"}):
        page = await page_of(seed, **query)
        folds = {row.id: row.fold for row in page.issues}
        assert (folds[a], folds[b]) == (key, key)
        assert Fold(key, PATTERN, 2, 2) in page.folds


async def test_a_groups_folds_are_the_same_on_one_page_by_pages_or_the_long_way(
    seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hosts_open(seed, PATTERN, "db-1", "store-2")
    await hosts_open(seed, PATTERN, "web-3", muted_until_ms=seed.now_ms + H)
    db = await seed.source("db-4")
    store = await seed.source("store-5")
    for source, title in ((db, "ERROR a"), (store, "ERROR b")):
        await seed.issue(
            source, await seed.stream(source, "job"), title, status="open", topic="Backups"
        )
    stopped = await seed.stream(db, "old")
    await seed.issue(
        db, stopped, "ERROR c", status="open", topic="Backups", last_seen_ms=seed.now_ms - 2 * DAY
    )
    whole = await page_of(seed, bucket="live")
    assert sorted(f.key for f in whole.folds) == ["hosts:" + PATTERN, "topic:backups"]
    first = await page_of(seed, bucket="live", limit=1)
    later = await page_of(seed, bucket="live", limit=1, after=first.cursor)
    monkeypatch.setattr(views, "_ID_LIST_MAX", 0)
    long_way = await page_of(seed, bucket="live")
    assert whole.folds == first.folds == later.folds == long_way.folds
    assert [f.count for f in (await page_of(seed, bucket="stopped")).folds] == []


async def test_an_empty_group_asks_for_no_folds(
    seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hosts_open(seed, PATTERN, "db-1", "store-2")

    async def refuse(*args: Any, **kwargs: Any) -> list[Fold]:
        raise AssertionError("an empty group has no folds to count")

    monkeypatch.setattr(views, "_folds", refuse)
    page = await page_of(seed, bucket="needs")
    assert (page.issues, page.folds) == ([], [])
