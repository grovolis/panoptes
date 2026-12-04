"""Handled today: the alerts of the timeline's 24 hours with the issues each concerned and whether
those have resolved since, and the windows of maintenance of those hours."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import MIN, H, Seed


@pytest.fixture
def clock(clock: Clock) -> Clock:
    # Half past the hour, so that the current hour has time on either side.
    clock.advance(30 * MIN)
    return clock


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def handled(client: AsyncClient) -> dict[str, Any]:
    r = await client.get("/api/handled")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def alert(
    seed: Seed, at_ms: int, issues: dict[int, str], *, sent_ms: int | None = None
) -> int:
    notification = await seed.notification("alert", at_ms)
    for issue_id, role in issues.items():
        await seed.put(
            schema.notification_issues,
            notification_id=notification,
            issue_id=issue_id,
            role=role,
        )
    if sent_ms is not None:
        await seed.delivery(notification, "sent", sent_ms=sent_ms)
    await seed.delivery(notification, "failed")
    return notification


async def test_the_days_alerts_name_their_issues_and_whether_they_resolved(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    first_hour = now - now % H - 23 * H
    alpha = await seed.source("alpha")
    app = await seed.stream(alpha, "app")
    cert = await seed.issue(
        alpha,
        app,
        "certificate expires in <n> days",
        topic="Certificate expires soon",
        status="resolved",
        resolved_ms=now - 3 * H,
    )
    disk = await seed.observation(alpha, None, "disk", title="Disk nearly full", status="open")
    covered = await seed.issue(alpha, app, "cache is cold", status="open")
    old = await seed.issue(alpha, app, "an old one", status="resolved", resolved_ms=now - 30 * H)
    early = await alert(seed, now - 5 * H, {cert: "sent"}, sent_ms=now - 5 * H + MIN)
    late = await alert(seed, now - 10 * MIN, {disk: "sent", covered: "cool_down"})
    await alert(seed, first_hour - MIN, {old: "sent"}, sent_ms=first_hour)
    await seed.notification("notice", now - H)

    body = await handled(signed_in)

    assert (body["first_hour_ms"], body["hours"]) == (first_hour, 24)
    place = {"source": {"id": alpha, "name": "alpha"}, "stream": {"id": app, "name": "app"}}
    assert body["alerts"] == [
        {
            "id": late,
            "at_ms": now - 10 * MIN,
            "sent_ms": None,
            "issues": [
                {
                    "id": disk,
                    "title": "Disk nearly full",
                    "topic": None,
                    "kind": "observation",
                    "status": "open",
                    "resolved_ms": None,
                    "role": "sent",
                    "source": place["source"],
                    "stream": None,
                },
                {
                    "id": covered,
                    "title": "cache is cold",
                    "topic": None,
                    "kind": "log",
                    "status": "open",
                    "resolved_ms": None,
                    "role": "cool_down",
                    **place,
                },
            ],
        },
        {
            "id": early,
            "at_ms": now - 5 * H,
            "sent_ms": now - 5 * H + MIN,
            "issues": [
                {
                    "id": cert,
                    "title": "certificate expires in <n> days",
                    "topic": "Certificate expires soon",
                    "kind": "log",
                    "status": "resolved",
                    "resolved_ms": now - 3 * H,
                    "role": "sent",
                    **place,
                }
            ],
        },
    ]


async def test_the_days_windows_of_maintenance_are_listed_with_their_counts(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    first_hour = now - now % H - 23 * H
    alpha = await seed.source("alpha")
    app = await seed.stream(alpha, "app")
    today = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 4 * H,
        end_ms=now - 4 * H + 14 * MIN,
        limit_ms=now - 3 * H,
        settled_ms=now - 3 * H,
    )
    yesterday = await seed.insert(
        schema.maintenance_windows,
        start_ms=first_hour - 2 * H,
        end_ms=first_hour - H,
        limit_ms=first_hour,
        settled_ms=first_hour,
    )
    for window_id in (today, yesterday):
        await seed.insert(
            schema.maintenance_events,
            window_id=window_id,
            source_id=alpha,
            stream_id=app,
            kind="container_recreated",
            at_ms=now - 4 * H + MIN,
            detected_ms=now - 4 * H + MIN,
            detail={"name": "app"},
        )
        for n in range(3):
            await seed.issue(
                alpha,
                app,
                f"lost its connection {window_id} {n}",
                status="resolved" if n else "open",
                resolved_ms=now - 3 * H if n else None,
                maintenance_id=window_id,
            )

    body = await handled(signed_in)

    assert body["alerts"] == []
    [window] = body["windows"]
    assert (window["id"], window["began"], window["stopped"], window["still"]) == (today, 3, 2, 1)
    assert window["words"] == "app recreated on alpha"
    assert window["start_ms"] == now - 4 * H


async def test_nothing_handled_is_an_empty_day(signed_in: AsyncClient) -> None:
    body = await handled(signed_in)
    assert (body["alerts"], body["windows"]) == ([], [])
