import asyncio
import time
from functools import partial
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.api import app as app_module
from panoptes.db import schema
from panoptes.pipeline.scheduler import Scheduler
from panoptes.store.notify import set_notification_settings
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
    await seed.run(seed.now_ms - 2 * MIN, events_read=7, ignored_events=3, known_events=2)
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
        "can_wait",
        "can_wait_more",
        "next_digest_ms",
        "heartbeat",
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
        "things": 1,
    }
    assert body["needs"] == [
        {
            "reason": "untriaged",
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
            "summary": None,
            "fold": None,
            "folded": 1,
            "topic": None,
        }
    ]
    assert (body["can_wait"], body["can_wait_more"]) == ([], 0)
    assert body["pipeline"]["events_read"] == 7 and body["pipeline"]["runs"] == 1
    assert (body["pipeline"]["ignored_events"], body["pipeline"]["known_events"]) == (3, 2)
    [src] = body["sources"]
    assert set(src) == {
        "id",
        "name",
        "network",
        "kind",
        "enabled",
        "state",
        "error",
        "events_per_hour",
        "last_read_ms",
        "open_issues",
        "learning_until_ms",
        "created_ms",
        "versions",
        "streams",
    }
    assert set(src["streams"][0]) == {
        "id",
        "name",
        "key",
        "state",
        "gone",
        "events_per_hour",
        "last_event_ms",
        "open_issues",
        "no_logs",
        "error",
        "pin",
        "pin_origin",
        "image",
        "version",
        "first_seen_ms",
        "last_listed_ms",
    }
    assert set(body["kpis"]) == {
        "streams_watched",
        "streams_total",
        "open_issues",
        "events_today",
        "patterns_today",
    }


async def test_a_stream_carries_its_pin_and_where_it_came_from(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    await seed.stream(source, "a-owned", pin="alert")
    await seed.stream(source, "b-suggested", pin="digest", pin_origin="suggestion")
    await seed.stream(source, "c-plain")
    [src] = (await get(signed_in))["sources"]
    assert [(s["name"], s["pin"], s["pin_origin"]) for s in src["streams"]] == [
        ("a-owned", "alert", "owner"),
        ("b-suggested", "digest", "suggestion"),
        ("c-plain", None, None),
    ]


async def test_a_stream_says_what_it_runs_and_when_it_was_first_and_last_listed(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    docker = await seed.source(facts={"docker": "27.3", "kernel": "6.12.8", "boot": "b-1"})
    await seed.stream(
        docker,
        "app",
        image="example/app:4.1",
        first_seen_ms=now - 3 * DAY,
        last_listed_ms=now - 2 * H,
    )
    home = await seed.source(
        "Home Assistant", kind="home_assistant", created_ms=now - 20 * DAY, facts={"boot": "b-2"}
    )
    await seed.stream(
        home,
        "core",
        key="ha:core",
        container_id="core",
        image="Home Assistant Core",
        image_id="2026.12.0",
        log_driver="journal",
    )
    sources = {s["name"]: s for s in (await get(signed_in))["sources"]}
    # Only the versions: the boot is no version of anything.
    assert sources["nas"]["versions"] == {"docker": "27.3", "kernel": "6.12.8"}
    assert sources["nas"]["created_ms"] == now - 10 * DAY
    assert sources["Home Assistant"]["versions"] == {}
    assert sources["Home Assistant"]["created_ms"] == now - 20 * DAY
    [app] = sources["nas"]["streams"]
    assert (app["image"], app["version"]) == ("example/app:4.1", None)
    assert (app["first_seen_ms"], app["last_listed_ms"]) == (now - 3 * DAY, now - 2 * H)
    # A container's image id is a digest, which says nothing; Home Assistant's is its version.
    [core] = sources["Home Assistant"]["streams"]
    assert (core["image"], core["version"]) == ("Home Assistant Core", "2026.12.0")


async def test_a_stream_says_whether_its_container_is_gone_whatever_else_is_true_of_it(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    source = await seed.source()
    await seed.stream(source, "app")
    await seed.stream(source, "job", gone=True, last_listed_ms=now - 2 * DAY)
    await seed.stream(source, "muted-job", gone=True, ignored=True, last_listed_ms=now - DAY)
    await seed.stream(source, "mute-job", gone=True, logs_available=False, log_driver="none")
    body = await get(signed_in)
    [src] = body["sources"]
    found = {s["name"]: (s["gone"], s["state"], s["last_listed_ms"]) for s in src["streams"]}
    assert found["app"] == (False, "reading", now - MIN)
    assert found["job"] == (True, "gone", now - 2 * DAY)
    # What the owner chose, or why there are no logs, is still said of one that is gone.
    assert found["muted-job"] == (True, "ignored", now - DAY)
    assert found["mute-job"][:2] == (True, "no_logs")
    # The services counted are those that are there.
    assert body["verdict"]["streams"] == 1
    assert (body["kpis"]["streams_watched"], body["kpis"]["streams_total"]) == (1, 1)


async def test_a_host_never_read_has_no_versions(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.source(facts=None)
    [src] = (await get(signed_in))["sources"]
    assert src["versions"] == {}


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


async def test_an_assistant_s_note_and_acknowledgement_are_not_the_hub_s_activity(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR a")
    for at_ms, kind in ((seed.now_ms - 2 * MIN, "noted"), (seed.now_ms - MIN, "acknowledged")):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=at_ms,
            type=kind,
            detail={"by": "assistant", "grant": 1, "name": "Laptop agent"},
        )
    activity = (await signed_in.get("/api/dashboard")).json()["activity"]
    # They belong to the issue's history, where they say whose they are, not to what the hub did.
    assert not [a for a in activity if '"ERROR a"' in a["text"]]


class Stand:
    """What the dashboard reads the schedule's interval and next pass from; this one has not
    begun to sleep."""

    interval_seconds = 600
    next_pass_ms: int | None = None


async def test_the_next_pass_is_the_schedule_s_own_while_it_runs(
    signed_in: AsyncClient, app: FastAPI, seed: Seed
) -> None:
    await seed.source()
    # A pass asked for a minute ago, after which the schedule kept its time.
    await seed.run(seed.now_ms - MIN)
    sleeping = Stand()
    sleeping.next_pass_ms = seed.now_ms + 4 * MIN
    app.state.scheduler = sleeping
    assert (await get(signed_in))["verdict"]["next_run_ms"] == seed.now_ms + 4 * MIN
    assert (await signed_in.get("/api/attention")).json()["next_run_ms"] == seed.now_ms + 4 * MIN


async def test_the_interval_is_the_one_the_schedule_runs(
    signed_in: AsyncClient, app: FastAPI, seed: Seed
) -> None:
    await seed.source()
    started = seed.now_ms - MIN
    await seed.run(started)
    app.state.scheduler = Stand()
    body = await get(signed_in)
    assert body["interval_seconds"] == 600
    assert body["verdict"]["next_run_ms"] == started + 600_000


async def test_the_dashboard_follows_a_changed_interval_when_the_schedule_next_reads_it(
    signed_in: AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates: list[asyncio.Event] = []

    async def sleep(seconds: float) -> None:
        gate = asyncio.Event()
        gates.append(gate)
        await gate.wait()

    monkeypatch.setattr(app_module, "Scheduler", partial(Scheduler, sleep=sleep))
    async with app.router.lifespan_context(app):
        assert (await get(signed_in))["interval_seconds"] == 300
        r = await signed_in.patch(
            "/api/settings/pipeline",
            json={"interval_seconds": 900},
            headers=await csrf_headers(signed_in),
        )
        assert r.status_code == 200
        # The sleep that is going on is not cut short.
        assert (await get(signed_in))["interval_seconds"] == 300
        deadline = time.monotonic() + 5
        while not gates:
            assert time.monotonic() < deadline, "the schedule never slept"
            await asyncio.sleep(0.01)
        gates[0].set()
        while (await get(signed_in))["interval_seconds"] != 900:
            assert time.monotonic() < deadline, "the dashboard never followed the change"
            await asyncio.sleep(0.01)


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


async def test_what_can_wait_and_when_the_digest_comes(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    waits = await seed.issue(
        source,
        stream,
        "WARNING <b>waits</b>",
        status="open",
        severity="digest",
        verdict={"by": "model", "summary": "<i>Not urgent</i>"},
    )
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_time": "09:30", "digest_timezone": "UTC"})
    body = await get(signed_in)
    # The test's clock is at 08:00 UTC.
    assert body["next_digest_ms"] == seed.now_ms + 90 * MIN
    assert body["can_wait_more"] == 0
    [row] = body["can_wait"]
    assert (row["reason"], row["issue_id"]) == ("digest", waits)
    assert (row["fold"], row["folded"]) == (None, 1)
    # Text from the logs and the model is returned as it is, for the page to show as text.
    assert (row["title"], row["summary"]) == ("WARNING <b>waits</b>", "<i>Not urgent</i>")
