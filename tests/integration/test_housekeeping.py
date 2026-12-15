"""Housekeeping: what is pruned each night, what is kept, and that it leaves room for a pass."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.db.engine import create_engine
from panoptes.notify.notices import raise_notices
from panoptes.store.housekeeping import (
    CHUNK,
    RESOLVED_PRUNED_BEFORE,
    Pruned,
    housekeep,
    resolved_pruned_before,
)
from panoptes.store.model import MonthSpend, month_history
from panoptes.store.notify import Assignment, add_channel
from panoptes.store.pipeline import STEADY_HOURS
from panoptes.store.settings import set_pipeline_settings
from panoptes.triage.privacy import prepare_placeholders
from seed import DAY, MIN, Seed

NOW = int(datetime(2026, 3, 15, 12, tzinfo=UTC).timestamp() * 1000)
NOTHING = Pruned(0, 0, 0, 0, 0, 0, 0, 0, 0)


def at(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 12, tzinfo=UTC).timestamp() * 1000)


async def ids(engine: AsyncEngine, table: sa.Table) -> list[int]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.select(table.c.id).order_by(table.c.id))).scalars())


async def count(engine: AsyncEngine, table: sa.Table, *where: Any) -> int:
    async with engine.connect() as conn:
        query = sa.select(sa.func.count()).select_from(table).where(*where)
        return int((await conn.execute(query)).scalar_one())


async def keep(engine: AsyncEngine, **days: int) -> None:
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {f"keep_{name}_days": n for name, n in days.items()})


async def test_runs_and_terminal_deliveries_go_after_the_period(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.run(NOW - 91 * DAY)
    kept_run = await seed.run(NOW - 89 * DAY)
    old = await seed.notification("alert", NOW - 91 * DAY)
    await seed.delivery(old, "sent")
    failed = await seed.notification("alert", NOW - 91 * DAY)
    await seed.delivery(failed, "failed")
    recent = await seed.notification("alert", NOW - 89 * DAY)
    recent_delivery = await seed.delivery(recent, "sent")
    waiting = await seed.notification("alert", NOW - 200 * DAY)
    pending = await seed.delivery(waiting, "pending")

    pruned = await housekeep(engine, NOW)

    assert await ids(engine, schema.runs) == [kept_run]
    assert await ids(engine, schema.deliveries) == [recent_delivery, pending]
    # A notification goes once no delivery is left of it.
    assert await ids(engine, schema.notifications) == [recent, waiting]
    assert pruned == Pruned(1, 0, 2, 2, 0, 0, 0, 0, 0)


async def test_stream_hours_go_after_the_runs_period(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    stream = await seed.stream(await seed.source(), "app")
    hour = NOW - NOW % (60 * MIN)
    await seed.hours(stream, hour - 91 * DAY, 5)
    await seed.hours(stream, hour - 89 * DAY, 5)
    assert (await housekeep(engine, NOW)).stream_hours == 1
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.stream_hours.c.hour_ms))).scalars().all()
    assert left == [hour - 89 * DAY]


async def test_read_hours_go_after_the_runs_period_steady_or_not(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    stream = await seed.stream(await seed.source(), "app")
    hour = NOW - NOW % (60 * MIN)
    # The last event, an hour after the old hours, spares the stream hours before it, not these.
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams)
            .where(schema.streams.c.id == stream)
            .values(last_event_ms=hour - 91 * DAY + 60 * MIN)
        )
        await conn.execute(
            sa.insert(schema.stream_read_hours),
            [
                {"stream_id": stream, "hour_ms": hour - 91 * DAY},
                {"stream_id": stream, "hour_ms": hour - 89 * DAY},
            ],
        )
    await seed.hours(stream, hour - 91 * DAY, 5)
    pruned = await housekeep(engine, NOW)
    assert (pruned.stream_hours, pruned.stream_read_hours) == (0, 1)
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.stream_read_hours.c.hour_ms))).scalars().all()
    assert left == [hour - 89 * DAY]


async def test_periods_out_of_reach_go_after_the_runs_period_once_over(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.outages),
            [
                {"source_id": source, "start_ms": NOW - 95 * DAY, "end_ms": NOW - 91 * DAY},
                {"source_id": source, "start_ms": NOW - 95 * DAY, "end_ms": NOW - 89 * DAY},
                # Still going, however long ago it began.
                {"source_id": source, "start_ms": NOW - 200 * DAY, "end_ms": None},
            ],
        )
    assert (await housekeep(engine, NOW)).outages == 1
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.outages.c.end_ms))).scalars().all()
    assert sorted(left, key=lambda v: v or 0) == [None, NOW - 89 * DAY]


async def test_model_calls_of_this_and_last_month_stay(engine: AsyncEngine) -> None:
    await keep(engine, runs=7)
    seed = Seed(engine, NOW)
    await seed.call(at(2026, 1, 20), None, "provider", 1_000)
    february = await seed.call(at(2026, 2, 1), None, "provider", 1_000)
    march = await seed.call(at(2026, 3, 1), None, "provider", 1_000)
    assert (await housekeep(engine, NOW)).model_calls == 1
    assert await ids(engine, schema.model_calls) == [february, march]


async def test_pruned_calls_become_a_month_sum(engine: AsyncEngine) -> None:
    await keep(engine, runs=7)
    seed = Seed(engine, NOW)
    await seed.call(at(2026, 1, 20), None, "provider", 1_000)
    await seed.call(at(2026, 1, 21), None, "provider", 2_000)
    await seed.call(at(2025, 12, 1), None, "unpriced")
    await seed.call(at(2026, 3, 1), None, "provider", 5_000)
    expected = [
        MonthSpend("2026-01", "0.003000", True, 220),
        MonthSpend("2025-12", "0.000000", False, 110),
    ]
    async with engine.connect() as conn:
        assert await month_history(conn, NOW) == expected

    assert (await housekeep(engine, NOW)).model_calls == 3

    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(schema.spend_months))).all()
        assert sorted(tuple(row) for row in rows) == [
            ("2025-12", 0, 110, 1, True),
            ("2026-01", 3_000, 220, 2, False),
        ]
        assert await month_history(conn, NOW) == expected
    # A second night adds nothing, since the calls are gone.
    await housekeep(engine, NOW + DAY)
    async with engine.connect() as conn:
        assert await month_history(conn, NOW + DAY) == expected


async def test_month_history_adds_what_is_left_to_the_pruned_sum(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    await seed.put(
        schema.spend_months, month="2026-02", cost_micro=1_000, tokens=50, calls=1, unpriced=False
    )
    await seed.call(at(2026, 2, 20), None, "provider", 500)
    async with engine.connect() as conn:
        assert await month_history(conn, NOW) == [MonthSpend("2026-02", "0.001500", True, 160)]
        assert await month_history(conn, NOW, limit=0) == []


async def test_notices_with_a_dedupe_key_stay(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(False, False, True),
            url="json://example.org/hook",
            now_ms=NOW,
        )
    seed = Seed(engine, NOW)
    await seed.source(unreachable_since_ms=NOW - 201 * DAY)
    assert await raise_notices(engine, NOW - 200 * DAY) == 1
    async with engine.begin() as conn:
        await conn.execute(sa.update(schema.deliveries).values(status="sent"))
    (notice,) = await ids(engine, schema.notifications)

    pruned = await housekeep(engine, NOW)

    assert (pruned.deliveries, pruned.notifications) == (1, 0)
    assert await ids(engine, schema.notifications) == [notice]
    assert await raise_notices(engine, NOW) == 0


async def test_digest_goes_with_its_notifications_after_a_year(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    old = await seed.digest(NOW - 366 * DAY)
    old_notice = await seed.notification(
        "digest", NOW - 366 * DAY, digest_id=old, dedupe_key=f"digest:{NOW - 366 * DAY}"
    )
    await seed.delivery(old_notice, "sent")
    kept = await seed.digest(NOW - 300 * DAY)
    kept_notice = await seed.notification(
        "digest", NOW - 300 * DAY, digest_id=kept, dedupe_key=f"digest:{NOW - 300 * DAY}"
    )
    # Older than the runs' period, and kept all the same: the digest's page shows its delivery.
    kept_delivery = await seed.delivery(kept_notice, "sent")

    pruned = await housekeep(engine, NOW)

    assert await ids(engine, schema.digests) == [kept]
    assert await ids(engine, schema.notifications) == [kept_notice]
    assert await ids(engine, schema.deliveries) == [kept_delivery]
    assert (pruned.digests, pruned.notifications, pruned.deliveries) == (1, 1, 1)


async def detail(engine: AsyncEngine, issue_id: int) -> tuple[int, int, int, int, int]:
    spells = schema.observation_spells
    return (
        await count(engine, schema.issue_samples, schema.issue_samples.c.issue_id == issue_id),
        await count(engine, schema.issue_windows, schema.issue_windows.c.issue_id == issue_id),
        await count(engine, schema.issue_events, schema.issue_events.c.issue_id == issue_id),
        await count(engine, schema.issue_hours, schema.issue_hours.c.issue_id == issue_id),
        await count(engine, spells, spells.c.issue_id == issue_id),
    )


async def test_resolved_issue_keeps_its_row_and_loses_its_detail(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    old = NOW - 91 * DAY
    resolved = await seed.issue(
        source, stream, "ERROR gone", status="resolved", last_seen_ms=old, resolved_ms=old
    )
    still_open = await seed.issue(source, stream, "ERROR open", status="open", last_seen_ms=old)
    for issue_id in (resolved, still_open):
        await seed.insert(
            schema.issue_samples, issue_id=issue_id, at_ms=old, slot="first", text="ERROR"
        )
        await seed.insert(
            schema.issue_windows,
            issue_id=issue_id,
            stream_id=stream,
            onset_ms=old,
            lines=[[old, "ERROR"]],
            before=0,
            after=0,
            last_ms=old,
            created_ms=old,
        )
        await seed.insert(
            schema.issue_events, issue_id=issue_id, at_ms=old, type="created", detail={}
        )
        await seed.put(schema.issue_hours, issue_id=issue_id, hour_ms=old, count=3)
        await seed.spell(issue_id, old, old)
    async with engine.connect() as conn:
        before = (await conn.execute(sa.select(schema.issues).order_by(schema.issues.c.id))).all()

    pruned = await housekeep(engine, NOW)

    assert pruned.issue_details == 5
    assert await detail(engine, resolved) == (0, 0, 0, 0, 0)
    assert await detail(engine, still_open) == (1, 1, 1, 1, 1)
    async with engine.connect() as conn:
        after = (await conn.execute(sa.select(schema.issues).order_by(schema.issues.c.id))).all()
    assert after == before


async def pruned_before(engine: AsyncEngine) -> int | None:
    async with engine.connect() as conn:
        return await resolved_pruned_before(conn)


async def test_the_highest_cutoff_of_resolved_issues_is_recorded(engine: AsyncEngine) -> None:
    assert await pruned_before(engine) is None
    await keep(engine, resolved=7)
    await housekeep(engine, NOW)
    assert await pruned_before(engine) == NOW - 7 * DAY
    # A longer period later never lowers it: what went is gone.
    await keep(engine, resolved=14)
    await housekeep(engine, NOW + DAY)
    assert await pruned_before(engine) == NOW - 7 * DAY
    await housekeep(engine, NOW + 8 * DAY)
    assert await pruned_before(engine) == NOW - 6 * DAY


async def test_a_cutoff_that_is_not_a_number_reads_as_none(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "INSERT INTO settings (key, value) VALUES (?, ?)", (RESOLVED_PRUNED_BEFORE, '"x"')
        )
    assert await pruned_before(engine) is None
    await housekeep(engine, NOW)
    assert await pruned_before(engine) == NOW - 90 * DAY


async def test_placeholder_unused_goes_but_each_kinds_highest_number_stays(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    unused = NOW - 181 * DAY
    for number in (1, 2, 3):
        await seed.put(
            schema.placeholders,
            kind="ip",
            value=f"192.0.2.{number}",
            number=number,
            last_used_ms=unused,
        )
    await seed.put(
        schema.placeholders, kind="host", value="a.example.org", number=1, last_used_ms=unused
    )
    await seed.put(
        schema.placeholders, kind="host", value="b.example.org", number=2, last_used_ms=NOW - DAY
    )

    assert (await housekeep(engine, NOW)).placeholders == 3

    p = schema.placeholders.c
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(p.kind, p.value, p.number))).all()
    assert sorted(tuple(row) for row in left) == [
        ("host", "b.example.org", 2),
        ("ip", "192.0.2.3", 3),
    ]
    # The highest number kept means a forgotten number is never handed out again.
    async with engine.begin() as conn:
        hidden = await prepare_placeholders(conn, ["192.0.2.1"], now_ms=NOW)
    assert hidden.hide("192.0.2.1") == "ip-4"


async def test_nothing_old_prunes_nothing(engine: AsyncEngine) -> None:
    assert await housekeep(engine, NOW) == NOTHING


async def test_logs_the_counts_once(engine: AsyncEngine, caplog: pytest.LogCaptureFixture) -> None:
    await Seed(engine, NOW).run(NOW - 91 * DAY)
    with caplog.at_level(logging.INFO, logger="panoptes.store.housekeeping"):
        await housekeep(engine, NOW)
    (record,) = [r for r in caplog.records if r.name == "panoptes.store.housekeeping"]
    assert record.levelno == logging.INFO
    assert "1 run" in record.getMessage()


async def test_bounded_chunks_let_another_writer_in(
    engine: AsyncEngine, settings: Settings
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.runs),
            [
                {
                    "started_ms": NOW - 100 * DAY + n,
                    "events_read": 0,
                    "candidates": 0,
                    "patterns": 0,
                    "known_or_ignored": 0,
                    "new_issues": 0,
                    "truncated_streams": 0,
                }
                for n in range(5 * CHUNK)
            ],
        )
    # A connection of its own, as a pass would have.
    other = create_engine(settings.database_path)
    written: list[int] = []

    async def write() -> None:
        async with asyncio.timeout(5), other.begin() as conn:
            await conn.execute(
                sa.insert(schema.runs).values(
                    started_ms=NOW,
                    events_read=0,
                    candidates=0,
                    patterns=0,
                    known_or_ignored=0,
                    new_issues=0,
                    truncated_streams=0,
                )
            )
        written.append(1)

    async def between() -> None:
        # Housekeeping holds no transaction here, so a pass's write gets in at once.
        await write()

    try:
        pruned = await housekeep(engine, NOW, between_chunks=between)
    finally:
        await other.dispose()
    assert pruned.runs == 5 * CHUNK
    assert len(written) >= 5
    assert await count(engine, schema.runs) == len(written)


async def test_a_quiet_streams_steady_hours_stay(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    last = NOW - 100 * DAY
    stream = await seed.stream(await seed.source(), "app", last_event_ms=last)
    hour = last - last % (60 * MIN)
    for back in range(STEADY_HOURS + 3):
        await seed.hours(stream, hour - back * 60 * MIN, 1)
    pruned = await housekeep(engine, NOW)
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.stream_hours.c.hour_ms))).scalars().all()
    # The silence check reads the hours after its last event's hour less STEADY_HOURS.
    assert set(range(hour - (STEADY_HOURS - 1) * 60 * MIN, hour + 1, 60 * MIN)) <= set(left)
    assert pruned.stream_hours == STEADY_HOURS + 3 - len(left) > 0


async def test_a_months_calls_pruned_over_two_nights_add_up(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await keep(engine, runs=7)
    seed = Seed(engine, NOW)
    await seed.call(at(2026, 1, 3), None, "provider", 1_000)
    await seed.call(at(2026, 1, 25), None, "unpriced")
    # The first night reaches only the first call.
    monkeypatch.setattr(
        "panoptes.store.housekeeping._previous_month_start_ms", lambda _now: at(2026, 1, 10)
    )
    assert (await housekeep(engine, NOW)).model_calls == 1
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(schema.spend_months))).all()
    assert [tuple(row) for row in rows] == [("2026-01", 1_000, 110, 1, False)]
    monkeypatch.undo()
    await keep(engine, runs=7)
    assert (await housekeep(engine, NOW)).model_calls == 1
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(schema.spend_months))).all()
        history = await month_history(conn, NOW)
    assert [tuple(row) for row in rows] == [("2026-01", 1_000, 220, 2, True)]
    assert history == [MonthSpend("2026-01", "0.001000", False, 220)]


async def test_housekeeping_prunes_old_settled_windows(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    windows = schema.maintenance_windows

    async def window(start_ms: int, settled_ms: int | None) -> int:
        window_id = await seed.insert(
            windows,
            start_ms=start_ms,
            end_ms=start_ms + 15 * MIN,
            limit_ms=start_ms + 60 * MIN,
            settled_ms=settled_ms,
        )
        await seed.insert(
            schema.maintenance_events,
            window_id=window_id,
            source_id=source,
            kind="docker_restarted",
            at_ms=start_ms,
            detected_ms=start_ms,
            detail={"containers": "4"},
        )
        return window_id

    await window(NOW - 92 * DAY, NOW - 91 * DAY)
    kept = await window(NOW - 90 * DAY, NOW - 89 * DAY)
    # A window never settled is never pruned, however old.
    open_ = await window(NOW - 200 * DAY, None)

    pruned = await housekeep(engine, NOW)

    assert pruned.maintenance_windows == 1
    assert await ids(engine, windows) == [kept, open_]
    events = schema.maintenance_events
    assert await count(engine, events) == 2
    assert await count(engine, events, events.c.window_id.not_in([kept, open_])) == 0


async def test_bursts_and_routine_runs_go_after_the_runs_period(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.bursts),
            [
                {
                    "stream_id": stream,
                    "fingerprint": "",
                    "start_ms": s,
                    "end_ms": s + MIN,
                    "lines": 3,
                }
                for s in (NOW - 91 * DAY, NOW - 89 * DAY)
            ],
        )
    routine = await seed.insert(
        schema.routines,
        source_id=source,
        stream_id=stream,
        fingerprint="",
        members=[],
        name="Backup",
        period_minutes=1440,
        weekdays=127,
        phase_minute=0,
        tolerance_minutes=5,
        usual_minutes=10,
        long_minutes=12,
        on_miss="digest",
        origin="owner",
        created_ms=NOW - 100 * DAY,
    )
    for slot in (NOW - 91 * DAY, NOW - 89 * DAY):
        await seed.put(schema.routine_runs, routine_id=routine, slot_ms=slot, state="missed")
    pruned = await housekeep(engine, NOW)
    assert (pruned.bursts, pruned.routine_runs) == (1, 1)
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.bursts.c.start_ms))).scalars().all()
        runs = (await conn.execute(sa.select(schema.routine_runs.c.slot_ms))).scalars().all()
    assert left == [NOW - 89 * DAY]
    assert runs == [NOW - 89 * DAY]


async def test_a_spike_goes_after_the_runs_period_from_when_it_ended(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    source = await seed.source()
    stream = await seed.stream(source, "app")
    other = await seed.stream(source, "db")
    for stream_id, end in ((stream, NOW - 91 * DAY), (stream, NOW - 89 * DAY), (other, None)):
        await seed.insert(
            schema.spikes,
            stream_id=stream_id,
            start_ms=NOW - 100 * DAY,
            last_ms=end or NOW,
            end_ms=end,
            lines=900,
            usual=10,
            times_usual=90,
            top=[],
            created_ms=NOW - 100 * DAY,
        )

    pruned = await housekeep(engine, NOW)

    assert pruned.spikes == 1
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.spikes.c.end_ms))).scalars().all()
    assert sorted(left, key=lambda e: e or 0) == [None, NOW - 89 * DAY]


async def test_programs_calls_go_after_ninety_days_on_a_quiet_hub(engine: AsyncEngine) -> None:
    # Calls are pruned as each is recorded, too; a hub no program calls any more still lets them
    # go after their 90 days.
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.mcp_audit),
            [
                {"tool": "overview", "outcome": "ok", "at_ms": NOW - 91 * DAY},
                {
                    "tool": "get",
                    "outcome": "refused",
                    "error_code": "scope",
                    "at_ms": NOW - 95 * DAY,
                },
                {"tool": "overview", "outcome": "ok", "at_ms": NOW - 89 * DAY},
            ],
        )
    assert (await housekeep(engine, NOW)).mcp_audit == 2
    async with engine.connect() as conn:
        left = (await conn.execute(sa.select(schema.mcp_audit.c.at_ms))).scalars().all()
    assert left == [NOW - 89 * DAY]
