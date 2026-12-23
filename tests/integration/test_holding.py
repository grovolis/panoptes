"""Whether an issue the owner resolved has stayed away, and what the answer rests on."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from seed import DAY, MIN, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def resolved(client: AsyncClient, issue: int) -> None:
    r = await client.post(f"/api/issues/{issue}/resolve", headers=await csrf_headers(client))
    assert r.status_code == 200, r.text


async def hold(client: AsyncClient, issue: int) -> Any:
    r = await client.get(f"/api/issues/{issue}")
    assert r.status_code == 200, r.text
    return r.json()["hold"]


async def told(client: AsyncClient, issue: int) -> tuple[str, str]:
    found = await hold(client, issue)
    return found["state"], found["on"]


async def test_only_an_issue_the_owner_resolved_is_judged(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    still = await seed.issue(source, stream, "ERROR open")
    alone = await seed.issue(
        source, stream, "ERROR alone", status="resolved", resolved_ms=seed.now_ms
    )
    assert await hold(signed_in, still) is None
    assert await hold(signed_in, alone) is None


async def test_a_log_issue_holds_once_its_service_has_logged_since(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source(last_ok_ms=seed.now_ms + 5 * MIN)
    stream = await seed.stream(source, "app", last_listed_ms=seed.now_ms + 5 * MIN)
    issue = await seed.issue(source, stream, "ERROR x")
    await resolved(signed_in, issue)
    # Read since, but silent: that says nothing.
    assert await hold(signed_in, issue) == {
        "state": "waiting",
        "on": "silent",
        "since_ms": seed.now_ms,
        "read_ms": seed.now_ms + 5 * MIN,
        "routine": None,
        "runs": 0,
    }
    await seed.update(schema.streams, stream, last_event_ms=seed.now_ms + MIN)
    assert await told(signed_in, issue) == ("holding", "logged")


@pytest.mark.parametrize(
    ("source", "stream", "on"),
    [
        ({"enabled": False}, {}, "off"),
        ({"unreachable_since_ms": 1}, {}, "host"),
        ({}, {"gone": True}, "gone"),
        ({}, {"ignored": True}, "skipped"),
        ({}, {"logs_available": False}, "skipped"),
        ({}, {"last_error": "No answer."}, "service"),
        # Being out of reach is why the rest is not known.
        ({"unreachable_since_ms": 1}, {"last_error": "No answer."}, "host"),
    ],
)
async def test_what_is_not_read_cannot_be_told_whatever_was_logged(
    signed_in: AsyncClient, seed: Seed, source: dict[str, Any], stream: dict[str, Any], on: str
) -> None:
    host = await seed.source(**source)
    app = await seed.stream(host, "app", last_event_ms=seed.now_ms + MIN, **stream)
    issue = await seed.issue(host, app, "ERROR x")
    await resolved(signed_in, issue)
    assert await told(signed_in, issue) == ("unknown", on)


async def test_a_pattern_a_rule_ignores_cannot_be_told(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app", last_event_ms=seed.now_ms + MIN)
    issue = await seed.issue(source, app, "ERROR x")
    await resolved(signed_in, issue)
    await seed.insert(
        schema.ignore_rules, kind="fingerprint", stream_id=app, value="log:ERROR x", created_ms=1
    )
    assert await told(signed_in, issue) == ("unknown", "ignored")


async def test_a_health_check_holds_once_it_was_read_since(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app", logs_available=False)
    unhealthy = await seed.observation(source, app, "unhealthy")
    slow = await seed.observation(source, None, "slow")
    away = await seed.observation(source, None, "unreachable")
    for issue in (unhealthy, slow, away):
        await resolved(signed_in, issue)
    assert await told(signed_in, unhealthy) == ("waiting", "not_checked")
    assert await told(signed_in, away) == ("waiting", "not_checked")
    later = seed.now_ms + MIN
    await seed.update(schema.sources, source, last_ok_ms=later)
    await seed.update(schema.streams, app, last_listed_ms=later)
    assert await told(signed_in, unhealthy) == ("holding", "checked")
    assert await told(signed_in, away) == ("holding", "checked")
    # The host answers, and its own checks do not.
    assert await told(signed_in, slow) == ("unknown", "checks")
    await seed.update(schema.sources, source, last_checked_ms=later)
    assert await told(signed_in, slow) == ("holding", "checked")


async def test_a_job_holds_once_it_has_run_since(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    # A line after the resolve is not a run.
    app = await seed.stream(source, "backup", last_event_ms=seed.now_ms + MIN)
    issue = await seed.issue(source, app, "ERROR x")
    routine = await seed.insert(
        schema.routines,
        source_id=source,
        stream_id=app,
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
        created_ms=1,
    )
    overran = await seed.observation(source, app, f"routine_overran:{routine}")
    await resolved(signed_in, issue)
    await resolved(signed_in, overran)

    async def ran(day: int, state: str, start_ms: int | None) -> None:
        await seed.put(
            schema.routine_runs,
            routine_id=routine,
            slot_ms=seed.now_ms + day * DAY,
            start_ms=start_ms,
            state=state,
        )

    await ran(-1, "ok", seed.now_ms - DAY)
    await ran(1, "missed", None)
    await ran(2, "running", seed.now_ms + 2 * DAY)
    assert await told(signed_in, issue) == ("waiting", "not_run")
    await ran(3, "ok", seed.now_ms + 3 * DAY)
    await ran(4, "late", seed.now_ms + 4 * DAY)
    for one in (issue, overran):
        found = await hold(signed_in, one)
        assert (found["state"], found["on"]) == ("holding", "ran")
        assert (found["routine"], found["runs"]) == ("Backup", 2)
