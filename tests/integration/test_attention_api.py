"""The needs count and the hub's run timing on their own, which the top bar reads on every page."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from seed import MIN, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def test_attention_matches_the_dashboard(signed_in: AsyncClient, seed: Seed) -> None:
    near = await seed.source("near")
    app = await seed.stream(near, "app")
    await seed.issue(near, app, "crash", status="open", hard_rule=True)
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    await seed.observation(far, None, "unreachable", status="open", hard_rule=True)
    await seed.run(seed.now_ms - 3 * MIN)
    attention = (await signed_in.get("/api/attention")).json()
    dashboard = (await signed_in.get("/api/dashboard")).json()
    assert attention == {
        "needs": dashboard["verdict"]["needs"],
        "last_run_ms": dashboard["verdict"]["last_run_ms"],
        "next_run_ms": dashboard["verdict"]["next_run_ms"],
        "interval_seconds": dashboard["interval_seconds"],
        "suggestions": 0,
    }
    assert attention["needs"] == 2


async def test_attention_on_an_empty_hub(signed_in: AsyncClient) -> None:
    attention = (await signed_in.get("/api/attention")).json()
    assert (attention["needs"], attention["last_run_ms"], attention["next_run_ms"]) == (
        0,
        None,
        None,
    )


async def test_attention_needs_a_session(account: Owner, client: AsyncClient) -> None:
    assert (await client.get("/api/attention")).status_code == 401


async def test_attention_counts_open_suggestions_without_raising_needs(
    signed_in: AsyncClient, seed: Seed
) -> None:
    before = (await signed_in.get("/api/attention")).json()
    await seed.suggestion(key="a")
    await seed.suggestion(key="b")
    await seed.suggestion(key="c", status="dismissed", decided_ms=seed.now_ms)

    after = (await signed_in.get("/api/attention")).json()

    assert after["suggestions"] == 2
    assert after["needs"] == before["needs"]
