"""What the owner says fixed an issue: with which resolution it is kept, and when it is told."""

import time
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine
from test_issue_actions_api import Watched, act, only_issue

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.docker import FakeDocker
from panoptes.db import schema
from panoptes.sources.docker import DockerSource
from seed import MIN, Seed


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped a day past the wall clock.
    return Clock(time.time_ns() // 1_000_000)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def issue(seed: Seed) -> int:
    source = await seed.source()
    return await seed.issue(source, await seed.stream(source, "app"), "ERROR x")


async def say(client: AsyncClient, issue: int, text: Any) -> Response:
    return await client.put(
        f"/api/issues/{issue}/fix", json={"text": text}, headers=await csrf_headers(client)
    )


async def told(client: AsyncClient, issue: int) -> dict[str, Any]:
    r = await client.get(f"/api/issues/{issue}")
    assert r.status_code == 200, r.text
    body = r.json()
    return {name: body[name] for name in ("fix", "can_say_fix", "last_fix")}


NOTHING = {"fix": None, "can_say_fix": False, "last_fix": None}


async def test_a_fix_is_kept_replaced_and_removed(
    signed_in: AsyncClient, issue: int, clock: Clock
) -> None:
    assert await told(signed_in, issue) == NOTHING
    await act(signed_in, issue, "resolve")
    resolved_ms = clock.now_ms
    assert await told(signed_in, issue) == NOTHING | {"can_say_fix": True}
    clock.advance(MIN)
    r = await say(signed_in, issue, "  Replaced \n the disk. ")
    assert (r.status_code, r.json()["id"]) == (200, issue)
    kept = {
        "resolved_ms": resolved_ms,
        "at_ms": clock.now_ms,
        "text": "Replaced the disk.",
        "returned_ms": None,
    }
    assert (await told(signed_in, issue))["fix"] == kept
    await say(signed_in, issue, "Replaced the cable.")
    assert (await told(signed_in, issue))["fix"] == kept | {"text": "Replaced the cable."}
    r = await signed_in.delete(f"/api/issues/{issue}/fix", headers=await csrf_headers(signed_in))
    assert r.status_code == 200
    assert await told(signed_in, issue) == NOTHING | {"can_say_fix": True}


@pytest.mark.parametrize("text", ["", "  \n ", "x" * 301, None, 3])
async def test_a_fix_is_words_and_not_too_many(
    signed_in: AsyncClient, issue: int, text: Any
) -> None:
    await act(signed_in, issue, "resolve")
    assert (await say(signed_in, issue, text)).status_code == 422
    assert (await told(signed_in, issue))["fix"] is None


async def test_only_the_owner_s_own_resolve_has_a_fix(
    signed_in: AsyncClient, seed: Seed, issue: int
) -> None:
    assert (await say(signed_in, issue, "New disk.")).status_code == 409
    await seed.update(schema.issues, issue, status="resolved", resolved_ms=seed.now_ms)
    await seed.insert(
        schema.issue_events, issue_id=issue, at_ms=seed.now_ms, type="resolved", detail={}
    )
    r = await say(signed_in, issue, "New disk.")
    assert (r.status_code, r.json()["detail"]) == (
        409,
        "Only an issue you resolved can say what fixed it.",
    )
    assert await told(signed_in, issue) == NOTHING
    assert (await say(signed_in, 999, "New disk.")).status_code == 404


async def test_a_resolve_taken_back_hides_its_fix_and_the_next_starts_afresh(
    signed_in: AsyncClient, issue: int, clock: Clock
) -> None:
    await act(signed_in, issue, "resolve")
    await say(signed_in, issue, "New disk.")
    await act(signed_in, issue, "reopen")
    assert await told(signed_in, issue) == NOTHING
    clock.advance(MIN)
    await act(signed_in, issue, "resolve")
    assert await told(signed_in, issue) == NOTHING | {"can_say_fix": True}


async def test_a_fix_can_be_changed_once_its_resolve_s_events_are_pruned(
    signed_in: AsyncClient, seed: Seed, issue: int
) -> None:
    await act(signed_in, issue, "resolve")
    await say(signed_in, issue, "New disk.")
    async with seed.engine.begin() as conn:
        await conn.execute(sa.delete(schema.issue_events))
    assert (await say(signed_in, issue, "New cable.")).status_code == 200
    assert (await told(signed_in, issue))["fix"]["text"] == "New cable."


async def test_a_problem_that_comes_back_tells_its_last_fix_and_when_it_came_back(
    signed_in: AsyncClient,
    seed: Seed,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    host = Watched(seed.engine, clock, fake, await seed.source("local"))
    host.log("ERROR job 4 failed")
    await host.run(source)
    wanted = (await only_issue(host.engine)).id
    await act(signed_in, wanted, "resolve")
    resolved_ms = clock.now_ms
    await say(signed_in, wanted, "New disk.")

    clock.advance(3 * MIN)
    host.log("ERROR job 5 failed")
    await host.run(source)
    returned_ms = clock.now_ms
    last = {
        "resolved_ms": resolved_ms,
        "at_ms": resolved_ms,
        "text": "New disk.",
        "returned_ms": returned_ms,
        "last_time": True,
    }
    assert await told(signed_in, wanted) == NOTHING | {"last_fix": last}
    before = (await signed_in.get(f"/api/issues/{wanted}")).json()["before"]
    assert [one["fix"] for one in before["latest"]] == ["New disk."]

    # It stops by itself and comes back again: the fix still held only until the first time.
    clock.advance(MIN)
    await seed.update(schema.issues, wanted, status="resolved", resolved_ms=clock.now_ms)
    assert await told(signed_in, wanted) == NOTHING
    clock.advance(2 * MIN)
    host.log("ERROR job 6 failed")
    await host.run(source)
    assert await told(signed_in, wanted) == NOTHING | {"last_fix": last | {"last_time": False}}


async def test_a_fix_goes_with_its_issue_alone(
    signed_in: AsyncClient, seed: Seed, issue: int
) -> None:
    await act(signed_in, issue, "resolve")
    await say(signed_in, issue, "New disk.")
    async with seed.engine.begin() as conn:
        await conn.execute(sa.delete(schema.issues).where(schema.issues.c.id == issue))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(schema.fixes)) == 0


async def test_details_copied_for_an_agent_and_the_history_leave_the_fix_out(
    signed_in: AsyncClient, issue: int
) -> None:
    await act(signed_in, issue, "resolve")
    await say(signed_in, issue, "Swapped zebra cable.")
    body = (await signed_in.get(f"/api/issues/{issue}")).json()
    assert body.pop("fix")["text"] == "Swapped zebra cable."
    assert "zebra" not in str(body)
