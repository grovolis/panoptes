"""An issue's topic group, as its pane shows it: the issues of its host that share its topic, in
any case and under any tab, with those resolved since the group began, and how many are left."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import DAY, MIN, H, Seed

QUIET = {"status": "open", "severity": "digest"}


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def group(client: AsyncClient, issue_id: int) -> dict[str, Any]:
    r = await client.get(f"/api/issues/{issue_id}/group")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def a_group(seed: Seed) -> dict[str, int]:
    """Four issues of one topic on web-1, one resolved by the owner since the group began and one
    long before it, the topic on another host, and an issue of a topic of its own."""
    web = await seed.source("web-1")
    other = await seed.source("db-1")
    app = await seed.stream(web, "app")
    worker = await seed.stream(web, "worker")
    db = await seed.stream(other, "postgres")
    now = seed.now_ms
    found = {
        "retrying": await seed.issue(
            web,
            app,
            "upstream timed out, retrying",
            **QUIET,
            topic="Requests retried",
            count=31,
            first_seen_ms=now - 3 * H,
            episode_started_ms=now - 3 * H,
        ),
        # Another case of the topic, on another stream of the same host.
        "job": await seed.issue(
            web,
            worker,
            "job retried after timeout",
            **QUIET,
            topic="requests RETRIED",
            count=12,
            first_seen_ms=now - 2 * H,
            episode_started_ms=now - 2 * H,
        ),
        # Muted, so set aside: still one of the group.
        "giving_up": await seed.issue(
            web,
            app,
            "upstream timed out, giving up",
            **QUIET,
            topic="Requests retried",
            muted_until_ms=now + DAY,
        ),
        "pool": await seed.issue(
            web,
            app,
            "pool wait exceeded",
            status="resolved",
            topic="Requests retried",
            count=8,
            resolved_ms=now - H,
            first_seen_ms=now - 3 * H,
        ),
        # Resolved before the group's earliest open issue began: an earlier time, not this one.
        "old": await seed.issue(
            web,
            app,
            "pool exhausted",
            status="resolved",
            topic="Requests retried",
            resolved_ms=now - 2 * DAY,
            first_seen_ms=now - 3 * DAY,
        ),
        "elsewhere": await seed.issue(other, db, "slow page", **QUIET, topic="Requests retried"),
        "alone": await seed.issue(web, app, "disk full", **QUIET, topic="Disk full"),
        "untopiced": await seed.issue(web, app, "odd line", **QUIET, topic=""),
    }
    await seed.insert(
        schema.issue_events,
        issue_id=found["pool"],
        at_ms=now - H,
        type="resolved",
        detail={"by": "owner", "from": "open"},
    )
    return found


async def test_a_group_holds_its_hosts_issues_of_the_topic_in_any_case(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_group(seed)
    body = await group(signed_in, ids["job"])
    member_ids = [m["id"] for m in body["members"]]
    assert set(member_ids) == {ids["retrying"], ids["job"], ids["giving_up"], ids["pool"]}
    # The open ones first, the most urgent first, then the resolved, the latest first.
    assert member_ids[-1] == ids["pool"]
    assert body["topic"] == "requests RETRIED"
    assert body["source"]["name"] == "web-1"
    assert body["open"] == 3
    assert body["resolved"] == 1
    assert body["began_ms"] == seed.now_ms - 3 * H


async def test_a_member_says_when_and_by_whom_it_was_resolved(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_group(seed)
    members = {m["id"]: m for m in (await group(signed_in, ids["retrying"]))["members"]}
    assert members[ids["pool"]]["resolved_ms"] == seed.now_ms - H
    assert members[ids["pool"]]["resolved_by"] == "owner"
    assert members[ids["retrying"]]["resolved_ms"] is None
    assert members[ids["retrying"]]["resolved_by"] is None
    # Each is a row as the list shows it, with its own state.
    assert members[ids["giving_up"]]["muted"] is True
    assert members[ids["retrying"]]["title"] == "upstream timed out, retrying"


async def test_a_member_the_hub_resolved_says_so(signed_in: AsyncClient, seed: Seed) -> None:
    ids = await a_group(seed)
    await seed.insert(
        schema.issue_events,
        issue_id=ids["pool"],
        at_ms=seed.now_ms - 30 * MIN,
        type="resolved",
        detail={"from": "open"},
    )
    members = {m["id"]: m for m in (await group(signed_in, ids["retrying"]))["members"]}
    assert members[ids["pool"]]["resolved_by"] == "hub"


async def test_a_group_wholly_resolved_keeps_what_was_resolved_in_the_last_day(
    signed_in: AsyncClient, seed: Seed
) -> None:
    web = await seed.source("web-1")
    app = await seed.stream(web, "app")
    now = seed.now_ms
    first = await seed.issue(
        web, app, "a", status="resolved", topic="Retries", resolved_ms=now - 10 * MIN
    )
    second = await seed.issue(
        web, app, "b", status="resolved", topic="Retries", resolved_ms=now - 5 * H
    )
    await seed.issue(web, app, "c", status="resolved", topic="Retries", resolved_ms=now - 3 * DAY)
    body = await group(signed_in, first)
    assert [m["id"] for m in body["members"]] == [first, second]
    assert body["open"] == 0
    assert body["resolved"] == 2


@pytest.mark.parametrize("which", ["alone", "untopiced"])
async def test_an_issue_with_no_group_has_none(
    signed_in: AsyncClient, seed: Seed, which: str
) -> None:
    ids = await a_group(seed)
    r = await signed_in.get(f"/api/issues/{ids[which]}/group")
    assert r.status_code == 404
    assert r.json()["detail"] == "This issue is not one of a group."


async def test_no_such_issue_has_no_group(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/issues/999/group")
    assert r.status_code == 404
    assert r.json()["detail"] == "No such issue."


async def test_a_group_needs_a_session(client: AsyncClient, seed: Seed) -> None:
    ids = await a_group(seed)
    assert (await client.get(f"/api/issues/{ids['job']}/group")).status_code == 401


async def test_a_table_row_counts_its_groups_resolved_issues(
    signed_in: AsyncClient, seed: Seed
) -> None:
    ids = await a_group(seed)
    r = await signed_in.get("/api/issues/problems", params={"tab": "ongoing"})
    assert r.status_code == 200, r.text
    rows = {p["lead"]["id"]: p for p in r.json()["problems"]}
    lead = next(p for p in rows.values() if ids["retrying"] in p["ids"])
    assert lead["resolved"] == 1
    alone = next(p for p in rows.values() if ids["alone"] in p["ids"])
    assert alone["resolved"] == 0
