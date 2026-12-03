"""The journey of an ignore rule that nothing matches any more, through the HTTP app on the
test's clock and the fake Docker API: a pass counts the matches of the rule in use, the hub's own
nightly step, ticked by its notifier, suggests deleting the one that is not, accepting deletes it
and undoing puts it back as it was, and the digest points at the suggestion while it is open."""

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.notify import FakeWebhook
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.learning import registry
from panoptes.learning.producers import Producer, run_producers
from panoptes.learning.task import Learning
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.triage.dryrun import DryRunLog

MIN = 60_000
H = 60 * MIN
DAY = 24 * H

IN_USE = "timeout talking to the cache"
UNUSED = "disk quota exceeded"
NOTE = "Noise from the nightly sync."
LINE = "1 new suggestion on the Learning page."


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the pass runs a
    # little behind it, from the start of an hour; the rules are made 40 days before that.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H - 40 * DAY)


@pytest.fixture
async def docker(
    engine: AsyncEngine, clock: Clock
) -> AsyncIterator[tuple[FakeDocker, int, Source]]:
    fake = FakeDocker()
    async with engine.begin() as conn:
        source_id = (
            await conn.execute(
                sa.insert(schema.sources)
                .values(
                    kind="docker_local",
                    name="alpha",
                    config={},
                    created_ms=clock.now_ms - 20 * DAY,
                    learning_until_ms=clock.now_ms + 30 * DAY,
                )
                .returning(schema.sources.c.id)
            )
        ).scalar_one()
    source = DockerSource(client_for(fake))
    yield fake, int(source_id), source
    await close_sources({int(source_id): source})


async def rules(engine: AsyncEngine) -> dict[int, Any]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.ignore_rules))
        return {row.id: row for row in rows}


async def test_an_unused_rule_from_a_pass_to_a_suggestion_and_back(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
    docker: tuple[FakeDocker, int, Source],
    fake_webhook: FakeWebhook,
) -> None:
    fake, source_id, source = docker
    made_at = clock.now_ms

    async def read(path: str) -> Any:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        return r.json()

    async def send(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        r = await client.request(method, path, json=body, headers=await csrf_headers(client))
        assert r.status_code in (200, 201), r.text
        return r.json() if r.content else None

    async def listed() -> dict[int, dict[str, Any]]:
        return {r["id"]: r for r in (await read("/api/ignore-rules"))["rules"]}

    # 1. Two ignore rules, made 40 days before the pass.
    assert (await sign_in(client, account)).status_code == 200
    in_use = (await send("POST", "/api/ignore-rules", {"kind": "regex", "value": IN_USE}))["id"]
    unused = (
        await send("POST", "/api/ignore-rules", {"kind": "regex", "value": UNUSED, "note": NOTE})
    )["id"]
    assert (await rules(engine))[unused].created_ms == made_at

    # 2. A pass over a log that the first rule ignores and the second never meets.
    app = fake.add(FakeContainer(id="a1" * 32, name="app"))
    sources: dict[int, Source] = {source_id: source}
    clock.now_ms = made_at + 40 * DAY
    pass_at = clock.now_ms
    await run_once(engine, sources, now_ms=pass_at - 5 * MIN, box=BOX)
    for n in range(2):
        app.lines.append(((pass_at - 4 * MIN + n) * 1_000_000, False, f"WARN {IN_USE}".encode()))
    summary = await run_once(engine, sources, now_ms=pass_at, box=BOX)
    assert summary.errors == ()
    counted = await rules(engine)
    assert (counted[in_use].matches, counted[in_use].last_matched_ms) == (2, pass_at)
    assert (counted[unused].matches, counted[unused].last_matched_ms) == (0, None)

    # 3. Sixteen days on, the hub's own notifier takes its nightly step, which is due at 03:30,
    # and its digest, due at 08:00 the same day. The rule in use last matched 16 days ago; the
    # other has never matched and is 56 days old.
    night = (pass_at // DAY + 17) * DAY + 4 * H
    clock.now_ms = night
    # The session from step 1 has long passed its idle timeout.
    assert (await sign_in(client, account)).status_code == 200
    await send("PATCH", "/api/settings/notifications", {"digest_timezone": "UTC"})
    await send(
        "POST",
        "/api/settings/notifications/channels",
        {
            "name": "Phone",
            "kind": "apprise",
            "alerts": False,
            "digest": True,
            "notices": False,
            "url": fake_webhook.url(),
        },
    )
    learned = asyncio.Event()

    async def run(engine: AsyncEngine, now_ms: int, producers: Sequence[Producer]) -> None:
        # Set however the run ends, so that a failing run fails the steps after it with its own
        # error rather than a wait that times out.
        try:
            await run_producers(engine, now_ms, producers)
        finally:
            learned.set()

    learner = Learning(engine, registry.producers(BOX), run=run)
    notifier = hub_notifier(
        engine,
        BOX,
        clock,
        DryRunLog(),
        database_path=settings.database_path,
        learn=learner.start,
    )
    assert (await read("/api/suggestions"))["open"] == []
    await notifier.tick()
    # The step only starts the suggestions, which run beside the notifier.
    await asyncio.wait_for(learned.wait(), 10)

    # 4. One suggestion, for the rule that is not in use.
    [suggestion] = (await read("/api/suggestions"))["open"]
    assert suggestion["kind"] == "stale_rule"
    assert suggestion["proposal"] == {"delete_rules": [unused]}
    assert suggestion["evidence"]["rule_id"] == unused
    assert UNUSED in suggestion["title"]
    assert set(await listed()) == {in_use, unused}
    before = (await listed())[unused]

    # 5. The digest, an all-clear that needs no model, points at it.
    clock.now_ms = night + 4 * H
    await notifier.tick()
    [posted] = fake_webhook.posts
    assert posted.body["message"].endswith(LINE)

    # 6. Accepting deletes the rule.
    done = await send(
        "POST",
        f"/api/suggestions/{suggestion['id']}/accept",
        {"revision": suggestion["revision"]},
    )
    assert done["status"] == "accepted"
    assert set(await listed()) == {in_use}

    # 7. Undoing puts it back, with the same id and note.
    undone = await send(
        "POST", f"/api/suggestions/{suggestion['id']}/undo", {"revision": done["revision"]}
    )
    assert undone["status"] == "open"
    assert (await listed())[unused] == before
    assert (await listed())[unused]["note"] == NOTE
