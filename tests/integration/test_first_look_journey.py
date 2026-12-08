"""The first look, through the pass and the app: a new hub reads a host for the first time, sends
nothing but the one message telling what was already wrong, and from the next pass on alerts on
what begins."""

import time
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, sign_in
from fakes.docker import FakeContainer, FakeDocker
from panoptes.db import schema
from panoptes.notify.message import Message
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.notify import Assignment, add_channel

MIN = 60_000
H = 60 * MIN


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so this test runs a
    # little behind it, from the start of an hour so that every line falls in one.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


def stamp(container: FakeContainer, at_ms: int, text: str) -> None:
    container.lines.append((at_ms * 1_000_000, False, text.encode()))


async def alerts(engine: AsyncEngine) -> list[Any]:
    n = schema.notifications.c
    async with engine.connect() as conn:
        return list(
            await conn.execute(
                sa.select(schema.notifications).where(n.kind == "alert").order_by(n.id)
            )
        )


async def test_a_new_hub_tells_what_was_already_wrong_once_then_alerts_on_what_begins(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
) -> None:
    fake, source = docker
    db = fake.add(FakeContainer(id="01" * 32, name="db"))
    web = fake.add(FakeContainer(id="02" * 32, name="web"))
    # What the host had logged before Panoptes watched it.
    for minutes in (90, 60, 30):
        stamp(db, clock.now_ms - minutes * MIN, "ERROR disk almost full on /var/lib/db")
        stamp(web, clock.now_ms - minutes * MIN, "INFO web served a request")
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, clock.now_ms)
        # A first look waits for a channel that takes alerts.
        await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(True, False, False),
            url="json://hooks.example.test/alerts",
            now_ms=clock.now_ms,
        )
    assert (await sign_in(client, account)).status_code == 200

    # 1. The first read: what it finds is the baseline, and nothing is alerted. No model is set
    #    up, so it waits unjudged, and the first look waits for it.
    first = await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    assert first.errors == ()
    issues = (await client.get("/api/issues", params={"status": "all"})).json()["issues"]
    [disk] = issues
    detail = (await client.get(f"/api/issues/{disk['id']}")).json()
    assert detail["baseline"] is True and detail["source_first_read_ms"] is None
    assert await alerts(engine) == []

    # 2. The next pass ends the first read; an hour on, the first look is made with what is
    #    still being judged, and only once.
    clock.advance(5 * MIN)
    await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    activity = [a["text"] for a in (await client.get("/api/dashboard")).json()["activity"]]
    assert "Panoptes started watching docker · local" in activity
    assert await alerts(engine) == []
    for _ in range(2):
        clock.advance(60 * MIN)
        stamp(db, clock.now_ms - MIN, "ERROR disk almost full on /var/lib/db")
        await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    [look] = await alerts(engine)
    assert look.title == "What Panoptes found when it started watching local"
    assert look.source_id == source_id
    sections = [s.text for s in Message.from_json(look.message).sections]
    assert sections == [
        "Nothing that was already there needs you now.",
        "1 is still being judged, and will be in the digest.",
    ]

    # 3. A container that starts crashing after Panoptes began watching alerts as usual.
    crasher = fake.add(FakeContainer(id="03" * 32, name="crasher"))
    for _ in range(2):
        clock.advance(5 * MIN)
        crasher.restart_count += 3
        for _ in range(3):
            clock.advance(1_000)
            stamp(crasher, clock.now_ms, "ERROR cannot open /data/app.db: permission denied")
        await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    told = await alerts(engine)
    assert len(told) == 2 and "crasher" in told[1].title
    loop = next(
        i
        for i in (await client.get("/api/issues", params={"status": "all"})).json()["issues"]
        if i["hard_rule"]
    )
    assert (await client.get(f"/api/issues/{loop['id']}")).json()["baseline"] is False
