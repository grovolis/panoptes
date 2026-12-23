"""A pass asked for from an issue's page, and what the page is told it found of that issue."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from panoptes.pipeline.scheduler import Admission
from seed import MIN, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


class Desk:
    """A scheduler that answers as it is told to."""

    interval_seconds = 300
    next_pass_ms: int | None = None

    def __init__(self, admission: Admission) -> None:
        self.admission = admission
        self.asked = 0

    async def request(self) -> Admission:
        self.asked += 1
        return self.admission


async def ask(client: AsyncClient) -> Any:
    return await client.post("/api/passes", headers=await csrf_headers(client))


async def found(client: AsyncClient, issue: int, since_ms: int) -> dict[str, Any]:
    r = await client.get(f"/api/issues/{issue}/check", params={"since_ms": since_ms})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_a_pass_is_asked_for_and_says_when(signed_in: AsyncClient, app: FastAPI) -> None:
    desk = Desk(Admission("admitted", 1234))
    app.state.scheduler = desk
    r = await ask(signed_in)
    assert (r.status_code, r.json()) == (202, {"at_ms": 1234})
    assert desk.asked == 1


@pytest.mark.parametrize(
    ("outcome", "words"),
    [
        ("running", "already"),
        ("recent", "less than a minute ago"),
        ("hourly", "Ten checks"),
        ("stopped", "not reading your hosts"),
    ],
)
async def test_a_pass_refused_says_why(
    signed_in: AsyncClient, app: FastAPI, outcome: Any, words: str
) -> None:
    app.state.scheduler = Desk(Admission(outcome, 1234))
    r = await ask(signed_in)
    assert r.status_code == 409
    assert words in r.json()["detail"]


async def test_a_hub_with_no_schedule_says_it_is_not_reading(
    signed_in: AsyncClient, app: FastAPI
) -> None:
    app.state.scheduler = None
    r = await ask(signed_in)
    assert r.status_code == 409
    assert "not reading your hosts" in r.json()["detail"]


async def test_a_pass_needs_a_session_and_its_token(
    client: AsyncClient, account: Owner, app: FastAPI
) -> None:
    desk = Desk(Admission("admitted", 1234))
    app.state.scheduler = desk
    assert (await client.post("/api/passes")).status_code in (401, 403)
    assert (await sign_in(client, account)).status_code == 200
    assert (await client.post("/api/passes")).status_code == 403
    assert desk.asked == 0


async def test_nothing_is_said_until_a_pass_begun_since_has_ended(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    await seed.run(seed.now_ms - 1)
    assert await found(signed_in, issue, seed.now_ms) == {
        "state": "waiting",
        "ended_ms": None,
        "count": 1,
    }


@pytest.mark.parametrize(
    ("source", "stream", "issue", "state"),
    [
        # Seen by it, whatever else is true.
        ({}, {}, {"last_seen_ms": 0}, "seen"),
        ({"last_ok_ms": 0}, {"last_listed_ms": 0}, {}, "not_seen"),
        # The host was out of reach, or the stream was not listed, could not be read or is gone.
        ({}, {"last_listed_ms": 0}, {}, "not_read"),
        ({"last_ok_ms": 0}, {}, {}, "not_read"),
        # Lost on the way: its streams were listed, and this one's log may not have been read.
        ({"last_ok_ms": 0, "unreachable_since_ms": 0}, {"last_listed_ms": 0}, {}, "not_read"),
        ({"last_ok_ms": 0}, {"last_listed_ms": 0, "last_error": "No answer."}, {}, "not_read"),
        ({"last_ok_ms": 0}, {"last_listed_ms": 0, "gone": True}, {}, "not_read"),
        ({"last_ok_ms": 0}, {"last_listed_ms": 0, "logs_available": False}, {}, "not_read"),
        ({"last_ok_ms": 0}, {"last_listed_ms": 0, "ignored": True}, {}, "not_read"),
    ],
)
async def test_an_issue_is_not_seen_only_where_its_own_service_was_read(
    signed_in: AsyncClient,
    seed: Seed,
    source: dict[str, Any],
    stream: dict[str, Any],
    issue: dict[str, Any],
    state: str,
) -> None:
    def at(values: dict[str, Any]) -> dict[str, Any]:
        # A time is told as how long after the pass began.
        return {k: seed.now_ms + v if k.endswith("_ms") else v for k, v in values.items()}

    host = await seed.source(**at(source))
    app = await seed.stream(host, "app", **at(stream))
    wanted = await seed.issue(host, app, "ERROR x", count=7, **at(issue))
    await seed.run(seed.now_ms)
    assert await found(signed_in, wanted, seed.now_ms) == {
        "state": state,
        "ended_ms": seed.now_ms + 2_000,
        "count": 7,
    }


async def test_a_health_check_needs_no_logs_and_a_host_s_own_only_the_host(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source(last_ok_ms=seed.now_ms)
    app = await seed.stream(host, "app", last_listed_ms=seed.now_ms, logs_available=False)
    unhealthy = await seed.observation(host, app, "unhealthy")
    whole = await seed.observation(host, None, "slow")
    away = await seed.observation(host, None, "unreachable")
    await seed.run(seed.now_ms)
    assert (await found(signed_in, unhealthy, seed.now_ms))["state"] == "not_seen"
    # The host answered, but not its own checks: only its being out of reach is known to be over.
    assert (await found(signed_in, away, seed.now_ms))["state"] == "not_seen"
    assert (await found(signed_in, whole, seed.now_ms))["state"] == "not_read"
    await seed.update(schema.sources, host, last_checked_ms=seed.now_ms)
    assert (await found(signed_in, whole, seed.now_ms))["state"] == "not_seen"


async def test_a_log_read_in_part_says_nothing_of_what_was_not_seen(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source(last_ok_ms=seed.now_ms)
    app = await seed.stream(host, "app", last_listed_ms=seed.now_ms)
    logged = await seed.issue(host, app, "ERROR x")
    unhealthy = await seed.observation(host, app, "unhealthy")
    await seed.run(seed.now_ms, truncated_streams=1)
    assert (await found(signed_in, logged, seed.now_ms))["state"] == "not_read"
    # A health check reads no log.
    assert (await found(signed_in, unhealthy, seed.now_ms))["state"] == "not_seen"


async def test_the_first_pass_since_is_the_one_told_of(signed_in: AsyncClient, seed: Seed) -> None:
    host = await seed.source(last_ok_ms=seed.now_ms + MIN)
    app = await seed.stream(host, "app", last_listed_ms=seed.now_ms + MIN)
    issue = await seed.issue(host, app, "ERROR x")
    await seed.run(seed.now_ms)
    await seed.run(seed.now_ms + MIN)
    assert (await found(signed_in, issue, seed.now_ms))["ended_ms"] == seed.now_ms + 2_000


async def test_a_check_of_no_issue_or_of_no_time_is_refused(
    signed_in: AsyncClient, seed: Seed
) -> None:
    r = await signed_in.get("/api/issues/999/check", params={"since_ms": 1})
    assert r.status_code == 404
    source = await seed.source()
    issue = await seed.issue(source, await seed.stream(source, "app"), "ERROR x")
    for params in ({}, {"since_ms": "soon"}):
        r = await signed_in.get(f"/api/issues/{issue}/check", params=params)
        assert r.status_code == 422
        assert "since_ms" in r.json()["detail"]
