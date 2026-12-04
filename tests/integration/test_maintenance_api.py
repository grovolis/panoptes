from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.maintenance import GRACE_MS
from panoptes.store.lanes import Span, mark_hours
from panoptes.store.maintenance import MAX_VIEW_EVENTS, read_windows
from seed import MIN, H, Seed

BOUNDS = "hours must be a whole number from 1 to 168."


@pytest.fixture
def clock(clock: Clock) -> Clock:
    # Half past the hour, so that the current hour has time on either side.
    clock.advance(30 * MIN)
    return clock


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def window(seed: Seed, start: int, end: int, **values: Any) -> int:
    row = {"start_ms": start, "end_ms": end, "limit_ms": start + 3_600_000} | values
    return await seed.insert(schema.maintenance_windows, **row)


async def event(
    seed: Seed, window_id: int, source_id: int, kind: str, at_ms: int, **detail: str
) -> int:
    return await seed.insert(
        schema.maintenance_events,
        window_id=window_id,
        source_id=source_id,
        kind=kind,
        at_ms=at_ms,
        detected_ms=at_ms,
        detail=detail,
    )


async def test_windows_listed_newest_first_with_counts(signed_in: AsyncClient, seed: Seed) -> None:
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    now = seed.now_ms
    old = await window(seed, now - 5 * H, now - 5 * H + 15 * MIN, settled_ms=now - 4 * H)
    await event(seed, old, alpha, "container_restarted", now - 5 * H + MIN, name="web")
    new = await window(seed, now - 20 * MIN, now + 10 * MIN)
    # A container's restart comes first, but the host-wide event leads.
    await event(seed, new, beta, "container_restarted", now - 19 * MIN, name="web")
    await event(
        seed, new, alpha, "docker_upgraded", now - 18 * MIN, **{"from": "1.0.0", "to": "1.1.0"}
    )
    # Too old to overlap the day.
    ancient = await window(seed, now - 40 * H, now - 40 * H + 15 * MIN)
    await event(seed, ancient, alpha, "docker_restarted", now - 40 * H)
    await seed.issue(alpha, None, "old", maintenance_id=old, status=Status.RESOLVED)
    await seed.issue(alpha, None, "ancient", maintenance_id=ancient, status=Status.RESOLVED)
    # A window that linked no issue explains nothing, so neither page shows it.
    empty = await window(seed, now - 2 * H, now - 2 * H + 15 * MIN, settled_ms=now - H)
    await event(seed, empty, beta, "docker_restarted", now - 2 * H)
    a = await seed.issue(alpha, None, "one", maintenance_id=new)
    b = await seed.issue(beta, None, "two", maintenance_id=new, status=Status.RESOLVED)
    await seed.issue(alpha, None, "three", maintenance_id=new, status=Status.RESOLVED)
    assert a != b

    r = await signed_in.get("/api/maintenance")

    assert r.status_code == 200
    windows = r.json()["windows"]
    assert [w["id"] for w in windows] == [new, old]
    first = windows[0]
    assert first["start_ms"] == now - 20 * MIN
    assert first["end_ms"] == now + 10 * MIN
    assert first["holds_until_ms"] == now + 10 * MIN + GRACE_MS
    assert first["settled"] is False
    assert (first["began"], first["stopped"], first["still"]) == (3, 2, 1)
    assert first["words"] == "Docker upgraded 1.0.0 → 1.1.0 on alpha"
    assert [(e["kind"], e["host"], e["source_id"]) for e in first["events"]] == [
        ("container_restarted", "beta", beta),
        ("docker_upgraded", "alpha", alpha),
    ]
    assert first["events"][1]["words"] == "Docker upgraded 1.0.0 → 1.1.0 on alpha"
    assert first["events"][0]["at_ms"] == now - 19 * MIN
    assert windows[1]["settled"] is True
    assert windows[1]["words"] == "web restarted on alpha"
    assert (windows[1]["began"], windows[1]["still"]) == (1, 0)

    wider = (await signed_in.get("/api/maintenance", params={"hours": 48})).json()["windows"]
    assert [w["id"] for w in wider] == [new, old, ancient]
    narrow = (await signed_in.get("/api/maintenance", params={"hours": 1})).json()["windows"]
    assert [w["id"] for w in narrow] == [new]


@pytest.mark.parametrize("hours", ["0", "169", "x", "-1", "1.5", ""])
async def test_hours_bounds(signed_in: AsyncClient, hours: str) -> None:
    r = await signed_in.get("/api/maintenance", params={"hours": hours})

    assert r.status_code == 422
    assert r.json()["detail"] == BOUNDS


async def test_hours_edges_are_accepted(signed_in: AsyncClient) -> None:
    for hours in ("1", "168"):
        assert (await signed_in.get("/api/maintenance", params={"hours": hours})).status_code == 200


async def test_issue_row_carries_maintenance(signed_in: AsyncClient, seed: Seed) -> None:
    alpha = await seed.source("alpha")
    now = seed.now_ms
    w = await window(seed, now - 20 * MIN, now + 10 * MIN)
    await event(seed, w, alpha, "container_restarted", now - 19 * MIN, name="web")
    await event(seed, w, alpha, "host_rebooted", now - 18 * MIN, **{"from": "6.0.0", "to": "6.0.1"})
    linked = await seed.issue(alpha, None, "linked", maintenance_id=w)
    plain = await seed.issue(alpha, None, "plain")

    rows = (await signed_in.get("/api/issues", params={"status": "all"})).json()["issues"]
    by_id = {row["id"]: row for row in rows}
    detail = (await signed_in.get(f"/api/issues/{linked}")).json()

    assert by_id[linked]["maintenance"] == {"id": w, "words": "the reboot of alpha"}
    assert by_id[plain]["maintenance"] is None
    assert detail["maintenance"] == {"id": w, "words": "the reboot of alpha"}
    assert (await signed_in.get(f"/api/issues/{plain}")).json()["maintenance"] is None


async def test_issues_filter_by_maintenance_includes_resolved(
    signed_in: AsyncClient, seed: Seed
) -> None:
    alpha = await seed.source("alpha")
    now = seed.now_ms
    w = await window(seed, now - 20 * MIN, now + 10 * MIN)
    other = await window(seed, now - 3 * H, now - 3 * H + 15 * MIN)
    await event(seed, w, alpha, "docker_restarted", now - 19 * MIN)
    await event(seed, other, alpha, "docker_restarted", now - 3 * H)
    open_ = await seed.issue(alpha, None, "open", maintenance_id=w)
    gone = await seed.issue(
        alpha, None, "gone", maintenance_id=w, status=Status.RESOLVED, resolved_ms=now - MIN
    )
    await seed.issue(alpha, None, "elsewhere", maintenance_id=other)
    await seed.issue(alpha, None, "unlinked")

    r = await signed_in.get("/api/issues", params={"maintenance": w})
    assert {row["id"] for row in r.json()["issues"]} == {open_, gone}

    # Status and bucket are ignored, so that the page's own choices cannot hide a member.
    r = await signed_in.get(
        "/api/issues", params={"maintenance": w, "status": "open", "bucket": "needs"}
    )
    assert r.status_code == 200
    assert {row["id"] for row in r.json()["issues"]} == {open_, gone}

    r = await signed_in.get("/api/issues", params={"maintenance": 9999})
    assert r.status_code == 200
    assert r.json()["issues"] == []


@pytest.mark.parametrize("value", ["0", "-1", "x", "1.5", ""])
async def test_maintenance_filter_bounds(signed_in: AsyncClient, value: str) -> None:
    r = await signed_in.get("/api/issues", params={"maintenance": value})

    assert r.status_code == 422
    assert r.json()["detail"] == "maintenance must be a positive whole number."


async def test_lane_marks_maintenance_hour(signed_in: AsyncClient, seed: Seed) -> None:
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    now = seed.now_ms
    hour = now - now % H
    w = await window(seed, hour - 3 * H, hour - 3 * H + 15 * MIN)
    await event(seed, w, alpha, "docker_restarted", hour - 3 * H + 10 * MIN)
    await event(seed, w, alpha, "container_restarted", hour - 5 * H + 10 * MIN, name="web")
    # Before the day the lane shows, so that it marks nothing.
    await event(seed, w, alpha, "docker_restarted", hour - 80 * H)

    body = (await signed_in.get("/api/sources/lanes")).json()
    lanes = {lane["source_id"]: lane for lane in body["lanes"]}

    marks = lanes[alpha]["marks"]
    assert [i for i, m in enumerate(marks) if m == "maintenance"] == [66, 68]
    assert set(lanes[beta]["marks"]) == {None}
    # The window linked no issue, so it marks the lane but is not listed as a line.
    assert (await signed_in.get("/api/maintenance")).json()["windows"] == []


def test_maintenance_ranks_below_down_and_now_and_above_earlier_and_alerted() -> None:
    spans = [
        Span(0, H, "alerted"),
        Span(0, H, "earlier"),
        Span(0, H, "maintenance"),
        Span(H, 2 * H, "maintenance"),
        Span(H, 2 * H, "now"),
        Span(2 * H, 3 * H, "maintenance"),
        Span(2 * H, 3 * H, "down"),
        Span(3 * H, 4 * H, "alerted"),
        Span(3 * H, 4 * H, "maintenance"),
    ]

    assert mark_hours(0, 4, spans) == ["maintenance", "now", "down", "maintenance"]


async def test_a_window_with_several_events_lists_each_issue_once(
    signed_in: AsyncClient, seed: Seed
) -> None:
    alpha = await seed.source("alpha")
    beta = await seed.source("beta")
    now = seed.now_ms
    w = await window(seed, now - 20 * MIN, now + 10 * MIN)
    await event(seed, w, alpha, "container_restarted", now - 19 * MIN, name="web")
    await event(seed, w, beta, "docker_upgraded", now - 18 * MIN)
    await event(seed, w, alpha, "host_rebooted", now - 17 * MIN)
    await event(seed, w, beta, "docker_restarted", now - 16 * MIN)
    linked = [await seed.issue(alpha, None, f"issue {n}", maintenance_id=w) for n in range(3)]

    rows = (await signed_in.get("/api/issues", params={"maintenance": w})).json()["issues"]

    assert len(rows) == 3
    assert sorted(row["id"] for row in rows) == sorted(linked)


async def test_events_are_capped_and_counted(signed_in: AsyncClient, seed: Seed) -> None:
    alpha = await seed.source("alpha")
    now = seed.now_ms
    w = await window(seed, now - 20 * MIN, now + 10 * MIN)
    for n in range(MAX_VIEW_EVENTS + 3):
        await event(seed, w, alpha, "container_restarted", now - 19 * MIN + n, name=f"web{n}")
    await seed.issue(alpha, None, "fallout", maintenance_id=w)

    first = (await signed_in.get("/api/maintenance")).json()["windows"][0]

    assert len(first["events"]) == MAX_VIEW_EVENTS
    assert first["more_events"] == 3
    assert first["events"][0]["words"] == "web0 restarted on alpha"


async def test_a_bad_suggested_is_refused_even_with_a_window(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/issues", params={"maintenance": 1, "suggested": "2"})

    assert r.status_code == 422
    assert r.json()["detail"] == "suggested must be 1."


async def _query_count(engine: AsyncEngine, now_ms: int) -> int:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    sa.event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with engine.connect() as conn:
            await read_windows(conn, now_ms=now_ms, hours=24)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", record)
    return len(statements)


async def test_the_queries_do_not_grow_with_the_windows(engine: AsyncEngine, seed: Seed) -> None:
    alpha = await seed.source("alpha")
    now = seed.now_ms

    async def one_more(n: int) -> None:
        w = await window(seed, now - (n + 1) * 10 * MIN, now - (n + 1) * 10 * MIN + 5 * MIN)
        await event(seed, w, alpha, "docker_restarted", now - (n + 1) * 10 * MIN)
        await seed.issue(alpha, None, f"issue {n}", maintenance_id=w)

    await one_more(0)
    few = await _query_count(engine, now)
    for n in range(1, 6):
        await one_more(n)
    assert await _query_count(engine, now) == few
