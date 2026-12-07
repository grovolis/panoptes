"""What changed since a time: the issues, services and hosts Today lists since the owner last
looked."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

CHANGES = "/api/changes"
SINCE_PROBLEM = "since_ms must be a time within the last 8 days."


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def read(client: AsyncClient, since_ms: int) -> dict[str, Any]:
    r = await client.get(CHANGES, params={"since_ms": since_ms})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def changes(client: AsyncClient, since_ms: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = (await read(client, since_ms))["changes"]
    return found


def told(rows: list[dict[str, Any]]) -> list[tuple[str, int, int | None]]:
    return [(row["kind"], row["at_ms"], row["issue_id"]) for row in rows]


async def event(seed: Seed, issue_id: int, at_ms: int, kind: str, **detail: Any) -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail=detail)


QUIET = {"status": "open", "severity": "digest"}


async def test_what_became_of_the_issues_since_newest_first(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    since = now - DAY
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    new = await seed.issue(host, pg, "FATAL too many clients", status="new", topic="Connections")
    await event(seed, new, now - 2 * H, "created")
    worse = await seed.issue(host, pg, "ERROR retries", status="worse", first_seen_ms=now - 9 * DAY)
    await event(seed, worse, now - 9 * DAY, "created")
    await event(seed, worse, now - 3 * H, "escalated")
    back = await seed.issue(host, pg, "ERROR timeouts", **QUIET, first_seen_ms=now - 9 * DAY)
    await event(seed, back, now - 9 * DAY, "created")
    await event(seed, back, now - 2 * DAY, "resolved")
    await event(seed, back, now - 4 * H, "returned")
    done = await seed.issue(
        host, None, "ERROR export", status="resolved", severity="digest", resolved_ms=now - 5 * H
    )
    await event(seed, done, now - 5 * H, "resolved")
    stopped = await seed.issue(host, pg, "ERROR sync", **QUIET, last_seen_ms=now - 18 * H)
    # What the owner did is not news to them, nor is a verdict or an alert a change of state.
    mine = await seed.issue(host, pg, "ERROR mine", status="resolved", resolved_ms=now - H)
    await event(seed, mine, now - H, "resolved", by="owner")
    await event(seed, new, now - H, "verdict")
    await event(seed, new, now - H, "alert_sent")

    body = await read(signed_in, since)
    assert (body["since_ms"], body["now_ms"], body["more"]) == (since, now, False)
    assert told(body["changes"]) == [
        ("issue_new", now - 2 * H, new),
        ("issue_worse", now - 3 * H, worse),
        ("issue_returned", now - 4 * H, back),
        ("issue_resolved", now - 5 * H, done),
        # Twelve hours after it was last seen.
        ("issue_stopped", now - 6 * H, stopped),
    ]
    first, second, third, fourth, fifth = body["changes"]
    assert first == {
        "kind": "issue_new",
        "at_ms": now - 2 * H,
        "source": {"id": host, "name": "db-1"},
        "stream": {"id": pg, "name": "postgres"},
        "issue_id": new,
        "title": "FATAL too many clients",
        "topic": "Connections",
        "bucket": "needs",
        "reason": "new",
        "image": None,
        "from": None,
        "to": None,
        "since_ms": None,
    }
    # The group each is in now, and why it needs the owner while it does.
    assert [(row["bucket"], row["reason"]) for row in (second, third, fourth, fifth)] == [
        ("needs", "worse"),
        ("live", None),
        (None, None),
        ("stopped", None),
    ]
    assert (fourth["stream"], fourth["topic"]) == (None, None)
    # Only what came after the time asked about.
    assert told(await changes(signed_in, now - 3 * H)) == [("issue_new", now - 2 * H, new)]
    assert await changes(signed_in, now) == []


async def test_issues_set_aside_learning_or_explained_by_maintenance_are_left_out(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("db-1")
    pg = await seed.stream(host, "postgres")
    noisy = await seed.stream(host, "noisy", pin="ignore")
    learning = await seed.source("new-1", learning_until_ms=now + DAY)
    off = await seed.source("off-1", enabled=False)
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=now - 3 * H,
        end_ms=now - 2 * H,
        limit_ms=now - 2 * H,
        settled_ms=now - 2 * H,
    )
    left_out = [
        await seed.issue(host, pg, "INFO harmless", status="open", severity="ignore"),
        await seed.issue(host, pg, "ERROR muted", **QUIET, muted_until_ms=now + DAY),
        await seed.issue(host, pg, "ERROR pinned", **QUIET, pin="ignore"),
        await seed.issue(host, noisy, "ERROR on a pinned stream", **QUIET),
        await seed.issue(host, pg, "ERROR restarted", **QUIET, maintenance_id=window),
        await seed.issue(learning, None, "ERROR still learning"),
        await seed.issue(off, None, "ERROR not watched", **QUIET),
        await seed.issue(host, pg, "INFO harmless and gone", status="resolved", severity="ignore"),
        # Gone quiet, and set aside all the same.
        await seed.issue(
            host,
            pg,
            "ERROR muted and quiet",
            **QUIET,
            muted_until_ms=now + DAY,
            last_seen_ms=now - 13 * H,
        ),
    ]
    for issue_id in left_out[:-2]:
        await event(seed, issue_id, now - H, "created")
    await event(seed, left_out[-2], now - H, "resolved")
    # A crash on a host still learning is told, as it is alerted on.
    crash = await seed.observation(learning, None, "crash:app", status="new", hard_rule=True)
    await event(seed, crash, now - 30 * MIN, "created")
    assert told(await changes(signed_in, now - DAY)) == [("issue_new", now - 30 * MIN, crash)]


async def test_what_became_of_the_services(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    since = now - DAY
    host = await seed.source("edge-1")
    old = now - 9 * DAY
    app = await seed.stream(host, "app", image="example/app:2.4.1", first_seen_ms=old)
    printer = await seed.stream(host, "label-printer", first_seen_ms=now - 3 * H)
    await seed.stream(host, "one-off", first_seen_ms=old, last_listed_ms=now - 4 * H, gone=True)
    await seed.insert(
        schema.stream_changes,
        stream_id=app,
        at_ms=now - 5 * H,
        kind="image_changed",
        detail={"container_id": "c", "image": "example/app:2.4.1", "image_id": "sha256:new"},
    )
    ha = await seed.source("home", kind="home_assistant")
    core = await seed.stream(ha, "Core", image="Home Assistant Core", first_seen_ms=old)
    await seed.stream(ha, "Supervisor", first_seen_ms=old)
    await seed.insert(
        schema.stream_changes,
        stream_id=core,
        at_ms=now - 6 * H,
        kind="updated",
        detail={"from": "2026.11.3", "to": "2026.12.1"},
    )
    scanner = await seed.stream(host, "scanner", first_seen_ms=old)
    silent = await seed.observation(host, scanner, "silent", **QUIET, title="scanner is silent")
    await event(seed, silent, now - 7 * H, "created")
    # Not changes of what runs: a container made again as it was, a log read again, a pin.
    for kind in ("created", "checkpoint_reset", "pinned"):
        await seed.insert(schema.stream_changes, stream_id=app, at_ms=now - H, kind=kind, detail={})
    # A change from before, a service long gone, and one the owner does not watch.
    await seed.insert(
        schema.stream_changes, stream_id=app, at_ms=since - H, kind="image_changed", detail={}
    )
    await seed.stream(host, "long-gone", first_seen_ms=old, last_listed_ms=since - H, gone=True)
    await seed.stream(host, "unwatched", first_seen_ms=now - H, ignored=True)

    found = await changes(signed_in, since)
    assert [(row["kind"], row["at_ms"], row["stream"]["name"]) for row in found] == [
        ("service_new", now - 3 * H, "label-printer"),
        ("service_gone", now - 4 * H, "one-off"),
        ("service_updated", now - 5 * H, "app"),
        ("service_updated", now - 6 * H, "Core"),
        ("service_silent", now - 7 * H, "scanner"),
    ]
    new, gone, updated, moved, quiet = found
    assert (gone["image"], gone["issue_id"]) == ("example/app:1.0", None)
    assert (new["source"], new["stream"]) == (
        {"id": host, "name": "edge-1"},
        {"id": printer, "name": "label-printer"},
    )
    assert (new["issue_id"], new["image"]) == (None, "example/app:1.0")
    assert (updated["image"], updated["from"], updated["to"]) == ("example/app:2.4.1", None, None)
    assert (moved["image"], moved["from"], moved["to"]) == (
        "Home Assistant Core",
        "2026.11.3",
        "2026.12.1",
    )
    assert (quiet["issue_id"], quiet["title"], quiet["bucket"], quiet["reason"]) == (
        silent,
        "scanner is silent",
        "needs",
        "silent",
    )


async def test_the_services_a_host_came_with_are_not_new(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source("fresh-1", created_ms=now - 2 * H)
    for name in ("app", "db", "proxy"):
        await seed.stream(host, name, first_seen_ms=now - 2 * H)
    later = await seed.stream(host, "worker", first_seen_ms=now - H)
    found = await changes(signed_in, now - DAY)
    assert [(row["kind"], row["stream"]["id"]) for row in found] == [("service_new", later)]


async def test_hosts_out_of_reach_and_back(signed_in: AsyncClient, seed: Seed) -> None:
    now = seed.now_ms
    since = now - DAY
    far = await seed.source("store-1", unreachable_since_ms=now - 2 * H, last_error="Gone.")
    lost = await seed.observation(far, None, "unreachable", status="open", hard_rule=True)
    await event(seed, lost, now - 100 * MIN, "created")
    await seed.insert(schema.outages, source_id=far, start_ms=now - 2 * H)
    flaky = await seed.source("edge-1")
    await seed.insert(schema.outages, source_id=flaky, start_ms=now - 5 * H, end_ms=now - 4 * H)
    # Out of reach before the owner looked, and back since.
    await seed.insert(schema.outages, source_id=flaky, start_ms=since - H, end_ms=now - 9 * H)
    await seed.insert(schema.outages, source_id=flaky, start_ms=since - 9 * H, end_ms=since - 8 * H)
    off = await seed.source("off-1", enabled=False)
    await seed.insert(schema.outages, source_id=off, start_ms=now - H)

    found = await changes(signed_in, since)
    # The host's own issue is told by the host's row, not again as an issue.
    assert [(row["kind"], row["at_ms"], row["source"]["name"]) for row in found] == [
        ("host_unreachable", now - 2 * H, "store-1"),
        ("host_back", now - 4 * H, "edge-1"),
        ("host_unreachable", now - 5 * H, "edge-1"),
        ("host_back", now - 9 * H, "edge-1"),
    ]
    down, back, _, earlier = found
    assert (down["issue_id"], down["stream"], down["since_ms"]) == (lost, None, None)
    assert (back["issue_id"], back["since_ms"]) == (None, now - 5 * H)
    assert earlier["since_ms"] == since - H


async def test_a_page_is_the_fifty_newest_and_says_when_there_are_more(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    host = await seed.source()
    app = await seed.stream(host, "app", first_seen_ms=now - 9 * DAY)
    for n in range(40):
        issue_id = await seed.issue(host, app, f"ERROR {n}", **QUIET)
        await event(seed, issue_id, now - (n + 1) * MIN, "created")
    for n in range(11):
        await seed.stream(host, f"job-{n}", first_seen_ms=now - H - n * MIN)
    body = await read(signed_in, now - DAY)
    assert (len(body["changes"]), body["more"]) == (50, True)
    assert [row["at_ms"] for row in body["changes"]] == sorted(
        (row["at_ms"] for row in body["changes"]), reverse=True
    )
    # The oldest is the one left out.
    assert body["changes"][-1]["stream"]["name"] == "job-9"
    assert (await read(signed_in, now - 30 * MIN))["more"] is False


@pytest.mark.parametrize("since", [None, "", "yesterday", "-1", "1.5"])
async def test_a_time_is_required(signed_in: AsyncClient, since: str | None) -> None:
    r = await signed_in.get(CHANGES, params={} if since is None else {"since_ms": since})
    assert (r.status_code, r.json()) == (422, {"detail": SINCE_PROBLEM})


async def test_the_time_is_at_most_eight_days_back_and_never_ahead(
    signed_in: AsyncClient, seed: Seed
) -> None:
    now = seed.now_ms
    assert (await signed_in.get(CHANGES, params={"since_ms": now - 8 * DAY})).status_code == 200
    for wrong in (now - 8 * DAY - 1, now + 1):
        r = await signed_in.get(CHANGES, params={"since_ms": wrong})
        assert (r.status_code, r.json()) == (422, {"detail": SINCE_PROBLEM})


async def test_the_changes_need_a_session(client: AsyncClient) -> None:
    assert (await client.get(CHANGES, params={"since_ms": 1})).status_code == 401
