from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def changes(client: AsyncClient, source_id: int) -> list[dict[str, Any]]:
    r = await client.get(f"/api/sources/{source_id}/changes")
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["changes"]
    return found


async def change(seed: Seed, stream_id: int, at_ms: int, kind: str, **detail: str) -> None:
    await seed.insert(
        schema.stream_changes, stream_id=stream_id, at_ms=at_ms, kind=kind, detail=detail
    )


async def test_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    host = await seed.source()
    assert (await client.get(f"/api/sources/{host}/changes")).status_code == 401


async def test_no_such_host_is_404(signed_in: AsyncClient) -> None:
    assert (await signed_in.get("/api/sources/99/changes")).status_code == 404
    assert (await signed_in.get("/api/sources/x/changes")).status_code == 404


async def test_what_changed_on_the_host_in_the_last_seven_days_newest_first(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    other = await seed.source("elsewhere")
    db = await seed.stream(host, "db", image="postgres:17.7", first_seen_ms=now - 30 * DAY)
    exporter = await seed.stream(host, "exporter", first_seen_ms=now - 3 * DAY)
    runner = await seed.stream(host, "runner", first_seen_ms=now - 30 * DAY)
    away = await seed.stream(other, "away")
    await change(
        seed,
        db,
        now - 4 * DAY,
        "image_changed",
        container_id="c" * 64,
        image="postgres:17.7",
        previous_image_id="sha256:" + "1" * 64,
        image_id="sha256:" + "2" * 64,
    )
    # Created as the hub first saw it: a new container.
    await change(
        seed, exporter, now - 3 * DAY - MIN, "created", container_id="d" * 64, image="exp:0.15"
    )
    # Created long after the hub first saw it: the same container made again.
    await change(seed, runner, now - 2 * H, "created", container_id="e" * 64, image="runner:2")
    # Older than a week, not a change of what runs, or on another host: none is told.
    await change(seed, db, now - 8 * DAY, "created", container_id="f" * 64, image="postgres:17.6")
    await change(seed, db, now - H, "checkpoint_reset")
    await change(seed, db, now - H, "pinned", pin="alert", by="owner")
    await change(seed, away, now - H, "created", container_id="a" * 64, image="x:1")
    assert await changes(signed_in, host) == [
        {
            "at_ms": now - 2 * H,
            "kind": "created",
            "first": False,
            "stream": {"id": runner, "name": "runner"},
            "image": "runner:2",
            "from": None,
            "to": None,
        },
        {
            "at_ms": now - 3 * DAY - MIN,
            "kind": "created",
            "first": True,
            "stream": {"id": exporter, "name": "exporter"},
            "image": "exp:0.15",
            "from": None,
            "to": None,
        },
        {
            "at_ms": now - 4 * DAY,
            "kind": "image_changed",
            "first": False,
            "stream": {"id": db, "name": "db"},
            "image": "postgres:17.7",
            "from": None,
            "to": None,
        },
    ]


async def test_an_update_says_its_versions_as_the_source_gave_them(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    home = await seed.source("Home Assistant", kind="home_assistant")
    core = await seed.stream(home, "core", key="ha:core", image="Home Assistant Core")
    await change(seed, core, now - H, "updated", **{"from": "2026.11.0", "to": "2026.12.0"})
    # A detail that is not what the hub writes is left out rather than shown.
    await seed.insert(
        schema.stream_changes,
        stream_id=core,
        at_ms=now - 2 * H,
        kind="updated",
        detail={"from": 3, "to": ["x"]},
    )
    assert await changes(signed_in, home) == [
        {
            "at_ms": now - H,
            "kind": "updated",
            "first": False,
            "stream": {"id": core, "name": "core"},
            "image": None,
            "from": "2026.11.0",
            "to": "2026.12.0",
        },
        {
            "at_ms": now - 2 * H,
            "kind": "updated",
            "first": False,
            "stream": {"id": core, "name": "core"},
            "image": None,
            "from": None,
            "to": None,
        },
    ]


async def test_a_host_with_nothing_changed_has_no_changes(
    signed_in: AsyncClient, seed: Seed
) -> None:
    host = await seed.source()
    await seed.stream(host, "app")
    assert await changes(signed_in, host) == []


async def test_a_service_gone_in_the_week_is_told_at_the_time_it_was_last_listed(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    other = await seed.source("elsewhere")
    job = await seed.stream(
        host, "job", image="example/job:3", gone=True, last_listed_ms=now - 2 * DAY
    )
    runner = await seed.stream(host, "runner", first_seen_ms=now - 30 * DAY)
    await change(seed, runner, now - 3 * DAY, "created", container_id="e" * 64, image="runner:2")
    await change(seed, job, now - 4 * DAY, "created", container_id="d" * 64, image="example/job:3")
    # Gone longer ago than the week, one the owner chose not to watch, one still listed and one
    # of another host: none is told as gone.
    await seed.stream(host, "old", gone=True, last_listed_ms=now - 8 * DAY)
    await seed.stream(host, "muted", gone=True, ignored=True, last_listed_ms=now - H)
    await seed.stream(host, "app", last_listed_ms=now - H)
    await seed.stream(other, "away", gone=True, last_listed_ms=now - H)
    assert [
        (c["kind"], c["at_ms"], c["stream"]["name"]) for c in await changes(signed_in, host)
    ] == [
        ("gone", now - 2 * DAY, "job"),
        ("created", now - 3 * DAY, "runner"),
        ("created", now - 4 * DAY, "job"),
    ]
    [gone, *_] = await changes(signed_in, host)
    assert gone == {
        "at_ms": now - 2 * DAY,
        "kind": "gone",
        "first": False,
        "stream": {"id": job, "name": "job"},
        "image": "example/job:3",
        "from": None,
        "to": None,
    }
