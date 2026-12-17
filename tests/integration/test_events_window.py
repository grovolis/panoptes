"""One window of everything that happened, by what overlaps it: what the timeline's lanes read."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

WINDOW = "/api/events/window"
QUIET = {"status": "open", "severity": "digest"}


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def read(client: AsyncClient, **params: Any) -> dict[str, Any]:
    r = await client.get(WINDOW, params=params)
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


async def hours(seed: Seed, issue_id: int, *hour_ms: int) -> None:
    for at in hour_ms:
        await seed.put(schema.issue_hours, issue_id=issue_id, hour_ms=at, count=3)


def on_the_hour(ms: int) -> int:
    return ms - ms % H


async def test_a_spell_is_in_the_window_it_overlaps(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    # Begun yesterday and still going: in today's window, though it began before it.
    disk = await seed.issue(
        host, pg, "disk usage at <n>%", status="new", first_seen_ms=now - 30 * H
    )
    await event(seed, disk, now - 30 * H, "created")
    await event(seed, disk, now - 2 * H, "escalated")
    # Ended two days ago: in no window of the last day.
    old = await seed.issue(
        host,
        pg,
        "old trouble",
        status="resolved",
        resolved_ms=now - 47 * H,
        last_seen_ms=now - 2 * DAY,
    )
    await event(seed, old, now - 3 * DAY, "created")
    await event(seed, old, now - 47 * H, "resolved")

    body = await read(signed_in)
    assert (body["from_ms"], body["to_ms"], body["cut"]) == (now - DAY, now, False)
    (row,) = body["events"]
    assert (row["kind"], row["at_ms"], row["until_ms"]) == ("issue_new", now - 30 * H, None)
    assert row["issue"]["bucket"] == "needs"
    # Its latest spell ends at its last line, to the minute.
    assert row["spell"] == {
        "end_ms": now - 5 * MIN,
        "exact": True,
        "latest": True,
        "worse_ms": [now - 2 * H],
    }
    # The feed still lists only what began in its range.
    feed = (await signed_in.get("/api/events", params={"since_ms": now - DAY})).json()
    assert [e["kind"] for e in feed["events"]] == ["issue_worse"]
    assert feed["events"][0]["spell"] is None


async def test_an_earlier_spell_ends_at_its_last_hour(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    replica = await seed.stream(host, "replica")
    lag = await seed.issue(
        host,
        replica,
        "replication lag <n> s",
        status="resolved",
        resolved_ms=now - H,
        last_seen_ms=now - 2 * H,
    )
    first = now - 20 * H
    await event(seed, lag, first, "created")
    # Its lines ended in the hour after it began; the hub resolved it later.
    await hours(seed, lag, on_the_hour(first), on_the_hour(first) + H)
    await event(seed, lag, now - 8 * H, "resolved")
    await event(seed, lag, now - 3 * H, "returned")
    await hours(seed, lag, on_the_hour(now - 3 * H))
    await event(seed, lag, now - H, "resolved")
    # A spell whose lines ended before the window is not drawn in it, though resolved inside.
    gone = await seed.issue(
        host,
        replica,
        "checkpoint slow",
        status="resolved",
        resolved_ms=now - 10 * H,
        last_seen_ms=now - 26 * H,
    )
    await event(seed, gone, now - 27 * H, "created")
    await hours(seed, gone, on_the_hour(now - 27 * H))
    await event(seed, gone, now - 10 * H, "resolved")

    back, began = await rows(signed_in)
    assert (began["kind"], began["until_ms"]) == ("issue_new", now - 8 * H)
    assert began["spell"] == {
        "end_ms": on_the_hour(first) + 2 * H,
        "exact": False,
        "latest": False,
        "worse_ms": [],
    }
    assert (back["kind"], back["until_ms"]) == ("issue_returned", now - H)
    assert back["spell"] == {
        "end_ms": now - 2 * H,
        "exact": True,
        "latest": True,
        "worse_ms": [],
    }


async def test_a_silence_ends_at_its_last_sighting(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    wal = await seed.stream(host, "wal-archiver")
    cron = await seed.stream(host, "cron")
    still = await seed.observation(host, wal, "silent", status="open")
    await event(seed, still, now - 3 * DAY, "created")
    await seed.spell(still, now - 3 * DAY, now - 10 * MIN, open=True)
    over = await seed.observation(host, cron, "silent", status="resolved", resolved_ms=now - 2 * H)
    await event(seed, over, now - 9 * H, "created")
    await seed.spell(over, now - 9 * H, now - 4 * H)
    await event(seed, over, now - 2 * H, "resolved")

    ended, going = await rows(signed_in)
    assert (going["kind"], going["at_ms"], going["spell"]["end_ms"]) == (
        "service_silent",
        now - 3 * DAY,
        None,
    )
    assert (ended["kind"], ended["spell"]["end_ms"], ended["spell"]["exact"]) == (
        "service_silent",
        now - 4 * H,
        True,
    )


async def test_what_lasted_is_read_by_overlap(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    host = await seed.source("build-1")
    runner = await seed.stream(host, "runner-2")
    # Out of reach since before the window, back inside it; one still going; one long over.
    await seed.insert(schema.outages, source_id=host, start_ms=now - 26 * H, end_ms=now - 20 * H)
    await seed.insert(schema.outages, source_id=host, start_ms=now - 30 * MIN)
    await seed.insert(schema.outages, source_id=host, start_ms=now - 50 * H, end_ms=now - 49 * H)
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 25 * H,
        end_ms=now - 23 * H,
        limit_ms=now - 23 * H,
        settled_ms=now - 23 * H,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=host,
        stream_id=runner,
        kind="container_recreated",
        at_ms=now - 25 * H,
        detected_ms=now - 25 * H,
        detail={},
    )
    explained = await seed.issue(host, runner, "runner restarting", maintenance_id=window)
    await event(seed, explained, now - 25 * H, "created")
    await seed.insert(
        schema.spikes,
        stream_id=runner,
        start_ms=now - 25 * H,
        last_ms=now - 24 * H,
        end_ms=now - 22 * H,
        lines=900,
        usual=100,
        times_usual=9,
        top=[],
        created_ms=now - 25 * H,
    )

    found = await rows(signed_in)
    assert told(found) == [
        ("host_unreachable", now - 30 * MIN),
        ("maintenance", now - 25 * H),
        ("spike", now - 25 * H),
        ("host_unreachable", now - 26 * H),
    ]
    going, maintenance, spike, back = found
    assert (going["until_ms"], back["until_ms"]) == (None, now - 20 * H)
    assert (maintenance["until_ms"], spike["until_ms"]) == (now - 23 * H, now - 22 * H)
    # The feed's day tells only the two ends inside it.
    feed = (await signed_in.get("/api/events", params={"since_ms": now - DAY})).json()
    assert [e["kind"] for e in feed["events"]] == ["host_unreachable", "host_back"]


async def test_what_happened_once_is_read_inside_the_window(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("web-1")
    await seed.stream(host, "caddy", first_seen_ms=now - 9 * DAY)
    await seed.stream(host, "mailer", first_seen_ms=now - 8 * H)
    await seed.stream(host, "older", first_seen_ms=now - 2 * DAY)
    pg = await seed.stream(host, "postgres")
    disk = await seed.issue(host, pg, "disk usage", status="new")
    await event(seed, disk, now - 3 * H, "created")
    alert = await seed.notification("alert", now - H)
    await seed.put(schema.notification_issues, notification_id=alert, issue_id=disk, role="sent")
    # The hours of a resolve, a return and a host coming back are the spells', not rows.
    assert told(await rows(signed_in)) == [
        ("alert_sent", now - H),
        ("issue_new", now - 3 * H),
        ("service_new", now - 8 * H),
    ]


async def test_hosts_quiet_or_not_and_the_filters(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    files = await seed.source("files-1", network="Warehouse")
    db = await seed.source("db-1", network="Office")
    await seed.source("old", enabled=False)
    pg = await seed.stream(db, "postgres")
    backup = await seed.stream(db, "backup")
    for stream, title in ((pg, "disk usage"), (backup, "backup slow")):
        issue_id = await seed.issue(db, stream, title, **QUIET)
        await event(seed, issue_id, now - 2 * H, "created")
    await seed.insert(schema.outages, source_id=files, start_ms=now - 3 * H, end_ms=now - 2 * H)

    body = await read(signed_in)
    # Every host still watched, quiet ones too, for its lane; the page groups them by network.
    assert body["hosts"] == [
        {"id": db, "name": "db-1", "network": "Office"},
        {"id": files, "name": "files-1", "network": "Warehouse"},
    ]
    assert len(body["events"]) == 3
    one = await read(signed_in, source_id=files)
    assert (one["hosts"], told(one["events"])) == (
        [{"id": files, "name": "files-1", "network": "Warehouse"}],
        [("host_unreachable", now - 3 * H)],
    )
    assert [e["stream"]["id"] for e in await rows(signed_in, stream_id=backup)] == [backup]
    assert told(await rows(signed_in, kind="changes")) == [("host_unreachable", now - 3 * H)]
    assert len(await rows(signed_in, kind="issues")) == 2


async def test_too_much_keeps_what_needs_you(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    from panoptes.store import events

    monkeypatch.setattr(events, "MAX_MARKS", 3)
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    needs = await seed.issue(host, pg, "disk nearly full", status="new")
    await event(seed, needs, now - 20 * H, "created")
    for n in range(4):
        issue_id = await seed.issue(host, pg, f"warning {n}", **QUIET)
        await event(seed, issue_id, now - (n + 1) * H, "created")

    body = await read(signed_in)
    assert body["cut"] is True
    # What needs you is kept, however old; the rest newest first.
    assert told(body["events"]) == [
        ("issue_new", now - H),
        ("issue_new", now - 2 * H),
        ("issue_new", now - 20 * H),
    ]


async def test_the_window_is_bounded(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    kept = now - 90 * DAY
    body = await read(signed_in, to_ms=now - 2 * DAY)
    assert (body["from_ms"], body["to_ms"], body["kept_since_ms"]) == (
        now - 3 * DAY,
        now - 2 * DAY,
        kept,
    )
    body = await read(signed_in, from_ms=now - 7 * DAY)
    assert body["from_ms"] == now - 7 * DAY
    # Before what the hub keeps is moved to it.
    body = await read(signed_in, from_ms=kept - DAY, to_ms=kept + DAY)
    assert (body["from_ms"], body["events"]) == (kept, [])


@pytest.mark.parametrize(
    ("params", "problem"),
    [
        ({"to_ms": "now"}, "to_ms must be a time no later than now."),
        ({"from_ms": "x"}, "from_ms must be before to_ms and at most 7 days before it."),
        ({"source_id": "0"}, "source_id must be a host's id."),
        ({"stream_id": "x"}, "stream_id must be a service's id."),
        ({"kind": "everything"}, "kind must be issues, changes or alerts."),
    ],
)
async def test_a_wrong_value_is_refused_by_name(
    signed_in: AsyncClient, params: dict[str, str], problem: str
) -> None:
    r = await signed_in.get(WINDOW, params=params)
    assert (r.status_code, r.json()) == (422, {"detail": problem})


async def test_a_window_out_of_shape_is_refused(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    problem = {"detail": "from_ms must be before to_ms and at most 7 days before it."}
    for params in (
        {"to_ms": now + 1},
        {"from_ms": now, "to_ms": now},
        {"from_ms": now - 8 * DAY},
    ):
        r = await signed_in.get(WINDOW, params=params)
        assert r.status_code == 422
        if "from_ms" in params:
            assert r.json() == problem


async def test_the_window_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get(WINDOW)).status_code == 401
