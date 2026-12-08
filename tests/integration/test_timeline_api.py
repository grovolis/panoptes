from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed


@pytest.fixture
def clock(clock: Clock) -> Clock:
    # Half past the hour, so that the current hour has begun.
    clock.advance(30 * MIN)
    return clock


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def timeline(client: AsyncClient) -> dict[str, Any]:
    r = await client.get("/api/timeline")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def alerted(seed: Seed, issue_id: int, at_ms: int) -> None:
    await seed.insert(
        schema.issue_events, issue_id=issue_id, at_ms=at_ms, type="alert_sent", detail={}
    )


async def test_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/timeline")).status_code == 401


async def test_the_24_hours_end_with_the_current_one(signed_in: AsyncClient, seed: Seed) -> None:
    body = await timeline(signed_in)
    now = seed.now_ms
    assert body["hours"] == 24
    assert body["first_hour_ms"] == now - now % H - 23 * H
    assert body["now_ms"] == now
    assert body["issues"] == []


async def test_what_needs_the_owner_is_still_going_or_was_alerted_is_drawn(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source(first_read_ms=now - DAY, first_look_ms=now - DAY)
    app = await seed.stream(host, "app")
    need = await seed.issue(host, app, "disk", status="untriaged")
    live = await seed.issue(host, app, "timeouts", status="open", severity="digest")
    told = await seed.issue(
        host,
        app,
        "certificate",
        status="resolved",
        severity="alert",
        first_seen_ms=now - 13 * H,
        episode_started_ms=now - 13 * H,
        last_seen_ms=now - 12 * H,
        resolved_ms=now - 12 * H,
    )
    await alerted(seed, told, now - 13 * H)
    # Stopped by itself an hour or more ago, and so for the digest.
    await seed.issue(host, app, "lag", status="open", severity="digest", last_seen_ms=now - 2 * H)
    # Set aside, though still going.
    await seed.issue(host, app, "chatter", status="open", severity="ignore")
    # Resolved without an alert.
    await seed.issue(
        host, app, "blip", status="resolved", last_seen_ms=now - 3 * H, resolved_ms=now - 2 * H
    )
    # Alerted before the 24 hours.
    old = await seed.issue(
        host,
        app,
        "old",
        status="resolved",
        severity="alert",
        first_seen_ms=now - 3 * DAY,
        episode_started_ms=now - 3 * DAY,
        last_seen_ms=now - 2 * DAY,
        resolved_ms=now - 2 * DAY,
    )
    await alerted(seed, old, now - 3 * DAY)

    body = await timeline(signed_in)

    drawn = {issue["id"]: issue for issue in body["issues"]}
    assert set(drawn) == {need, live, told}
    assert drawn[need]["bucket"] == "needs"
    assert drawn[live]["bucket"] == "live"
    assert drawn[told]["status"] == "resolved"
    assert drawn[told]["resolved_ms"] == now - 12 * H
    assert drawn[told]["alert_sent_ms"] == now - 13 * H
    assert drawn[need]["resolved_ms"] is None
    assert all(len(issue["last_day"]) == 24 for issue in body["issues"])


async def test_what_a_maintenance_window_explained_is_left_to_its_band(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    app = await seed.stream(host, "app")
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 5 * H,
        end_ms=now - 5 * H + 15 * MIN,
        limit_ms=now - 4 * H,
        settled_ms=now - 4 * H,
    )
    fallout = await seed.issue(
        host,
        app,
        "unavailable",
        status="resolved",
        severity="alert",
        first_seen_ms=now - 5 * H,
        episode_started_ms=now - 5 * H,
        last_seen_ms=now - 5 * H + 5 * MIN,
        resolved_ms=now - 4 * H,
        maintenance_id=window,
    )
    await alerted(seed, fallout, now - 5 * H)

    assert (await timeline(signed_in))["issues"] == []


async def test_an_observation_carries_the_hours_its_condition_held(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    db = await seed.stream(host, "db")
    began = now - now % H - 2 * H
    disk = await seed.observation(
        host,
        db,
        "disk",
        title="Disk nearly full",
        status="untriaged",
        first_seen_ms=began,
        episode_started_ms=began,
        last_seen_ms=now,
    )
    await seed.insert(schema.issue_events, issue_id=disk, at_ms=began, type="created", detail={})

    (issue,) = (await timeline(signed_in))["issues"]

    assert issue["kind"] == "observation"
    assert issue["present"][-3:] == [True, True, True]
    assert issue["present"][:-3] == [False] * 21


async def test_a_busy_hub_keeps_what_needs_the_owner_and_the_newest(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source(first_read_ms=now - DAY, first_look_ms=now - DAY)
    app = await seed.stream(host, "app")
    # The oldest needs the owner; then 200 still going, each newer than the last.
    need = await seed.issue(
        host, app, "disk", status="untriaged", first_seen_ms=now - 23 * H, episode_started_ms=now
    )
    going = [
        await seed.issue(
            host,
            app,
            f"timeouts {n}",
            status="open",
            severity="digest",
            first_seen_ms=now - 22 * H + n * MIN,
            episode_started_ms=now - 22 * H + n * MIN,
        )
        for n in range(200)
    ]

    body = await timeline(signed_in)

    drawn = [issue["id"] for issue in body["issues"]]
    assert len(drawn) == 200
    assert need in drawn
    # The oldest that is only going on is the one left out, and the rest keep their order.
    assert going[0] not in drawn
    assert drawn == sorted(drawn, key=lambda i: (i != need, i))
    assert body["left_out"] == 1


async def test_a_quiet_hub_leaves_nothing_out(signed_in: AsyncClient, seed: Seed) -> None:
    host = await seed.source()
    await seed.issue(host, None, "disk", status="untriaged")
    assert (await timeline(signed_in))["left_out"] == 0
