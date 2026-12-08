"""Milestone 2's "done when", through the HTTP app alone: on a host with running containers the
dashboard shows every stream with a heartbeat and the funnel, and a crashing container is one
issue (with the restart loop it causes) that later passes count without adding to."""

import time
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, sign_in
from fakes.docker import FakeContainer, FakeDocker
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from seed import watched

MIN = 60_000
H = 60 * MIN
RUNNING = ("web", "db", "cache")
CRASHER = "crasher"


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so this test runs a
    # little behind it, from the start of an hour so that every line falls in one.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


def stamp(container: FakeContainer, at_ms: int, text: str) -> None:
    container.lines.append((at_ms * 1_000_000, False, text.encode()))


async def test_watching_a_host_with_a_crashing_container(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    containers = {
        name: fake.add(FakeContainer(id=f"{n:02x}" * 32, name=name))
        for n, name in enumerate((*RUNNING, CRASHER), start=1)
    }
    crasher = containers[CRASHER]
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        source_id = await watched(
            conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms
        )

    async def crash() -> None:
        # Each start logs one line and exits, and Docker starts it again.
        crasher.restart_count += 3
        for _ in range(3):
            clock.advance(1_000)
            stamp(crasher, clock.now_ms, "ERROR cannot open /data/app.db: permission denied")

    async def chatter() -> None:
        for name in RUNNING:
            clock.advance(1_000)
            stamp(containers[name], clock.now_ms, f"INFO {name} served a request")

    async def run() -> None:
        await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)

    async def dashboard() -> dict[str, Any]:
        r = await client.get("/api/dashboard")
        assert r.status_code == 200
        body: dict[str, Any] = r.json()
        return body

    async def issues() -> list[dict[str, Any]]:
        r = await client.get("/api/issues", params={"status": "all"})
        assert r.status_code == 200
        found: list[dict[str, Any]] = r.json()["issues"]
        return found

    assert (await sign_in(client, account)).status_code == 200
    assert (await dashboard())["verdict"]["state"] == "reading"

    for _ in range(2):
        await chatter()
        await crash()
        await run()
        clock.advance(5 * MIN)

    body = await dashboard()
    [src] = body["sources"]
    assert src["state"] == "attention"
    streams = {s["name"]: s for s in src["streams"]}
    assert set(streams) == {*RUNNING, CRASHER}
    for stream in streams.values():
        assert stream["events_per_hour"] >= 2
        assert stream["last_event_ms"] is not None
    assert {streams[name]["state"] for name in RUNNING} == {"reading"}
    assert streams[CRASHER]["state"] == "attention"

    pipeline = body["pipeline"]
    assert pipeline["runs"] == 2
    assert pipeline["events_read"] == 2 * (len(RUNNING) + 3)
    assert pipeline["candidates"] == 6
    assert pipeline["new_issues"] == 2
    assert body["kpis"]["streams_watched"] == 4 and body["kpis"]["open_issues"] == 2

    found = await issues()
    logs = [i for i in found if i["kind"] == "log"]
    observations = [i for i in found if i["kind"] == "observation"]
    [log] = logs
    [loop] = observations
    assert log["stream"]["name"] == CRASHER and log["count"] == 6
    assert loop["stream"]["name"] == CRASHER and loop["hard_rule"] is True
    assert loop["title"] == "The container keeps restarting"
    assert body["verdict"]["state"] == "attention"
    assert {n["issue_id"] for n in body["needs"]} == {log["id"], loop["id"]}
    assert body["needs"][0]["reason"] == "hard_rule"

    await chatter()
    await crash()
    await run()
    after = await issues()
    assert len(after) == len(found)
    assert [i["count"] for i in after if i["kind"] == "log"] == [9]
    detail = (await client.get(f"/api/issues/{log['id']}")).json()
    assert sum(h["count"] for h in detail["hours"]) == 9
    assert [e["type"] for e in detail["events"]] == ["created"]
