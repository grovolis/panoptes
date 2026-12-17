"""Everything that happened, newest first, a page at a time: what the timeline reads."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

EVENTS = "/api/events"
QUIET = {"status": "open", "severity": "digest"}


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def read(client: AsyncClient, **params: Any) -> dict[str, Any]:
    r = await client.get(EVENTS, params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def rows(client: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = (await read(client, **params))["events"]
    return found


def told(found: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(row["kind"], row["at_ms"]) for row in found]


async def event(seed: Seed, issue_id: int, at_ms: int, kind: str, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


async def test_an_issue_from_beginning_to_end(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    disk = await seed.issue(
        host,
        pg,
        "WARNING disk usage at <n>%",
        status="new",
        topic="Disk nearly full",
        count=44,
        verdict={"summary": "The data volume is at 94 %."},
        first_seen_ms=now - 4 * H,
        onset_ms=now - 4 * H,
    )
    await event(seed, disk, now - 4 * H, "created")
    story = await seed.insert(schema.stories, began_ms=now - 4 * H, created_ms=now - 4 * H)
    await seed.put(
        schema.story_members,
        story_id=story,
        issue_id=disk,
        onset_ms=now - 4 * H,
        joined_by="together",
    )
    lag = await seed.issue(
        host, pg, "replication lag <n> s", status="resolved", resolved_ms=now - H
    )
    await event(seed, lag, now - 3 * H, "created")
    await event(seed, lag, now - 2 * H, "resolved")
    await event(seed, lag, now - 90 * MIN, "returned")
    # What the owner resolved is told here, unlike on Today, and says so.
    await event(seed, lag, now - H, "resolved", by="owner")
    # Gone quiet: told at its last line, once the hub counts it stopped.
    quiet = await seed.issue(host, pg, "checkpoint retry", **QUIET, last_seen_ms=now - 13 * H)
    await seed.issue(host, pg, "not yet quiet", **QUIET, last_seen_ms=now - 11 * H)

    found = await rows(signed_in)
    assert told(found) == [
        ("issue_resolved", now - H),
        ("issue_returned", now - 90 * MIN),
        ("issue_resolved", now - 2 * H),
        ("issue_new", now - 3 * H),
        ("issue_new", now - 4 * H),
        ("issue_stopped", now - 13 * H),
    ]
    by_owner, back, by_itself, began, needs, stopped = found
    assert needs == {
        "kind": "issue_new",
        "at_ms": now - 4 * H,
        "until_ms": None,
        "source": {"id": host, "name": "db-1"},
        "stream": {"id": pg, "name": "postgres"},
        "issue": {
            "id": disk,
            "title": "WARNING disk usage at <n>%",
            "topic": "Disk nearly full",
            "bucket": "needs",
            "reason": "new",
            "summary": "The data volume is at 94 %.",
            "last_seen_ms": now - 5 * MIN,
            "resolved_ms": None,
            "resolved_by": None,
            "count": 44,
            "story_id": story,
        },
        "service": None,
        "host": None,
        "window": None,
        "alert": None,
        "spike": None,
        "spell": None,
    }
    # A spell lasts until the next resolve after it.
    assert (began["until_ms"], back["until_ms"]) == (now - 2 * H, now - H)
    assert (by_owner["issue"]["resolved_by"], by_itself["issue"]["resolved_by"]) == ("owner", None)
    assert (by_owner["issue"]["bucket"], by_owner["issue"]["resolved_ms"]) == (None, now - H)
    assert stopped["issue"]["id"] == quiet


async def test_services_and_hosts(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    old = now - 9 * DAY
    host = await seed.source("edge-1")
    printer = await seed.stream(host, "label-printer", first_seen_ms=now - 3 * H)
    ha = await seed.source("home", kind="home_assistant")
    core = await seed.stream(ha, "Core", image="Home Assistant Core", first_seen_ms=old)
    await seed.insert(
        schema.stream_changes,
        stream_id=core,
        at_ms=now - 6 * H,
        kind="updated",
        detail={"from": "2026.11.3", "to": "2026.12.1"},
    )
    scanner = await seed.stream(host, "scanner", first_seen_ms=old)
    silent = await seed.observation(host, scanner, "silent", **QUIET, title="scanner is silent")
    await event(seed, silent, now - 7 * H, "created")
    await event(seed, silent, now - 5 * H, "resolved")
    await seed.insert(schema.outages, source_id=host, start_ms=now - 9 * H, end_ms=now - 8 * H)

    found = await rows(signed_in)
    assert [(row["kind"], row["at_ms"], row["until_ms"]) for row in found] == [
        ("service_new", now - 3 * H, None),
        # The service logging again resolves its issue, which is told as the issue's.
        ("issue_resolved", now - 5 * H, None),
        ("service_updated", now - 6 * H, None),
        ("service_silent", now - 7 * H, now - 5 * H),
        ("host_back", now - 8 * H, None),
        ("host_unreachable", now - 9 * H, None),
    ]
    new, _, moved, quiet, back, down = found
    assert (new["stream"], new["service"]) == (
        {"id": printer, "name": "label-printer"},
        {"image": "example/app:1.0", "from": None, "to": None},
    )
    assert moved["service"] == {
        "image": "Home Assistant Core",
        "from": "2026.11.3",
        "to": "2026.12.1",
    }
    assert (quiet["issue"]["id"], quiet["service"]) == (silent, None)
    assert (back["host"], back["stream"]) == ({"issue_id": None, "since_ms": now - 9 * H}, None)
    assert down["host"] == {"issue_id": None, "since_ms": None}


async def test_an_alert_is_one_row_by_the_issue_it_was_sent_for(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    disk = await seed.issue(host, pg, "disk at <n>%", **QUIET)
    backup = await seed.issue(host, pg, "backup overran", **QUIET)
    phone = await seed.insert(
        schema.channels,
        name="Phone",
        kind="apprise",
        alerts=True,
        digest=False,
        notices=False,
        created_ms=now - DAY,
    )
    alert = await seed.notification("alert", now - 20 * MIN)
    await seed.put(
        schema.notification_issues, notification_id=alert, issue_id=backup, role="cool_down"
    )
    await seed.put(schema.notification_issues, notification_id=alert, issue_id=disk, role="sent")
    await seed.delivery(alert, "sent", channel_id=phone, sent_ms=now - 19 * MIN)
    await seed.delivery(alert, "failed")
    lost = await seed.notification("alert", now - 30 * MIN)
    await seed.put(schema.notification_issues, notification_id=lost, issue_id=backup, role="sent")
    await seed.delivery(lost, "failed")
    # Only of a host no longer watched: no row.
    off = await seed.source("off-1", enabled=False)
    gone = await seed.notification("alert", now - 40 * MIN)
    elsewhere = await seed.issue(off, None, "old trouble", **QUIET)
    await seed.put(
        schema.notification_issues, notification_id=gone, issue_id=elsewhere, role="sent"
    )

    found = await rows(signed_in, kind="alerts")
    assert told(found) == [("alert_sent", now - 20 * MIN), ("alert_sent", now - 30 * MIN)]
    first, second = found
    assert first["alert"] == {
        "id": alert,
        "sent_ms": now - 19 * MIN,
        "channels": ["Phone"],
        "more": 1,
    }
    assert (first["issue"]["id"], first["issue"]["title"], first["stream"]["name"]) == (
        disk,
        "disk at <n>%",
        "postgres",
    )
    assert (second["alert"]["sent_ms"], second["alert"]["channels"], second["issue"]["id"]) == (
        None,
        [],
        backup,
    )


async def test_a_window_of_maintenance_is_one_row_for_what_it_explained(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    ha = await seed.source("Home Assistant", kind="home_assistant")
    core = await seed.stream(ha, "core")
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 3 * H,
        end_ms=now - 2 * H,
        limit_ms=now - 2 * H,
        settled_ms=now - 2 * H,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=ha,
        stream_id=core,
        kind="ha_updated",
        at_ms=now - 3 * H,
        detected_ms=now - 3 * H,
        detail={"from": "2026.11.0", "to": "2026.12.0"},
    )
    for n in range(3):
        explained = await seed.issue(
            ha,
            core,
            f"Entity light.room_{n} is unavailable",
            status="resolved" if n else "open",
            maintenance_id=window,
        )
        await event(seed, explained, now - 3 * H + MIN, "created")
    # A window that explained nothing is no row.
    await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 5 * H,
        end_ms=now - 4 * H,
        limit_ms=now - 4 * H,
        settled_ms=now - 4 * H,
    )

    found = await rows(signed_in)
    assert told(found) == [("maintenance", now - 3 * H)]
    (row,) = found
    assert (row["until_ms"], row["source"], row["stream"]) == (
        now - 2 * H,
        {"id": ha, "name": "Home Assistant"},
        None,
    )
    assert {k: v for k, v in row["window"].items() if k != "events"} == {
        "id": window,
        "words": row["window"]["events"][0]["words"],
        "began": 3,
        "stopped": 2,
        "still": 1,
        "more_events": 0,
    }
    assert row["window"]["events"][0]["host"] == {"id": ha, "name": "Home Assistant"}
    assert "2026.12.0" in row["window"]["words"]


async def test_a_spike_is_told_by_its_numbers(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    await seed.insert(
        schema.spikes,
        stream_id=pg,
        start_ms=now - 3 * H,
        last_ms=now - 2 * H,
        end_ms=now - H,
        lines=5900,
        usual=1480,
        times_usual=4,
        top=[{"fingerprint": "f", "count": 9, "times_usual": 30, "example": "a line"}],
        created_ms=now - 3 * H,
    )
    (row,) = await rows(signed_in)
    assert (row["kind"], row["until_ms"], row["spike"]) == (
        "spike",
        now - H,
        {"lines": 5900, "usual": 1480, "times_usual": 4},
    )
    # A log's lines are not sent, even redacted.
    assert "a line" not in str(row)


async def test_what_is_set_aside_or_not_watched_is_left_out(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    off = await seed.source("off-1", enabled=False)
    for issue_id in (
        await seed.issue(host, pg, "INFO harmless", status="open", severity="ignore"),
        await seed.issue(host, pg, "ERROR pinned", **QUIET, pin="ignore"),
        await seed.issue(off, None, "ERROR not watched", **QUIET),
    ):
        await event(seed, issue_id, now - H, "created")
    await seed.insert(schema.outages, source_id=off, start_ms=now - H)
    assert await rows(signed_in) == []


async def test_pages_follow_one_another_with_nothing_repeated_or_lost(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("edge-1", created_ms=now - 9 * DAY)
    await seed.stream(host, "first", first_seen_ms=now - 9 * DAY)
    app = await seed.stream(host, "app", first_seen_ms=now - 9 * DAY)
    # A host's first read lists many services in one millisecond.
    burst = now - 2 * H
    for n in range(120):
        await seed.stream(host, f"job-{n:03}", first_seen_ms=burst)
    for n in range(30):
        issue_id = await seed.issue(host, app, f"ERROR {n}", **QUIET)
        await event(seed, issue_id, now - n * MIN - MIN, "created")
    await event(seed, issue_id, burst, "escalated")
    await seed.insert(schema.outages, source_id=host, start_ms=burst, end_ms=burst + MIN)

    expected = 30 + 120 + 1 + 2
    seen: list[tuple[str, int, Any, Any]] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 40}
        if cursor is not None:
            params["cursor"] = cursor
        body = await read(signed_in, **params)
        seen += [
            (
                row["kind"],
                row["at_ms"],
                (row["stream"] or {}).get("id"),
                (row["issue"] or {}).get("id"),
            )
            for row in body["events"]
        ]
        pages += 1
        cursor = body["next"]
        if cursor is None:
            break
        # Something new between two pages comes in at the top and disturbs neither.
        if pages == 2:
            fresh = await seed.issue(host, app, "ERROR fresh", **QUIET)
            await event(seed, fresh, now, "created")
    assert pages == 4
    assert len(seen) == expected
    assert len(set(seen)) == expected
    assert [at for _, at, _, _ in seen] == sorted((at for _, at, _, _ in seen), reverse=True)


async def test_one_host_one_service_or_one_kind(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    db = await seed.source("db-1")
    pg = await seed.stream(db, "postgres")
    backup = await seed.stream(db, "backup")
    web = await seed.source("web-1")
    app = await seed.stream(web, "app")
    for stream, at in ((pg, now - H), (backup, now - 2 * H), (app, now - 3 * H)):
        source = web if stream == app else db
        issue_id = await seed.issue(source, stream, f"ERROR {at}", **QUIET)
        await event(seed, issue_id, at, "created")
    await seed.insert(schema.outages, source_id=db, start_ms=now - 4 * H)

    assert told(await rows(signed_in, source_id=db)) == [
        ("issue_new", now - H),
        ("issue_new", now - 2 * H),
        ("host_unreachable", now - 4 * H),
    ]
    # A host out of reach is no change of one service.
    assert told(await rows(signed_in, stream_id=backup)) == [("issue_new", now - 2 * H)]
    assert told(await rows(signed_in, kind="changes")) == [("host_unreachable", now - 4 * H)]
    assert len(await rows(signed_in, kind="issues")) == 3
    assert await rows(signed_in, kind="alerts") == []
    # A host nothing has, as an old address may name, has nothing.
    assert await rows(signed_in, source_id=999) == []


async def test_nothing_from_before_what_the_hub_keeps(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    for days in (5, 89, 91):
        issue_id = await seed.issue(host, pg, f"ERROR {days}", **QUIET)
        await event(seed, issue_id, now - days * DAY, "created")
    kept = now - 90 * DAY

    body = await read(signed_in)
    assert (body["since_ms"], body["kept_since_ms"], body["now_ms"]) == (kept, kept, now)
    assert len(body["events"]) == 2
    # Earlier than kept is moved to what is kept; later is taken as asked.
    assert (await read(signed_in, since_ms=0))["since_ms"] == kept
    body = await read(signed_in, since_ms=now - 7 * DAY)
    assert (body["since_ms"], len(body["events"])) == (now - 7 * DAY, 1)


@pytest.mark.parametrize(
    ("params", "problem"),
    [
        ({"since_ms": "yesterday"}, "since_ms must be a time no later than now."),
        ({"cursor": "12"}, "cursor must be one the hub gave."),
        ({"cursor": "a.b"}, "cursor must be one the hub gave."),
        ({"source_id": "0"}, "source_id must be a host's id."),
        ({"stream_id": "x"}, "stream_id must be a service's id."),
        ({"kind": "everything"}, "kind must be issues, changes or alerts."),
        ({"limit": "101"}, "limit must be a whole number from 1 to 100."),
        ({"limit": "0"}, "limit must be a whole number from 1 to 100."),
    ],
)
async def test_a_wrong_value_is_refused_by_name(
    signed_in: AsyncClient, params: dict[str, str], problem: str
) -> None:
    r = await signed_in.get(EVENTS, params=params)
    assert (r.status_code, r.json()) == (422, {"detail": problem})


async def test_a_time_ahead_is_refused(signed_in: AsyncClient, seed: Seed) -> None:
    r = await signed_in.get(EVENTS, params={"since_ms": seed.now_ms + 1})
    assert r.status_code == 422


async def test_the_events_need_a_session(client: AsyncClient) -> None:
    assert (await client.get(EVENTS)).status_code == 401
