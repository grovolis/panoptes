"""Routines as the hub keeps them: the producer that offers them, accepting and undoing, and the
routes the Hosts panel reads and changes them through."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.learning.routines import KIND, ROUTINES, SKIPPED
from panoptes.pipeline.bursts import WHOLE, Gather
from panoptes.pipeline.routines import Schedule, local_ms
from panoptes.store import routines as routine_store
from panoptes.store.bursts import add_bursts
from panoptes.store.notify import set_notification_settings
from panoptes.store.pipeline import save_last_event
from panoptes.store.settings import set_pipeline_settings
from panoptes.store.suggestions import Outcome, accept, get, offer, undo
from seed import DAY, MIN, H, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture(autouse=True)
async def utc(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "UTC"})


def midnight(now_ms: int) -> int:
    return now_ms - now_ms % DAY


async def runs_every_evening(
    seed: Seed, stream: int, days: int = 20, minute: int = 19 * 60 + 10
) -> None:
    """A job that began at `minute` past midnight UTC on each of the last `days` days, with the
    hours of those days read whole."""
    today = midnight(seed.now_ms)
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.bursts),
            [
                {
                    "stream_id": stream,
                    "fingerprint": "",
                    "start_ms": today - n * DAY + minute * MIN,
                    "end_ms": today - n * DAY + minute * MIN + 40 * MIN,
                    "lines": 300,
                }
                for n in range(days, 0, -1)
            ],
        )
        await conn.execute(
            sa.insert(schema.stream_read_hours),
            [
                {"stream_id": stream, "hour_ms": hour}
                for hour in range(today - 28 * DAY - H, today + H, H)
            ],
        )


async def suggested(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(
            await conn.execute(
                sa.select(schema.suggestions).where(schema.suggestions.c.kind == KIND)
            )
        )


async def produce(engine: AsyncEngine, now_ms: int) -> None:
    produced = await ROUTINES(engine, now_ms)
    async with engine.begin() as conn:
        await offer(conn, KIND, produced.proposed, now_ms)


async def test_a_job_every_evening_is_offered_and_accepting_watches_it(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "backup")
    await runs_every_evening(seed, stream)
    await produce(engine, seed.now_ms)
    [row] = await suggested(engine)
    assert row.dedupe_key == f"stream:{stream}"
    assert row.title == "Learn Backup as a routine, every evening at 19:10"
    assert row.why.startswith(
        "It began within 5 minutes of 19:10 on 14 of the 14 days it could be judged in, and "
        "logged little at other times. A run usually takes 40 minutes."
    )
    assert row.proposal == {
        "period_minutes": 1440,
        "weekdays": 127,
        "phase_minute": 19 * 60 + 10,
        "tolerance_minutes": 5,
        "frame": "local",
        "learned_offset_minutes": None,
    }
    assert (row.source_id, row.stream_id) == (source, stream)
    decided = await accept(engine, row.id, row.revision, seed.now_ms)
    assert decided.outcome is Outcome.DONE
    async with engine.connect() as conn:
        routine = await routine_store.for_stream(conn, stream)
    assert routine is not None
    assert (routine.name, routine.on_miss, routine.origin) == ("Backup", "digest", "suggestion")
    assert (routine.usual_minutes, routine.suggestion_id) == (40, row.id)
    assert routine.judged_ms == seed.now_ms
    # A stream with a routine is not offered another.
    assert (await ROUTINES(engine, seed.now_ms + DAY)).proposed == []
    async with engine.connect() as conn:
        found = await get(conn, row.id)
    assert found is not None
    undone = await undo(engine, row.id, found.revision, seed.now_ms + 1)
    assert undone.outcome is Outcome.DONE
    async with engine.connect() as conn:
        assert await routine_store.for_stream(conn, stream) is None


async def test_too_little_history_offers_nothing(engine: AsyncEngine, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "backup")
    await runs_every_evening(seed, stream, days=8)
    assert (await ROUTINES(engine, seed.now_ms)).proposed == []


async def test_a_short_retention_skips_the_night(engine: AsyncEngine, seed: Seed) -> None:
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, {"keep_runs_days": 14})
    assert (await ROUTINES(engine, seed.now_ms)).skipped == SKIPPED


async def test_a_gone_or_ignored_stream_is_not_offered(engine: AsyncEngine, seed: Seed) -> None:
    source = await seed.source()
    gone = await seed.stream(source, "backup", gone=True)
    ignored = await seed.stream(source, "archive", ignored=True)
    for stream in (gone, ignored):
        await runs_every_evening(seed, stream)
    assert (await ROUTINES(engine, seed.now_ms)).proposed == []


async def test_accept_refuses_a_stream_gone_since(engine: AsyncEngine, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "backup")
    await runs_every_evening(seed, stream)
    await produce(engine, seed.now_ms)
    [row] = await suggested(engine)
    await seed.update(schema.streams, stream, gone=True)
    decided = await accept(engine, row.id, row.revision, seed.now_ms)
    assert decided.outcome is Outcome.NOT_APPLICABLE
    assert decided.sentence == "This stream is no longer there."


async def make(seed: Seed, source: int, stream: int, **values: Any) -> int:
    row: dict[str, Any] = {
        "source_id": source,
        "stream_id": stream,
        "fingerprint": "",
        "members": [],
        "name": "Backup",
        "period_minutes": 1440,
        "weekdays": 127,
        "phase_minute": 19 * 60 + 10,
        "tolerance_minutes": 10,
        "usual_minutes": 40,
        "long_minutes": 55,
        "on_miss": "digest",
        "origin": "suggestion",
        "created_ms": seed.now_ms - 20 * DAY,
    }
    return await seed.insert(schema.routines, **(row | values))


async def test_the_hosts_panel_reads_routines_with_runs_and_those_offered(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    backup = await seed.stream(source, "backup")
    vacuum = await seed.stream(source, "vacuum")
    routine = await make(seed, source, backup)
    today = midnight(seed.now_ms)
    for n, state in ((9, "ok"), (2, "missed"), (1, "ok")):
        slot = today - n * DAY + (19 * 60 + 10) * MIN
        started = None if state == "missed" else slot + MIN
        await seed.put(
            schema.routine_runs,
            routine_id=routine,
            slot_ms=slot,
            start_ms=started,
            end_ms=None if started is None else started + 40 * MIN,
            state=state,
        )
    await seed.suggestion(
        KIND,
        f"stream:{vacuum}",
        source_id=source,
        stream_id=vacuum,
        proposal={
            "period_minutes": 1440,
            "weekdays": 127,
            "phase_minute": 210,
            "tolerance_minutes": 5,
        },
        evidence={"stream_id": vacuum, "name": "Vacuum", "usual_minutes": 1, "long_minutes": 1},
    )
    from_ms = today - 6 * DAY
    response = await signed_in.get(f"/api/sources/{source}/routines?from_ms={from_ms}")
    assert response.status_code == 200
    body = response.json()
    assert body["from_ms"] == from_ms
    [one] = body["routines"]
    assert one["id"] == routine
    assert (one["name"], one["stream"]["name"], one["on_miss"]) == ("Backup", "backup", "digest")
    assert one["schedule"] == {
        "period_minutes": 1440,
        "weekdays": 127,
        "phase_minute": 19 * 60 + 10,
        "tolerance_minutes": 10,
        "frame": "local",
        "learned_offset_minutes": None,
    }
    # Only the runs since the page's first day; the last run that began, however long ago.
    assert [r["state"] for r in one["runs"]] == ["missed", "ok"]
    assert one["last_run"]["slot_ms"] == today - DAY + (19 * 60 + 10) * MIN
    assert one["issue"] is None
    [waiting] = body["offered"]
    assert waiting["name"] == "Vacuum"
    assert waiting["stream"] == {"id": vacuum, "name": "vacuum"}
    assert (await signed_in.get("/api/sources/999/routines")).status_code == 404
    late = today - 30 * DAY
    assert (
        await signed_in.get(f"/api/sources/{source}/routines?from_ms={late}")
    ).status_code == 422


async def test_rename_choose_and_forget(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "wal-archiver")
    suggestion = await seed.suggestion(
        KIND, f"stream:{stream}", status="accepted", decided_ms=seed.now_ms - DAY, stream_id=stream
    )
    routine = await make(seed, source, stream, name="Wal-archiver", suggestion_id=suggestion)
    path = f"/api/routines/{routine}"
    response = await signed_in.patch(
        path,
        json={"name": "  WAL archive  ", "on_miss": "alert"},
        headers=await csrf_headers(signed_in),
    )
    assert response.status_code == 204
    async with engine.connect() as conn:
        found = await routine_store.get(conn, routine)
    assert found is not None
    assert (found.name, found.on_miss) == ("WAL archive", "alert")
    for body, field in (
        ({"name": ""}, "name"),
        ({"name": "x" * 61}, "name"),
        ({"name": "token sk-ant-api03-" + "a" * 40}, "name"),
        ({"on_miss": "page"}, "on_miss"),
        ({"colour": "red"}, "unknown"),
    ):
        refused = await signed_in.patch(path, json=body, headers=await csrf_headers(signed_in))
        assert refused.status_code == 422, body
        assert field in refused.json()["fields"]
    headers = await csrf_headers(signed_in)
    assert (
        await signed_in.patch("/api/routines/999", json={"name": "A"}, headers=headers)
    ).status_code == 404
    assert (await signed_in.delete(path, headers=headers)).status_code == 204
    assert (await signed_in.delete(path, headers=headers)).status_code == 404
    async with engine.connect() as conn:
        assert await routine_store.get(conn, routine) is None
        status = (
            await conn.execute(
                sa.select(schema.suggestions.c.status).where(schema.suggestions.c.id == suggestion)
            )
        ).scalar_one()
    # Remembered as dismissed, so that the same routine is not offered again for a while.
    assert status == "dismissed"
    await runs_every_evening(seed, stream)
    await produce(engine, seed.now_ms)
    assert [r.status for r in await suggested(engine)] == ["dismissed"]


async def test_the_usual_length_follows_the_latest_runs(engine: AsyncEngine, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "backup")
    routine = await make(seed, source, stream)
    today = midnight(seed.now_ms)
    for n in range(1, 16):
        slot = today - n * DAY
        await seed.put(
            schema.routine_runs,
            routine_id=routine,
            slot_ms=slot,
            start_ms=slot,
            end_ms=slot + (60 if n > 14 else 20) * MIN,
            state="ok",
        )
    await ROUTINES(engine, seed.now_ms)
    async with engine.connect() as conn:
        found = await routine_store.get(conn, routine)
    assert found is not None
    assert (found.usual_minutes, found.long_minutes) == (20, 20)


async def through_passes(seed: Seed, stream: int, starts: list[int], now_ms: int) -> None:
    """A run of 40 minutes at each of `starts`, written as the passes write them: the last stays
    open on the stream, since nothing has begun after it, and every hour is read whole."""
    async with seed.engine.begin() as conn:
        for start in starts:
            gather = Gather()
            for minute in range(0, 41, 10):
                gather.add(WHOLE, start + minute * MIN)
            found = gather.found[WHOLE]
            closed = await save_last_event(conn, stream, found[-1].end_ms, found)
            await add_bursts(conn, stream, closed, [])
        first = starts[0] - starts[0] % H - 29 * DAY
        await conn.execute(
            sa.insert(schema.stream_read_hours),
            [{"stream_id": stream, "hour_ms": hour} for hour in range(first, now_ms + H, H)],
        )


async def test_a_daily_job_counts_its_latest_run_though_it_is_still_open(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "backup", last_event_ms=None)
    today = midnight(seed.now_ms)
    await through_passes(
        seed, stream, [today - n * DAY + 19 * H for n in range(20, 0, -1)], seed.now_ms
    )
    await produce(engine, seed.now_ms)
    [row] = await suggested(engine)
    assert row.why.startswith("It began within 5 minutes of 19:00 on 14 of the 14 days")


async def test_a_weekly_job_is_offered_from_the_runs_the_passes_wrote(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "archive", last_event_ms=None)
    today = midnight(seed.now_ms)
    # The nightly step on a Thursday at 03:30, after five Wednesdays at 11:00.
    thursday = today + ((3 - datetime.fromtimestamp(today / 1000, UTC).weekday()) % 7) * DAY
    now_ms = thursday + 3 * H + 30 * MIN
    starts = [thursday - DAY - n * 7 * DAY + 11 * H for n in range(4, -1, -1)]
    await through_passes(seed, stream, starts, now_ms)
    await produce(engine, now_ms)
    [row] = await suggested(engine)
    assert row.title == "Learn Archive as a routine, Wednesdays at 11:00"


LONDON = ZoneInfo("Europe/London")


def utc_ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


async def daily_runs(seed: Seed, stream: int, starts: list[int]) -> None:
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.bursts),
            [
                {
                    "stream_id": stream,
                    "fingerprint": "",
                    "start_ms": start,
                    "end_ms": start + 20 * MIN,
                    "lines": 50,
                }
                for start in starts
            ],
        )


async def read_whole(seed: Seed, stream: int, lo_ms: int, hi_ms: int) -> None:
    async with seed.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_read_hours),
            [{"stream_id": stream, "hour_ms": h} for h in range(lo_ms - lo_ms % H, hi_ms, H)],
        )


async def judge(seed: Seed, stream: int, now_ms: int, zone: Any = LONDON) -> list[str]:
    async with seed.engine.begin() as conn:
        await routine_store.judge_stream(conn, stream, now_ms, zone)
        return list(await conn.scalars(sa.select(schema.routine_runs.c.state)))


async def test_a_job_kept_in_utc_learned_in_summer_is_not_missed_after_the_clocks_go_back(
    engine: AsyncEngine, seed: Seed
) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Europe/London"})
    source = await seed.source("db-1")
    stream = await seed.stream(source, "backup", last_event_ms=None)
    first, learned = utc_ms(2026, 7, 20), utc_ms(2026, 8, 20, 12)
    await read_whole(seed, stream, first - DAY, utc_ms(2026, 11, 10))
    await daily_runs(seed, stream, [utc_ms(2026, 7, 20, 2) + n * DAY for n in range(31)])
    await produce(engine, learned)
    [row] = await suggested(engine)
    assert row.title == "Learn Backup as a routine, every night at 03:00"
    assert (row.proposal["frame"], row.proposal["learned_offset_minutes"]) == ("either", 60)
    assert (await accept(engine, row.id, row.revision, learned)).outcome is Outcome.DONE
    # It keeps 02:00 by UTC's clock, through the change on 25 October.
    await daily_runs(seed, stream, [utc_ms(2026, 8, 20, 2) + n * DAY for n in range(1, 80)])
    states = await judge(seed, stream, utc_ms(2026, 11, 3, 12))
    assert states and "missed" not in states
    async with engine.connect() as conn:
        routine = await routine_store.for_stream(conn, stream)
    assert routine is not None
    s = routine.schedule
    assert (s.frame, s.phase_minute, s.learned_offset_minutes) == ("utc", 2 * 60, None)
    # The digest's zone changing does not move a routine kept in UTC.
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "Asia/Tokyo"})
    states = await judge(seed, stream, utc_ms(2026, 11, 7, 12), ZoneInfo("Asia/Tokyo"))
    assert len(states) == 12 and set(states) == {"ok"}


async def test_a_job_kept_by_the_zones_clock_is_not_missed_across_the_change(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source("db-1")
    stream = await seed.stream(source, "backup", last_event_ms=None)
    days = [date(2026, 10, 15) + timedelta(days=n) for n in range(20)]
    await daily_runs(seed, stream, [local_ms(day, 3 * 60 + 30, LONDON) for day in days])
    await read_whole(seed, stream, utc_ms(2026, 10, 14), utc_ms(2026, 11, 5))
    async with engine.begin() as conn:
        await routine_store.create(
            conn,
            source_id=source,
            stream_id=stream,
            name="Backup",
            schedule=Schedule(1440, 127, 3 * 60 + 30, 5),
            usual_minutes=20,
            long_minutes=20,
            origin="owner",
            now_ms=utc_ms(2026, 10, 21),
        )
    states = await judge(seed, stream, utc_ms(2026, 10, 28, 12))
    states = await judge(seed, stream, utc_ms(2026, 11, 3, 12))
    assert len(states) == 14 and set(states) == {"ok"}
