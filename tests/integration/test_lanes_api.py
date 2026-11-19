from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.store.views import read_lanes
from seed import DAY, MIN, H, Seed

BOUNDS = "hours must be a whole number from 1 to 72."


@pytest.fixture
def clock(clock: Clock) -> Clock:
    # Half past the hour, so that the current hour has begun and holds time on either side.
    clock.advance(30 * MIN)
    return clock


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


def hour_of(seed: Seed, back: int) -> int:
    """The start of the clock hour `back` hours before the current one."""
    return seed.now_ms - seed.now_ms % H - back * H


async def lanes(client: AsyncClient, **query: str | int) -> dict[str, Any]:
    r = await client.get("/api/sources/lanes", params=query)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def lane_of(body: dict[str, Any], source_id: int) -> dict[str, Any]:
    found: dict[str, Any] = next(lane for lane in body["lanes"] if lane["source_id"] == source_id)
    return found


async def test_events_are_summed_per_host_per_clock_hour(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    db = await seed.stream(source, "db")
    quiet = await seed.stream(source, "quiet", ignored=True)
    other = await seed.source("backup-1")
    elsewhere = await seed.stream(other, "job")
    await seed.hours(app, hour_of(seed, 0), 3)
    await seed.hours(db, hour_of(seed, 0), 4)
    await seed.hours(quiet, hour_of(seed, 0), 5)
    await seed.hours(app, hour_of(seed, 1), 2)
    await seed.hours(elsewhere, hour_of(seed, 1), 9)
    # Outside the window, and so not read.
    await seed.hours(app, hour_of(seed, 72), 100)

    body = await lanes(signed_in)

    assert body["first_hour_ms"] == hour_of(seed, 71)
    assert body["hours"] == 72
    assert [lane["source_id"] for lane in body["lanes"]] == [source, other]
    events = lane_of(body, source)["events"]
    assert len(events) == 72
    assert events[-1] == 12 and events[-2] == 2
    assert set(events[:-2]) == {0}
    assert lane_of(body, other)["events"][-2:] == [9, 0]


async def test_a_new_host_and_a_gap(signed_in: AsyncClient, seed: Seed) -> None:
    new = await seed.source("web-1", created_ms=seed.now_ms - 5 * H)
    new_stream = await seed.stream(new, "app")
    await seed.hours(new_stream, hour_of(seed, 3), 7)
    stopped = await seed.source("web-2")
    stopped_stream = await seed.stream(stopped, "app")
    await seed.hours(stopped_stream, hour_of(seed, 10), 4)
    await seed.hours(stopped_stream, hour_of(seed, 2), 6)

    body = await lanes(signed_in)

    # Created in the hour five back, which is cell 66 of 72.
    events = lane_of(body, new)["events"]
    assert events[:66] == [None] * 66
    assert events[66:] == [0, 0, 7, 0, 0, 0]
    gap = lane_of(body, stopped)["events"]
    assert gap[61] == 4 and gap[69] == 6
    assert gap[62:69] == [0] * 7 and gap[70:] == [0, 0]
    assert None not in gap


async def test_marks_of_a_worse_issue(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "db")
    await seed.issue(
        source,
        stream,
        "ERROR replication lag",
        status="worse",
        episode_started_ms=hour_of(seed, 5) + 10 * MIN,
        escalated_ms=hour_of(seed, 2) + 10 * MIN,
    )

    marks = lane_of(await lanes(signed_in), source)["marks"]

    assert marks[-6:] == ["earlier", "earlier", "earlier", "now", "now", "now"]
    assert set(marks[:-6]) == {None}


async def test_a_digest_issue_and_a_silent_stream_mark_nothing(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    await seed.issue(source, stream, "WARN slow", status="open", severity="digest")
    await seed.observation(source, stream, "silent", status="new")

    lane = lane_of(await lanes(signed_in), source)

    assert set(lane["marks"]) == {None}
    assert lane["need"] == {"reason": "silent", "title": "observation silent", "stream": "app"}


async def test_an_alerted_issue_since_resolved(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    started = hour_of(seed, 8) + 20 * MIN
    alerted = await seed.issue(
        source,
        stream,
        "ERROR crash",
        status="resolved",
        episode_started_ms=started,
        resolved_ms=hour_of(seed, 6) + 5 * MIN,
    )
    await seed.insert(
        schema.issue_events, issue_id=alerted, at_ms=started + MIN, type="alert_sent", detail={}
    )
    # An alert of an earlier episode does not make this one's hours.
    unalerted = await seed.issue(
        source,
        stream,
        "ERROR other",
        status="resolved",
        episode_started_ms=hour_of(seed, 3),
        resolved_ms=hour_of(seed, 1),
    )
    await seed.insert(
        schema.issue_events,
        issue_id=unalerted,
        at_ms=hour_of(seed, 4),
        type="alert_sent",
        detail={},
    )
    # One resolved before the window is not drawn.
    old = await seed.issue(
        source,
        stream,
        "ERROR old",
        status="resolved",
        episode_started_ms=seed.now_ms - 4 * DAY,
        resolved_ms=hour_of(seed, 72),
    )
    await seed.insert(
        schema.issue_events,
        issue_id=old,
        at_ms=seed.now_ms - 4 * DAY,
        type="alert_sent",
        detail={},
    )

    marks = lane_of(await lanes(signed_in), source)["marks"]

    assert marks[-9:] == ["alerted"] * 3 + [None] * 6
    assert set(marks[:-9]) == {None}


async def test_outages_are_red(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.observation(source, None, "unreachable", status="resolved")
    # Opened before the window: the event before it says the source was out of reach as it began.
    for back, minutes, kind in [
        (80, 0, "created"),
        (70, 30, "resolved"),
        (40, 0, "returned"),
        (38, 0, "resolved"),
    ]:
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=hour_of(seed, back) + minutes * MIN,
            type=kind,
            detail={},
        )
    # Not yet past its threshold, so with no issue, but out of reach all the same.
    waiting = await seed.source("backup-1", unreachable_since_ms=hour_of(seed, 1) + 40 * MIN)

    body = await lanes(signed_in)

    marks = lane_of(body, source)["marks"]
    assert marks[:2] == ["down", "down"]
    assert [i for i, mark in enumerate(marks) if mark == "down"] == [0, 1, 31, 32]
    assert lane_of(body, waiting)["marks"][-3:] == [None, "down", "down"]
    assert lane_of(body, waiting)["need"] == {
        "reason": "unreachable",
        "title": "The source cannot be reached",
        "stream": None,
    }


async def test_a_host_turned_off_while_out_of_reach_is_not_red(
    signed_in: AsyncClient, seed: Seed
) -> None:
    # Turned off, it is not read again, so its outage is never resolved: red would last for ever.
    off = await seed.source("web-1", enabled=False)
    on = await seed.source("web-2")
    for source in (off, on):
        outage = await seed.observation(source, None, "unreachable", status="open")
        await seed.insert(
            schema.issue_events,
            issue_id=outage,
            at_ms=hour_of(seed, 3),
            type="created",
            detail={},
        )

    body = await lanes(signed_in)

    assert "down" not in lane_of(body, off)["marks"]
    assert lane_of(body, on)["marks"][-4:] == ["down"] * 4


async def test_need_and_can_wait(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    db = await seed.stream(source, "db")
    await seed.issue(source, app, "ERROR new one", status="new")
    await seed.issue(
        source,
        db,
        "ERROR replication lag",
        status="worse",
        escalated_ms=seed.now_ms - 10 * MIN,
    )
    await seed.issue(source, app, "WARN slow", status="open", severity="digest")
    await seed.issue(source, db, "WARN slower", status="open", severity="digest")
    await seed.issue(source, db, "WARN muted", status="open", severity="digest", pin="ignore")
    off = await seed.source("web-1", enabled=False)
    off_stream = await seed.stream(off, "app")
    await seed.issue(off, off_stream, "ERROR left behind", status="new")
    unread = await seed.source("web-2")
    await seed.stream(unread, "broken", last_error="Docker refused the read.")
    await seed.issue(unread, None, "ERROR raised", status="new")
    quiet = await seed.source("db-1")

    body = await lanes(signed_in)

    assert lane_of(body, source)["need"] == {
        "reason": "worse",
        "title": "ERROR replication lag",
        "stream": "db",
    }
    assert lane_of(body, source)["can_wait"] == 2
    assert lane_of(body, off)["need"] is None
    assert lane_of(body, off)["can_wait"] == 0
    assert lane_of(body, unread)["need"] == {
        "reason": "unread",
        "title": "The stream could not be read",
        "stream": "broken",
    }
    assert lane_of(body, quiet) == {
        "source_id": quiet,
        "events": [0] * 72,
        "marks": [None] * 72,
        "need": None,
        "can_wait": 0,
    }


async def test_hours_bounds(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    for bad in ("0", "73", "x", "", "1.5", "-1"):
        r = await signed_in.get("/api/sources/lanes", params={"hours": bad})
        assert r.status_code == 422, bad
        assert r.json() == {"detail": BOUNDS}
    assert (await lanes(signed_in))["hours"] == 72
    body = await lanes(signed_in, hours=24)
    assert body["hours"] == 24 and body["first_hour_ms"] == hour_of(seed, 23)
    assert len(lane_of(body, source)["events"]) == 24
    assert len(lane_of(body, source)["marks"]) == 24
    assert (await lanes(signed_in, hours=1))["first_hour_ms"] == hour_of(seed, 0)


async def test_lanes_need_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/sources/lanes")).status_code == 401


async def count_queries(engine: AsyncEngine, now_ms: int) -> int:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    sa.event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with engine.connect() as conn:
            await read_lanes(conn, now_ms=now_ms)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", record)
    return len(statements)


async def test_the_queries_do_not_grow_with_the_sources(engine: AsyncEngine, seed: Seed) -> None:
    async def one_more(name: str) -> None:
        source = await seed.source(name, unreachable_since_ms=seed.now_ms - H)
        stream = await seed.stream(source, "app", last_error="Docker refused the read.")
        await seed.hours(stream, hour_of(seed, 1), 3)
        await seed.issue(source, stream, "ERROR one", status="worse")
        await seed.issue(source, stream, "WARN two", status="open", severity="digest")
        outage = await seed.observation(source, None, "unreachable", status="open")
        await seed.insert(
            schema.issue_events, issue_id=outage, at_ms=seed.now_ms - H, type="created", detail={}
        )

    await one_more("db-1")
    few = await count_queries(engine, seed.now_ms)
    for name in ("web-1", "web-2", "backup-1"):
        await one_more(name)
    assert await count_queries(engine, seed.now_ms) == few
