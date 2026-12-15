from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.store.pipeline import OVERFLOW
from seed import DAY, H, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def routine(client: AsyncClient, stream_id: int) -> dict[str, Any]:
    r = await client.get(f"/api/streams/{stream_id}/routine-lines")
    assert r.status_code == 200, r.text
    found: dict[str, Any] = r.json()
    return found


async def pattern(
    seed: Seed,
    stream_id: int,
    fingerprint: str,
    count: int,
    *,
    template: str | None = None,
    first_seen_ms: int | None = None,
    last_seen_ms: int | None = None,
) -> None:
    await seed.insert(
        schema.patterns,
        stream_id=stream_id,
        fingerprint=fingerprint,
        level=20,
        count=count,
        first_seen_ms=first_seen_ms or seed.now_ms - 3 * DAY,
        last_seen_ms=last_seen_ms or seed.now_ms - H,
        template=template,
    )


async def test_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    stream = await seed.stream(await seed.source(), "app")
    assert (await client.get(f"/api/streams/{stream}/routine-lines")).status_code == 401


async def test_no_such_stream_is_404(signed_in: AsyncClient) -> None:
    for wanted in ("99", "0", "x"):
        r = await signed_in.get(f"/api/streams/{wanted}/routine-lines")
        assert r.status_code == 404 and r.json()["detail"] == "No such stream."


async def test_a_stream_with_no_patterns_has_no_routine(signed_in: AsyncClient, seed: Seed) -> None:
    app = await seed.stream(await seed.source(), "app")
    assert await routine(signed_in, app) == {"kinds": 0, "lines": 0, "since_ms": None, "top": []}


async def test_routine_is_what_never_became_an_issue_and_what_was_judged_noise_and_settled(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    app = await seed.stream(host, "app")
    other = await seed.stream(host, "other")

    async def issue(key: str, status: str, severity: str | None) -> int:
        return await seed.issue(
            host, app, f"title {key}", key=key, status=status, severity=severity
        )

    # Lines that never became an issue: counted, with no text to show.
    await pattern(seed, app, "f-info", 5000, first_seen_ms=now - 6 * DAY)
    await pattern(seed, app, "f-debug", 300)
    # The overflow row is no one kind of line.
    await pattern(seed, app, OVERFLOW, 9999, first_seen_ms=now - 9 * DAY)
    # Judged noise and settled: shown with their text, the busiest first.
    settled = await issue("f-health", "resolved", "ignore")
    await pattern(
        seed, app, "f-health", 1200, template="GET /health <*> 200", last_seen_ms=now - 60_000
    )
    later = await issue("f-sync", "routine", "ignore")
    await pattern(seed, app, "f-sync", 80, template="synced <n> entities")
    small = await issue("f-cache", "resolved", "ignore")
    await pattern(seed, app, "f-cache", 7, template="cache warmed in <n> ms")
    smallest = await issue("f-tick", "resolved", "ignore")
    await pattern(seed, app, "f-tick", 2, template="tick")
    # Noise from before templates were kept: counted, but it has no text to show.
    await issue("f-old", "resolved", "ignore")
    await pattern(seed, app, "f-old", 40)
    # Not routine: whatever is still going, and a problem that was worth telling.
    for key, status, severity in (
        ("f-open", "open", "ignore"),
        ("f-worse", "worse", "ignore"),
        ("f-new", "new", None),
        ("f-untriaged", "untriaged", None),
        ("f-returned", "returned", "ignore"),
        ("f-alerted", "resolved", "alert"),
        ("f-told", "resolved", "digest"),
    ):
        await issue(key, status, severity)
        await pattern(seed, app, key, 100_000, template=f"line {key}")
    # Another stream's lines, and its issue of the same key.
    await seed.issue(host, other, "elsewhere", key="f-else", status="resolved", severity="ignore")
    await pattern(seed, other, "f-else", 777, template="elsewhere")

    found = await routine(signed_in, app)
    assert found["kinds"] == 7
    assert found["lines"] == 5000 + 300 + 1200 + 80 + 7 + 2 + 40
    assert found["since_ms"] == now - 6 * DAY
    assert found["top"] == [
        {
            "issue_id": settled,
            "template": "GET /health <*> 200",
            "count": 1200,
            "last_seen_ms": now - 60_000,
        },
        {
            "issue_id": later,
            "template": "synced <n> entities",
            "count": 80,
            "last_seen_ms": now - H,
        },
        {
            "issue_id": small,
            "template": "cache warmed in <n> ms",
            "count": 7,
            "last_seen_ms": now - H,
        },
    ]
    assert smallest not in {row["issue_id"] for row in found["top"]}


async def test_an_observation_of_the_same_key_is_no_pattern_s_issue(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source()
    app = await seed.stream(host, "app")
    await seed.issue(host, app, "observed", kind="observation", key="f-same", status="open")
    await pattern(seed, app, "f-same", 12, template=None)
    found = await routine(signed_in, app)
    assert (found["kinds"], found["lines"], found["top"]) == (1, 12, [])
