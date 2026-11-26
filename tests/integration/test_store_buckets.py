"""The group each open issue is shown under on the Issues page, worked out in SQL."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.store.buckets import LIVE_MS, STOPPED_MS, bucket_counts, placed_subquery
from seed import DAY, MIN, H, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def placed(seed: Seed, filters: list[Any] | None = None) -> dict[int, tuple[str, str]]:
    """Each open issue's own bucket and the one it is shown under."""
    q = placed_subquery(filters or [], seed.now_ms)
    async with seed.engine.connect() as conn:
        rows = await conn.execute(sa.select(q.c.id, q.c.bucket, q.c.placed))
        return {row.id: (row.bucket, row.placed) for row in rows}


async def shown(seed: Seed) -> dict[int, str]:
    return {k: v[1] for k, v in (await placed(seed)).items()}


async def open_issue(seed: Seed, source: int, stream: int | None, title: str, **v: Any) -> int:
    return await seed.issue(source, stream, title, **({"status": "open"} | v))


async def test_each_rule_gives_its_bucket(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    quiet = await seed.stream(source, "quiet", pin="ignore")
    off = await seed.source("off", enabled=False)
    now = seed.now_ms
    want = {
        await seed.issue(source, app, "hard", status="open", hard_rule=True): "needs",
        await open_issue(seed, source, app, "noise", severity="ignore"): "aside",
        await open_issue(seed, source, app, "muted", muted_until_ms=now + H): "aside",
        await open_issue(seed, source, app, "pinned", pin="ignore"): "aside",
        await open_issue(seed, source, quiet, "stream pinned"): "aside",
        await open_issue(seed, off, None, "off host"): "aside",
        await open_issue(seed, source, app, "live", last_seen_ms=now - 30 * MIN): "live",
        await open_issue(seed, source, app, "wait", last_seen_ms=now - 5 * H): "wait",
        await open_issue(seed, source, app, "stopped", last_seen_ms=now - 13 * H): "stopped",
    }
    await seed.issue(source, app, "gone", status="resolved")
    assert await shown(seed) == want


async def test_the_boundaries(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    want = {
        await open_issue(seed, source, app, "a", last_seen_ms=now - LIVE_MS): "live",
        await open_issue(seed, source, app, "b", last_seen_ms=now - LIVE_MS - 1): "wait",
        await open_issue(seed, source, app, "c", last_seen_ms=now - STOPPED_MS): "wait",
        await open_issue(seed, source, app, "d", last_seen_ms=now - STOPPED_MS - 1): "stopped",
        await open_issue(
            seed, source, app, "e", muted_until_ms=now, last_seen_ms=now - 5 * H
        ): "wait",
    }
    assert await shown(seed) == want


async def test_a_host_that_is_down_is_a_need(seed: Seed) -> None:
    source = await seed.source(unreachable_since_ms=seed.now_ms - H)
    down = await seed.observation(source, None, "unreachable", status="open")
    assert await shown(seed) == {down: "needs"}


async def test_a_learning_log_issue_follows_its_activity(seed: Seed) -> None:
    source = await seed.source(learning_until_ms=seed.now_ms + DAY)
    app = await seed.stream(source, "app")
    issue = await seed.issue(source, app, "new", status="new", last_seen_ms=seed.now_ms - 5 * MIN)
    assert await shown(seed) == {issue: "live"}


async def test_a_future_sighting_is_live(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    ahead = await open_issue(seed, source, app, "ahead", last_seen_ms=seed.now_ms + 10 * MIN)
    assert await shown(seed) == {ahead: "live"}


async def test_a_topic_set_is_placed_with_its_most_recent_member(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    recent = await open_issue(seed, source, app, "a", topic="Tunnel", last_seen_ms=now - 10 * MIN)
    old = await open_issue(seed, source, app, "b", topic="Tunnel", last_seen_ms=now - 20 * H)
    assert await placed(seed) == {recent: ("live", "live"), old: ("stopped", "live")}


async def test_sets_match_topics_in_any_case(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    await open_issue(seed, source, app, "a", topic="Tunnel", last_seen_ms=now - 10 * MIN)
    old = await open_issue(seed, source, app, "b", topic="TUNNEL", last_seen_ms=now - 20 * H)
    assert (await shown(seed))[old] == "live"


async def test_a_topic_set_spans_hosts(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    now = seed.now_ms
    recent = await open_issue(
        seed, db, await seed.stream(db, "a"), "a", topic="Tunnel", last_seen_ms=now - 10 * MIN
    )
    old = await open_issue(
        seed, store, await seed.stream(store, "b"), "b", topic="tunnel", last_seen_ms=now - 20 * H
    )
    assert await placed(seed) == {recent: ("live", "live"), old: ("stopped", "live")}


async def test_source_wide_observations_on_two_hosts_are_never_one_set(seed: Seed) -> None:
    now = seed.now_ms
    found = {}
    for name, seen in (("db-1", now - 10 * MIN), ("store-2", now - 20 * H)):
        source = await seed.source(name)
        found[name] = await seed.observation(
            source, None, "unreachable", status="open", topic="Tunnel", last_seen_ms=seen
        )
    assert await shown(seed) == {found["db-1"]: "live", found["store-2"]: "stopped"}


async def test_sets_never_reach_needs_or_aside(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    now = seed.now_ms
    need = await seed.issue(source, app, "a", status="open", hard_rule=True, topic="Tunnel")
    muted = await open_issue(seed, source, app, "b", topic="Tunnel", muted_until_ms=now + H)
    stopped = await open_issue(seed, source, app, "c", topic="Tunnel", last_seen_ms=now - 20 * H)
    assert await shown(seed) == {need: "needs", muted: "aside", stopped: "stopped"}


async def test_a_hosts_set_is_placed_with_its_newest_member(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    now = seed.now_ms
    title = "ERROR connection reset by peer"
    recent = await open_issue(
        seed, db, await seed.stream(db, "web-1"), title, last_seen_ms=now - 10 * MIN
    )
    old = await open_issue(
        seed, store, await seed.stream(store, "web-1"), title, last_seen_ms=now - 20 * H
    )
    assert await placed(seed) == {recent: ("live", "live"), old: ("stopped", "live")}


async def test_one_title_on_one_host_is_no_set(seed: Seed) -> None:
    db = await seed.source("db-1")
    now = seed.now_ms
    title = "ERROR connection reset by peer"
    await open_issue(seed, db, await seed.stream(db, "web-1"), title, last_seen_ms=now - 10 * MIN)
    old = await open_issue(
        seed, db, await seed.stream(db, "web-2"), title, last_seen_ms=now - 20 * H
    )
    assert (await shown(seed))[old] == "stopped"


async def test_a_check_fold_is_placed_together(seed: Seed) -> None:
    source = await seed.source()
    now = seed.now_ms
    keys = ["devices_offline:a", "devices_offline:b", "devices_offline:c"]
    seen = [now - 5 * MIN, now - 5 * H, now - 20 * H]
    ids = [
        await seed.observation(source, None, key, status="open", last_seen_ms=at)
        for key, at in zip(keys, seen, strict=True)
    ]
    assert await shown(seed) == dict.fromkeys(ids, "live")


async def test_counts_follow_placement_and_filters(seed: Seed) -> None:
    source = await seed.source()
    other = await seed.source("other")
    app = await seed.stream(source, "app")
    web = await seed.stream(other, "web")
    now = seed.now_ms
    await open_issue(seed, source, app, "a", topic="Tunnel", last_seen_ms=now - 10 * MIN)
    await open_issue(seed, source, app, "b", topic="Tunnel", last_seen_ms=now - 20 * H)
    await open_issue(seed, other, web, "c", last_seen_ms=now - 5 * H)
    async with seed.engine.connect() as conn:
        everything = await bucket_counts(conn, [], now)
        one = await bucket_counts(conn, [schema.issues.c.source_id == source], now)
    assert everything == {"needs": 0, "live": 2, "wait": 1, "stopped": 0, "aside": 0}
    assert one == {"needs": 0, "live": 2, "wait": 0, "stopped": 0, "aside": 0}
