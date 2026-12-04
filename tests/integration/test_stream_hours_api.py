from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import H, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def hours(client: AsyncClient, stream_id: int) -> list[dict[str, Any]]:
    r = await client.get(f"/api/streams/{stream_id}/hours")
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["hours"]
    return found


async def test_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "app")
    assert (await client.get(f"/api/streams/{stream}/hours")).status_code == 401


async def test_no_such_stream_is_404(signed_in: AsyncClient) -> None:
    for wanted in ("99", "0", "x"):
        r = await signed_in.get(f"/api/streams/{wanted}/hours")
        assert r.status_code == 404 and r.json()["detail"] == "No such stream."


async def test_the_twenty_four_clock_hours_to_now_oldest_first(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    current = now - now % H
    host = await seed.source()
    app = await seed.stream(host, "app")
    other = await seed.stream(host, "other")
    for stream_id, hour, events in (
        (app, current, 40),
        (app, current - 2 * H, 1200),
        (app, current - 23 * H, 7),
        # Before the 24 hours, and another stream's.
        (app, current - 24 * H, 999),
        (other, current, 5),
    ):
        await seed.insert(
            schema.stream_hours, stream_id=stream_id, hour_ms=hour, events=events, candidates=0
        )
    for hour in (current, current - H, current - 2 * H):
        await seed.insert(schema.stream_read_hours, stream_id=app, hour_ms=hour)

    found = await hours(signed_in, app)
    assert [h["hour_ms"] for h in found] == [current - k * H for k in range(23, -1, -1)]
    by_hour = {h["hour_ms"]: (h["events"], h["read"]) for h in found}
    assert by_hour[current] == (40, True)
    # Read whole and quiet is told apart from not read at all.
    assert by_hour[current - H] == (0, True)
    assert by_hour[current - 2 * H] == (1200, True)
    assert by_hour[current - 23 * H] == (7, False)
    assert by_hour[current - 3 * H] == (0, False)


async def test_an_hour_is_capped_by_the_worst_issue_seen_in_it(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    current = now - now % H
    host = await seed.source()
    app = await seed.stream(host, "app")
    other = await seed.stream(host, "other")
    verdict = {"summary": "Made up.", "by": "model", "base": "alert"}
    needs = await seed.issue(
        host, app, "disk", level=30, status="open", severity="alert", verdict=verdict
    )
    warning = await seed.issue(host, app, "slow", level=30, status="open", severity="digest")
    error = await seed.issue(host, app, "failed", level=40, status="resolved", severity="digest")
    info = await seed.issue(host, app, "chatter", level=20, status="open", severity="digest")
    aside = await seed.issue(host, app, "noise", level=40, status="open", severity="ignore")
    elsewhere = await seed.issue(host, other, "theirs", level=40, status="open")
    for issue_id, hour in (
        (needs, current),
        (warning, current),
        (warning, current - H),
        (error, current - H),
        (warning, current - 2 * H),
        (info, current - 3 * H),
        (aside, current - 4 * H),
        (elsewhere, current - 5 * H),
    ):
        await seed.insert(schema.issue_hours, issue_id=issue_id, hour_ms=hour, count=2)
    caps = {(current - h["hour_ms"]) // H: h["cap"] for h in await hours(signed_in, app)}
    assert [caps[k] for k in range(7)] == ["needs", "error", "warning", None, None, None, None]
