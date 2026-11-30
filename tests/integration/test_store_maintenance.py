from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.pipeline.maintenance import (
    EARLY_MS,
    MAX_WINDOW_MS,
    WINDOW_MS,
    FoundEvent,
)
from panoptes.store import maintenance as store
from seed import MIN, Seed

NOW = int(datetime(2026, 11, 30, 12, tzinfo=UTC).timestamp() * 1000)
H_MS = 60 * MIN


def _event(kind: str, at_ms: int, stream_id: int | None = None, **detail: str) -> FoundEvent:
    return FoundEvent(kind, stream_id, at_ms, detail)


async def _window(seed: Seed, start: int, end: int, **values: object) -> int:
    row = {"start_ms": start, "end_ms": end, "limit_ms": start + MAX_WINDOW_MS} | values
    return int(await seed.insert(schema.maintenance_windows, **row))


async def _event_row(seed: Seed, window_id: int, source_id: int, kind: str, at: int) -> None:
    await seed.insert(
        schema.maintenance_events,
        window_id=window_id,
        source_id=source_id,
        kind=kind,
        at_ms=at,
        detected_ms=at,
        detail={},
    )


async def _linked(engine: AsyncEngine, issue_id: int) -> tuple[int | None, bool]:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(schema.issues.c.maintenance_id, schema.issues.c.maintenance_alert).where(
                    schema.issues.c.id == issue_id
                )
            )
        ).one()
    return row.maintenance_id, row.maintenance_alert


async def test_facts_merge_and_read(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    async with engine.begin() as conn:
        assert await store.read_facts(conn, source_id) is None
        await store.write_facts(conn, source_id, {"docker": "27.1.0", "kernel": "6.1.0"})
        await store.write_facts(
            conn, source_id, {"kernel": "6.2.0", "boot": "b\x07oot" + "x" * 300}
        )
        facts = await store.read_facts(conn, source_id)
    assert facts is not None
    assert facts["docker"] == "27.1.0"
    assert facts["kernel"] == "6.2.0"
    assert facts["boot"] == ("boot" + "x" * 300)[:100]


async def test_record_events_joins_one_window_across_sources(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    async with engine.begin() as conn:
        first = await store.record_events(
            conn, alpha, [_event("docker_upgraded", NOW, frm="1", to="2")], detected_ms=NOW
        )
        second = await store.record_events(
            conn, beta, [_event("host_rebooted", NOW + 5 * MIN)], detected_ms=NOW + 5 * MIN
        )
        spans = await store.open_spans(conn)
    assert len(first) == 1 and second == first
    assert len(spans) == 1
    assert spans[0].start_ms == NOW - EARLY_MS
    assert spans[0].end_ms == NOW + 5 * MIN + WINDOW_MS
    assert spans[0].limit_ms == NOW + MAX_WINDOW_MS
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(schema.maintenance_events))).all()
    assert {(r.source_id, r.kind) for r in rows} == {
        (alpha, "docker_upgraded"),
        (beta, "host_rebooted"),
    }


async def test_record_events_puts_two_events_of_one_call_in_one_window(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    async with engine.begin() as conn:
        touched = await store.record_events(
            conn,
            alpha,
            [_event("docker_upgraded", NOW), _event("host_rebooted", NOW + 5 * MIN)],
            detected_ms=NOW + 5 * MIN,
        )
        spans = await store.open_spans(conn)
    assert len(touched) == 1 and len(spans) == 1
    async with engine.connect() as conn:
        kinds = [r.kind for r in await conn.execute(sa.select(schema.maintenance_events.c.kind))]
    assert sorted(kinds) == ["docker_upgraded", "host_rebooted"]


async def test_record_events_extends_start_for_an_earlier_event(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    async with engine.begin() as conn:
        await store.record_events(conn, alpha, [_event("docker_restarted", NOW)], detected_ms=NOW)
        await store.record_events(
            conn, alpha, [_event("docker_restarted", NOW - EARLY_MS - MIN)], detected_ms=NOW
        )
        spans = await store.open_spans(conn)
    assert len(spans) == 1 and spans[0].start_ms == NOW - 2 * EARLY_MS - MIN


async def test_record_events_opens_second_window_after_limit(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    late = NOW + MAX_WINDOW_MS + 30 * MIN
    async with engine.begin() as conn:
        first = await store.record_events(
            conn, alpha, [_event("docker_upgraded", NOW)], detected_ms=NOW
        )
        second = await store.record_events(
            conn, alpha, [_event("host_rebooted", late)], detected_ms=late
        )
        spans = await store.open_spans(conn)
    assert first != second
    assert len(spans) == 2


async def test_record_events_cleans_detail_and_ignores_settled_windows(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha = await seed.source("alpha")
    settled = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS, settled_ms=NOW + 2 * WINDOW_MS)
    async with engine.begin() as conn:
        touched = await store.record_events(
            conn,
            alpha,
            [_event("docker_upgraded", NOW, to="2\x1b[0m" + "y" * 200)],
            detected_ms=NOW,
        )
        assert settled not in touched
        assert len(await store.open_spans(conn)) == 1
    async with engine.connect() as conn:
        detail = (await conn.execute(sa.select(schema.maintenance_events.c.detail))).scalar_one()
    assert detail["to"] == ("2[0m" + "y" * 200)[:100]


async def _two_hosts(seed: Seed) -> tuple[int, int, int, int]:
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    return alpha, await seed.stream(alpha, "web"), beta, await seed.stream(beta, "db")


async def test_link_window_links_by_reach(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, beta, b_db = await _two_hosts(seed)
    start, end = NOW - EARLY_MS, NOW + WINDOW_MS
    window = await _window(seed, start, end)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    inside = NOW + MIN
    on_alpha = await seed.issue(alpha, a_web, "a", first_seen_ms=inside, episode_started_ms=inside)
    on_beta = await seed.issue(beta, b_db, "b", first_seen_ms=inside, episode_started_ms=inside)
    hard = await seed.issue(
        alpha, a_web, "h", first_seen_ms=inside, episode_started_ms=inside, hard_rule=True
    )
    before = await seed.issue(
        alpha, a_web, "o", first_seen_ms=start - MIN, episode_started_ms=start - MIN
    )
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 2
    assert (await _linked(engine, on_alpha))[0] == window
    assert (await _linked(engine, on_beta))[0] == window
    assert (await _linked(engine, hard))[0] is None
    assert (await _linked(engine, before))[0] is None


async def test_link_window_for_a_single_container_links_only_its_source(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, beta, b_db = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "container_restarted", NOW)
    inside = NOW + MIN
    on_alpha = await seed.issue(alpha, a_web, "a", first_seen_ms=inside, episode_started_ms=inside)
    on_beta = await seed.issue(beta, b_db, "b", first_seen_ms=inside, episode_started_ms=inside)
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 1
    assert (await _linked(engine, on_alpha))[0] == window
    assert (await _linked(engine, on_beta))[0] is None


async def test_link_window_covers_returns_and_escalations(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    start, end = NOW - EARLY_MS, NOW + WINDOW_MS
    window = await _window(seed, start, end)
    await _event_row(seed, window, alpha, "host_rebooted", NOW)
    old = start - 5 * H_MS
    returned = await seed.issue(
        alpha, a_web, "r", status="returned", first_seen_ms=old, episode_started_ms=NOW
    )
    escalated = await seed.issue(
        alpha,
        a_web,
        "e",
        status="worse",
        first_seen_ms=old,
        episode_started_ms=old,
        escalated_ms=NOW,
    )
    untouched = await seed.issue(
        alpha, a_web, "u", status="open", first_seen_ms=old, episode_started_ms=old
    )
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 2
    assert (await _linked(engine, returned))[0] == window
    assert (await _linked(engine, escalated))[0] == window
    assert (await _linked(engine, untouched))[0] is None


async def test_link_window_counts_a_return_after_triage_moved_the_status(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "host_rebooted", NOW)
    old = NOW - 5 * H_MS
    reopened = await seed.issue(
        alpha, a_web, "r", status="open", first_seen_ms=old, episode_started_ms=NOW
    )
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 1
    assert (await _linked(engine, reopened))[0] == window


async def test_link_window_marks_queued_alerts(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_restarted", NOW)
    inside = NOW + MIN
    queued = await seed.issue(alpha, a_web, "q", first_seen_ms=inside, episode_started_ms=inside)
    quiet = await seed.issue(alpha, a_web, "n", first_seen_ms=inside, episode_started_ms=inside)
    await seed.put(schema.alert_queue, issue_id=queued, queued_ms=inside)
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 2
        assert await store.link_window(conn, window) == 0
    assert await _linked(engine, queued) == (window, True)
    assert await _linked(engine, quiet) == (window, False)


async def test_link_issue_picks_covering_window(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, _a_web, beta, b_db = await _two_hosts(seed)
    early = await _window(seed, NOW - 5 * H_MS, NOW - 4 * H_MS)
    await _event_row(seed, early, alpha, "docker_upgraded", NOW - 5 * H_MS)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    one = await _window(seed, NOW + 3 * H_MS, NOW + 4 * H_MS)
    await _event_row(seed, one, alpha, "container_restarted", NOW + 3 * H_MS)
    issue = await seed.issue(beta, b_db, "x")
    async with engine.begin() as conn:
        assert await store.link_issue(conn, issue, beta, NOW + MIN, hard_rule=False) == window
        assert (
            await store.link_issue(conn, issue, beta, NOW + 3 * H_MS + MIN, hard_rule=False) is None
        )
        assert (
            await store.link_issue(conn, issue, alpha, NOW + 3 * H_MS + MIN, hard_rule=False) == one
        )
    assert (await _linked(engine, issue))[0] == one


async def test_link_issue_none_outside(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    settled = await _window(seed, NOW + 5 * H_MS, NOW + 6 * H_MS, settled_ms=NOW + 7 * H_MS)
    await _event_row(seed, settled, alpha, "docker_upgraded", NOW + 5 * H_MS)
    issue = await seed.issue(alpha, a_web, "x")
    hard = await seed.issue(alpha, a_web, "h", hard_rule=True)
    async with engine.begin() as conn:
        assert await store.link_issue(conn, issue, alpha, NOW + 2 * H_MS, hard_rule=False) is None
        assert (
            await store.link_issue(conn, issue, alpha, NOW + 5 * H_MS + MIN, hard_rule=False)
            is None
        )
        assert await store.link_issue(conn, hard, alpha, NOW + MIN, hard_rule=True) is None
    assert (await _linked(engine, issue))[0] is None
    assert (await _linked(engine, hard))[0] is None


async def test_a_beginning_outside_every_window_unlinks_the_issue(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    issue = await seed.issue(alpha, a_web, "x", maintenance_id=window, maintenance_alert=True)
    async with engine.begin() as conn:
        assert await store.link_issue(conn, issue, alpha, NOW + 2 * H_MS, hard_rule=False) is None
    assert await _linked(engine, issue) == (None, False)


async def test_later_window_replaces_link_only_on_new_beginning(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    first = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, first, alpha, "docker_upgraded", NOW)
    later_at = NOW + 3 * H_MS
    second = await _window(seed, later_at - EARLY_MS, later_at + WINDOW_MS)
    await _event_row(seed, second, alpha, "host_rebooted", later_at)
    issue = await seed.issue(
        alpha, a_web, "x", first_seen_ms=NOW + MIN, episode_started_ms=NOW + MIN
    )
    async with engine.begin() as conn:
        await store.link_window(conn, first)
        await store.link_window(conn, second)
    assert (await _linked(engine, issue))[0] == first
    await seed.update(schema.issues, issue, status="returned", episode_started_ms=later_at + MIN)
    async with engine.begin() as conn:
        assert await store.link_window(conn, second) == 1
        assert await store.link_window(conn, first) == 0
    assert (await _linked(engine, issue))[0] == second


async def test_a_flag_from_an_old_window_does_not_follow_the_issue(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    first = await _window(seed, NOW - 3 * H_MS, NOW - 2 * H_MS)
    await _event_row(seed, first, alpha, "docker_upgraded", NOW - 3 * H_MS)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "host_rebooted", NOW)
    by_window = await seed.issue(
        alpha,
        a_web,
        "w",
        status="returned",
        first_seen_ms=NOW - 3 * H_MS,
        episode_started_ms=NOW + MIN,
        maintenance_id=first,
        maintenance_alert=True,
    )
    by_issue = await seed.issue(alpha, a_web, "i", maintenance_id=first, maintenance_alert=True)
    queued = await seed.issue(alpha, a_web, "q", maintenance_id=first, maintenance_alert=False)
    await seed.put(schema.alert_queue, issue_id=queued, queued_ms=NOW)
    async with engine.begin() as conn:
        assert await store.link_window(conn, window) == 1
        assert await store.link_issue(conn, by_issue, alpha, NOW + MIN, hard_rule=False) == window
        assert await store.link_issue(conn, queued, alpha, NOW + MIN, hard_rule=False) == window
    assert await _linked(engine, by_window) == (window, False)
    assert await _linked(engine, by_issue) == (window, False)
    assert await _linked(engine, queued) == (window, True)
    async with engine.connect() as conn:
        assert (await store.settle_counts(conn, window)).would_alert == 1


async def test_settling_a_window_clears_its_held_flags(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    other = await _window(seed, NOW - 9 * H_MS, NOW - 8 * H_MS)
    held = await seed.issue(alpha, a_web, "h", maintenance_id=window, maintenance_alert=True)
    elsewhere = await seed.issue(alpha, a_web, "e", maintenance_id=other, maintenance_alert=True)
    async with engine.begin() as conn:
        await store.mark_settled(conn, window, NOW + H_MS, None)
    assert await _linked(engine, held) == (window, False)
    assert await _linked(engine, elsewhere) == (other, True)


async def test_mark_alert_held_only_for_an_unsettled_window(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    open_window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    done = await _window(seed, NOW - 9 * H_MS, NOW - 8 * H_MS, settled_ms=NOW - 7 * H_MS)
    held = await seed.issue(alpha, a_web, "h", maintenance_id=open_window)
    settled = await seed.issue(alpha, a_web, "s", maintenance_id=done)
    free = await seed.issue(alpha, a_web, "f")
    async with engine.begin() as conn:
        for issue_id in (held, settled, free):
            await store.mark_alert_held(conn, issue_id, NOW)
        ids = [row.id for row in await conn.execute(store.unsettled_windows(NOW))]
    assert await _linked(engine, held) == (open_window, True)
    assert await _linked(engine, settled) == (done, False)
    assert (await _linked(engine, free))[1] is False
    assert ids == [open_window]


async def test_deleting_window_unlinks_issue(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, a_web, _, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    issue = await seed.issue(alpha, a_web, "x", maintenance_id=window)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.maintenance_windows))
    assert (await _linked(engine, issue))[0] is None
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.maintenance_events))).all() == []


async def test_deleting_source_removes_its_events(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    alpha, _, beta, _ = await _two_hosts(seed)
    window = await _window(seed, NOW - EARLY_MS, NOW + WINDOW_MS)
    await _event_row(seed, window, alpha, "docker_upgraded", NOW)
    await _event_row(seed, window, beta, "host_rebooted", NOW)
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == alpha))
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(schema.maintenance_events.c.source_id))).all()
    assert [r.source_id for r in rows] == [beta]


async def test_recent_events_are_those_of_windows_reaching_the_period(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source_id = await seed.source("alpha")
    old = await _window(seed, NOW - 5 * H_MS, NOW - 4 * H_MS)
    await _event_row(seed, old, source_id, "host_rebooted", NOW - 5 * H_MS)
    recent = await _window(seed, NOW - 40 * MIN, NOW - 20 * MIN)
    for n in range(12):
        await _event_row(seed, recent, source_id, "docker_restarted", NOW - 40 * MIN + n * MIN)
    async with engine.connect() as conn:
        found = await store.recent_events(conn, since_ms=NOW - H_MS)
    assert len(found) == store.MAX_RECENT_EVENTS
    assert [e.at_ms for e in found] == sorted(e.at_ms for e in found)
    assert found[-1].at_ms == NOW - 40 * MIN + 11 * MIN
    assert {e.kind for e in found} == {"docker_restarted"}
    assert found[0].host == "alpha" and found[0].source_id == source_id
