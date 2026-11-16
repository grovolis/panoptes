from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

OUT_OF_RANGE = "day_start_ms must be within the last 48 hours."


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def get(client: AsyncClient, **query: str | int) -> dict[str, Any]:
    r = await client.get("/api/dashboard", params=query)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_dashboard_body_has_every_part(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR one")
    await seed.run(seed.now_ms - 2 * MIN, events_read=7)
    body = await get(signed_in)
    assert set(body) == {
        "verdict",
        "needs",
        "needs_more",
        "kpis",
        "pipeline",
        "sources",
        "activity",
        "interval_seconds",
        "model",
    }
    assert body["model"]["state"] == "off" and body["model"]["reason"] == "no_provider"
    assert body["interval_seconds"] == 300
    assert body["verdict"] | {"last_run_ms": 0, "next_run_ms": 0} == {
        "state": "attention",
        "needs": 1,
        "streams": 1,
        "sources": 1,
        "last_run_ms": 0,
        "next_run_ms": 0,
        "learning": [],
    }
    assert body["needs"] == [
        {
            "reason": "new",
            "title": "ERROR one",
            "issue_id": issue,
            "source": {"id": source, "name": "nas"},
            "stream": {"id": stream, "name": "app"},
            "since_ms": seed.now_ms - 5 * MIN - H,
            "count": 1,
            "level": 40,
            "error": None,
            "muted": False,
            "alert_sent_ms": None,
        }
    ]
    assert body["pipeline"]["events_read"] == 7 and body["pipeline"]["runs"] == 1
    [src] = body["sources"]
    assert set(src) == {
        "id",
        "name",
        "kind",
        "enabled",
        "state",
        "error",
        "events_per_hour",
        "last_read_ms",
        "open_issues",
        "learning_until_ms",
        "streams",
    }
    assert set(src["streams"][0]) == {
        "id",
        "name",
        "key",
        "state",
        "events_per_hour",
        "last_event_ms",
        "open_issues",
        "no_logs",
        "error",
    }
    assert set(body["kpis"]) == {
        "streams_watched",
        "streams_total",
        "open_issues",
        "events_today",
        "patterns_today",
    }


async def test_day_start_defaults_to_a_day_ago(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.source()
    await seed.run(seed.now_ms - DAY - MIN, events_read=100)
    await seed.run(seed.now_ms - DAY + MIN, events_read=1)
    assert (await get(signed_in))["pipeline"]["events_read"] == 1
    body = await get(signed_in, day_start_ms=seed.now_ms - 2 * DAY)
    assert body["pipeline"]["events_read"] == 101


@pytest.mark.parametrize(
    "value",
    ["x", "1.5", "", str(-1), "99999999999999999999999", "now"],
)
async def test_day_start_that_is_not_a_time_is_422(signed_in: AsyncClient, value: str) -> None:
    r = await signed_in.get("/api/dashboard", params={"day_start_ms": value})
    assert r.status_code == 422
    assert r.json() == {"detail": OUT_OF_RANGE}


async def test_day_start_out_of_range_is_422(signed_in: AsyncClient, clock: Clock) -> None:
    for value in (clock.now_ms - 2 * DAY - 1, clock.now_ms + 1):
        r = await signed_in.get("/api/dashboard", params={"day_start_ms": value})
        assert r.status_code == 422
        assert r.json() == {"detail": OUT_OF_RANGE}
    for value in (clock.now_ms - 2 * DAY, clock.now_ms):
        r = await signed_in.get("/api/dashboard", params={"day_start_ms": value})
        assert r.status_code == 200


async def test_activity_is_text_not_markup(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "<b>x</b>")
    await seed.insert(
        schema.stream_changes,
        stream_id=stream,
        at_ms=seed.now_ms - MIN,
        kind="image_changed",
        detail={},
    )
    issue = await seed.issue(source, stream, "<script>alert(1)</script>")
    await seed.insert(
        schema.issue_events, issue_id=issue, at_ms=seed.now_ms - 2 * MIN, type="created", detail={}
    )
    r = await signed_in.get("/api/dashboard")
    activity = r.json()["activity"]
    assert [a["text"] for a in activity[:2]] == [
        "<b>x</b> image changed",
        '<b>x</b>: "<script>alert(1)</script>" appeared',
    ]
    assert r.headers["content-type"] == "application/json"


async def test_the_interval_is_the_one_the_schedule_runs(
    signed_in: AsyncClient, app: FastAPI, seed: Seed
) -> None:
    await seed.source()
    started = seed.now_ms - MIN
    await seed.run(started)
    # The schedule reads its interval when the hub starts; a changed setting waits for a restart.
    app.state.interval_seconds = 600
    body = await get(signed_in)
    assert body["interval_seconds"] == 600
    assert body["verdict"]["next_run_ms"] == started + 600_000


async def test_needs_and_activity_say_when_an_alert_was_sent(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR one")
    sent_ms = seed.now_ms - 3 * MIN
    note = await seed.insert(
        schema.notifications,
        kind="alert",
        created_ms=sent_ms - MIN,
        title="One problem",
        message={},
        source_id=source,
        stream_id=stream,
    )
    await seed.insert(
        schema.deliveries, notification_id=note, status="sent", attempts=1, sent_ms=sent_ms
    )
    await seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=sent_ms,
        type="alert_sent",
        detail={"notification_id": note},
    )
    body = await get(signed_in)
    assert [n["alert_sent_ms"] for n in body["needs"]] == [sent_ms]
    assert body["activity"][0] == {
        "at_ms": sent_ms,
        "kind": "alert",
        "text": "Alert sent: app",
        "issue_id": None,
        "digest_id": None,
    }
