"""The needs count and the hub's run timing on their own, which the sidebar reads on every page."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from seed import MIN, H, Seed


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
        "things": dashboard["verdict"]["things"],
    }
    assert (attention["needs"], attention["things"]) == (2, 2)


async def test_attention_on_an_empty_hub(signed_in: AsyncClient) -> None:
    attention = (await signed_in.get("/api/attention")).json()
    assert (attention["needs"], attention["last_run_ms"], attention["next_run_ms"]) == (
        0,
        None,
        None,
    )
    assert attention["things"] == 0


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


async def things(client: AsyncClient) -> tuple[int, int]:
    attention = (await client.get("/api/attention")).json()
    verdict = (await client.get("/api/dashboard")).json()["verdict"]
    assert (attention["needs"], attention["things"]) == (verdict["needs"], verdict["things"])
    return attention["needs"], attention["things"]


async def test_the_needs_of_one_problem_are_one_thing(signed_in: AsyncClient, seed: Seed) -> None:
    db = await seed.source("db-1")
    web = await seed.source("web-1")
    pg = await seed.stream(db, "postgres")
    app = await seed.stream(web, "app")
    need = {"status": "open", "hard_rule": True}
    await seed.issue(db, pg, "FATAL too many clients", **need, topic="Connections")
    await seed.issue(db, pg, "ERROR remaining slots reserved", **need, topic="connections")
    assert await things(signed_in) == (2, 1)
    # The same topic on another host is another problem, and so is an issue with no topic.
    await seed.issue(web, app, "ERROR pool exhausted", **need, topic="Connections")
    await seed.issue(db, pg, "ERROR disk full", **need)
    await seed.issue(db, pg, "ERROR no topic either", **need, topic="")
    assert await things(signed_in) == (5, 4)
    # What does not need the owner takes nothing with it.
    await seed.issue(db, pg, "WARNING slow", status="open", severity="digest", topic="Connections")
    assert await things(signed_in) == (5, 4)


async def test_the_needs_of_one_story_are_one_thing(signed_in: AsyncClient, seed: Seed) -> None:
    db = await seed.source("db-1")
    web = await seed.source("web-1")
    pg = await seed.stream(db, "postgres")
    app = await seed.stream(web, "app")
    began = seed.now_ms - H
    need = {"status": "open", "hard_rule": True, "onset_ms": began}
    refused = await seed.issue(db, pg, "FATAL refused", **need, topic="Connections")
    failing = await seed.issue(web, app, "ERROR requests failing", **need, topic="Errors")
    retried = await seed.issue(web, app, "ERROR jobs retried", **need)
    await seed.issue(web, app, "ERROR more failing", **need, topic="errors")
    alone = await seed.issue(web, app, "ERROR alone", **need)
    assert await things(signed_in) == (5, 4)
    story = await seed.insert(schema.stories, began_ms=began, created_ms=began)
    for member in (refused, failing, retried):
        await seed.put(
            schema.story_members,
            story_id=story,
            issue_id=member,
            onset_ms=began,
            joined_by="together",
        )
    # The story's three, with the one that shares a problem with one of them, and the one alone.
    assert await things(signed_in) == (5, 2)
    # A story shown for one issue only is no story: its other members are resolved.
    lone = await seed.insert(schema.stories, began_ms=began, created_ms=began)
    gone = await seed.issue(web, app, "ERROR gone", status="resolved", onset_ms=began)
    for member in (alone, gone):
        await seed.put(
            schema.story_members, story_id=lone, issue_id=member, onset_ms=began, joined_by="late"
        )
    assert await things(signed_in) == (5, 2)


async def test_hosts_out_of_reach_and_streams_not_read_are_each_a_thing(
    signed_in: AsyncClient, seed: Seed
) -> None:
    near = await seed.source("near")
    await seed.stream(near, "app", last_error="No such container.")
    await seed.stream(near, "worker", last_error="No such container.")
    far = await seed.source("far", unreachable_since_ms=seed.now_ms - 20 * MIN, last_error="Gone.")
    await seed.observation(far, None, "unreachable", status="open", hard_rule=True)
    await seed.source("further", unreachable_since_ms=seed.now_ms - MIN, last_error="Gone.")
    assert await things(signed_in) == (4, 4)
