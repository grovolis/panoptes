"""The history of reach: the periods each host was out of reach, and its windows of maintenance,
over the hosts page's week or its 30 days."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

BOUNDS = "from_ms must be within the last 31 days."


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def reach(client: AsyncClient, **query: str | int) -> dict[str, Any]:
    r = await client.get("/api/sources/reach", params=query)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_each_host_has_its_periods_out_of_reach_and_its_maintenance_over_the_week(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    alpha = await seed.source("alpha")
    beta = await seed.source("beta", unreachable_since_ms=now - 20 * MIN)
    quiet = await seed.source("quiet")
    for source_id, start, end in (
        (alpha, now - 9 * DAY, now - 8 * DAY),
        (alpha, now - 7 * DAY - H, now - 7 * DAY + H),
        (alpha, now - 3 * DAY, now - 3 * DAY + 40 * MIN),
        (beta, now - 20 * MIN, None),
    ):
        await seed.insert(schema.outages, source_id=source_id, start_ms=start, end_ms=end)
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 2 * DAY,
        end_ms=now - 2 * DAY + 14 * MIN,
        limit_ms=now - 2 * DAY + H,
    )
    old = await seed.insert(
        schema.maintenance_windows, start_ms=now - 9 * DAY, end_ms=now - 9 * DAY + MIN, limit_ms=0
    )
    for window_id, kind in ((window, "docker_upgraded"), (window, "host_rebooted"), (old, "x")):
        await seed.insert(
            schema.maintenance_events,
            window_id=window_id,
            source_id=alpha,
            kind=kind,
            at_ms=now - 2 * DAY,
            detected_ms=now - 2 * DAY,
        )

    body = await reach(signed_in, from_ms=now - 7 * DAY)

    assert (body["from_ms"], body["now_ms"]) == (now - 7 * DAY, now)
    assert body["hosts"] == [
        {
            "source_id": alpha,
            "outages": [
                {"start_ms": now - 7 * DAY - H, "end_ms": now - 7 * DAY + H},
                {"start_ms": now - 3 * DAY, "end_ms": now - 3 * DAY + 40 * MIN},
            ],
            "maintenance": [{"start_ms": now - 2 * DAY, "end_ms": now - 2 * DAY + 14 * MIN}],
        },
        {
            "source_id": beta,
            "outages": [{"start_ms": now - 20 * MIN, "end_ms": None}],
            "maintenance": [],
        },
        {"source_id": quiet, "outages": [], "maintenance": []},
    ]


async def test_the_week_is_the_last_seven_days_unless_asked(
    signed_in: AsyncClient, seed: Seed
) -> None:
    body = await reach(signed_in)
    assert body["from_ms"] == seed.now_ms - 7 * DAY


@pytest.mark.parametrize("value", ["x", "-1", "0", str(10**20)])
async def test_a_start_outside_the_last_31_days_is_refused(
    signed_in: AsyncClient, seed: Seed, value: str
) -> None:
    r = await signed_in.get("/api/sources/reach", params={"from_ms": value})
    assert r.status_code == 422
    assert BOUNDS in r.text


async def test_a_start_31_days_back_is_taken(signed_in: AsyncClient, seed: Seed) -> None:
    body = await reach(signed_in, from_ms=seed.now_ms - 31 * DAY)
    assert body["from_ms"] == seed.now_ms - 31 * DAY


async def test_a_start_a_day_further_back_is_refused(signed_in: AsyncClient, seed: Seed) -> None:
    r = await signed_in.get("/api/sources/reach", params={"from_ms": seed.now_ms - 32 * DAY})
    assert r.status_code == 422
    assert BOUNDS in r.text


async def test_the_30_days_hold_a_period_that_ended_weeks_ago(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    alpha = await seed.source("alpha")
    await seed.insert(
        schema.outages, source_id=alpha, start_ms=now - 20 * DAY, end_ms=now - 20 * DAY + H
    )
    body = await reach(signed_in, from_ms=now - 30 * DAY)
    assert body["hosts"] == [
        {
            "source_id": alpha,
            "outages": [{"start_ms": now - 20 * DAY, "end_ms": now - 20 * DAY + H}],
            "maintenance": [],
        }
    ]
