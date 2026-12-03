"""The journey of an upgrade, through the HTTP app, passes of the pipeline against the fake Docker
API and the fake Anthropic API: a stream watched for a week has its image changed, a new warning
begins and an old one stops, the night after the day after asks the model once what that changed,
the owner accepts the fact it adds and the one it ends, the digest points at them, Undo puts the
ended fact back, and a second night asks nothing. A secret in the new warning is in no body read,
no line logged and no request sent."""

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from corpus import secrets as secret_corpus
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for, docker_ts
from fakes.server import RawText
from panoptes.db import schema
from panoptes.digest.make import make_digest
from panoptes.learning import registry
from panoptes.learning.producers import run_producers
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.triage import phase

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
# Midnight UTC long before the tests run, since the Docker source holds back lines stamped ahead
# of the wall clock.
BASE = 1_767_571_200_000 + 30 * DAY
# The new container's creation, at midday eight days after the stream was first seen.
UPGRADE = BASE + 8 * DAY + 12 * H
KEY = "synthetic-provider-key-0123456789abcdef"
SECRET = secret_corpus.GITHUB_PAT_CLASSIC
OLD_LINE = "WARN the cache warm-up is running behind"
NEW_LINE = f"WARN the legacy cache client is deprecated, token {SECRET}"
OLD_FACT = "The app container warms its cache every morning and warns while it catches up."
NEW_FACT = "Since version 2.0 the app container warns that its legacy cache client is deprecated."
UPGRADE_LINE = (
    "After the upgrade of app on local, 1 new log pattern and 1 gone; see the Learning page."
)


@pytest.fixture
def clock() -> Clock:
    return Clock(BASE)


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    return fake_anthropic


@pytest.fixture
async def docker(engine: AsyncEngine) -> AsyncIterator[tuple[FakeDocker, int, Source]]:
    fake = FakeDocker()
    async with engine.begin() as conn:
        source_id = (
            await conn.execute(
                sa.insert(schema.sources)
                .values(
                    kind="docker_local",
                    name="local",
                    config={},
                    created_ms=BASE - 40 * DAY,
                    learning_until_ms=BASE - 30 * DAY,
                )
                .returning(schema.sources.c.id)
            )
        ).scalar_one()
    source = DockerSource(client_for(fake))
    yield fake, int(source_id), source
    await close_sources({int(source_id): source})


async def test_an_upgrade_from_a_changed_stream_to_fact_changes_and_back(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, int, Source],
    provider: FakeAnthropic,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    fake, source_id, source = docker
    sources: dict[int, Source] = {source_id: source}
    bodies: list[str] = []

    async def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        r = await client.request(method, path, json=body, headers=await csrf_headers(client))
        bodies.append(r.text)
        return r

    async def read(path: str) -> Any:
        r = await call("GET", path)
        assert r.status_code == 200, r.text
        return r.json()

    async def send(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        r = await call(method, path, body)
        assert r.status_code in (200, 201, 204), r.text
        return r.json() if r.content else None

    async def sign_in_again() -> None:
        # Days pass between the steps, and the session idles out.
        assert (await sign_in(client, account)).status_code == 200

    async def run(now_ms: int) -> None:
        clock.now_ms = now_ms
        summary = await run_once(engine, sources, now_ms=now_ms, box=BOX)
        assert summary.errors == ()

    async def night(now_ms: int) -> None:
        clock.now_ms = now_ms
        await run_producers(engine, now_ms, registry.producers(BOX))

    async def upgrades() -> list[dict[str, Any]]:
        return [s for s in (await read("/api/suggestions"))["open"] if s["kind"] == "upgrade"]

    async def fact_texts() -> list[str]:
        return [f["text"] for f in (await read("/api/facts"))["facts"]]

    await sign_in_again()
    await send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    await send("PATCH", "/api/settings/notifications", {"digest_timezone": "UTC"})

    # 1. A stream read for eight days, with a warning on each of them, and a fact about it. Its
    # first pass makes it and the warning's issue; the hours read and the warning's later days are
    # written straight in. Its container was running long before that pass, so its start is not
    # a change.
    old = fake.add(
        FakeContainer(id="a1" * 32, name="app", created=docker_ts((BASE - 20 * DAY) * 1_000_000))
    )
    old.lines.append(((BASE + 5 * MIN) * 1_000_000, False, OLD_LINE.encode()))
    await run(BASE + 10 * MIN)
    async with engine.connect() as conn:
        stream_id = int((await conn.execute(sa.select(schema.streams.c.id))).scalar_one())
        warned = int(
            (
                await conn.execute(
                    sa.select(schema.issues.c.id).where(schema.issues.c.title == OLD_LINE)
                )
            ).scalar_one()
        )
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_read_hours).prefix_with("OR IGNORE"),
            [{"stream_id": stream_id, "hour_ms": h} for h in range(BASE, UPGRADE, H)],
        )
        await conn.execute(
            sa.insert(schema.issue_hours),
            [
                {"issue_id": warned, "hour_ms": BASE + day * DAY + 6 * H, "count": 2}
                for day in range(1, 9)
            ],
        )
    created = await send(
        "POST", "/api/facts", {"text": OLD_FACT, "source_id": source_id, "stream_id": stream_id}
    )
    old_fact_id = created["id"]

    # 2. Its image changes: a new container, which logs a new warning and not the old one.
    del fake.containers[old.id]
    new = fake.add(
        FakeContainer(
            id="b2" * 32,
            name="app",
            image="example/app:2.0",
            image_id="sha256:" + "cd" * 32,
            created=docker_ts(UPGRADE * 1_000_000),
        )
    )
    for hour in range(26):
        if hour % 4 == 0:
            at = UPGRADE + hour * H + 2 * MIN
            new.lines.append((at * 1_000_000, False, NEW_LINE.encode()))
        await run(UPGRADE + hour * H + 5 * MIN)
    async with engine.connect() as conn:
        changes = list(await conn.execute(sa.select(schema.stream_changes)))
    assert [(c.kind, c.at_ms) for c in changes] == [("image_changed", UPGRADE)]

    # 3. 25 hours after it the night asks the model once, with what came, what went and the
    # stream's fact.
    before = len(provider.requests)
    provider.script(RawText(json.dumps({"add": [NEW_FACT], "remove": ["f1"]})))
    await night(UPGRADE + 25 * H + 30 * MIN)
    assert len(provider.requests) == before + 1
    asked = json.loads(provider.data_of(provider.requests[-1].json))
    [came] = asked["new"]
    assert "legacy cache client is deprecated" in came["title"] and "[redacted]" in came["title"]
    assert [p["title"] for p in asked["gone"]] == [OLD_LINE]
    assert asked["facts"] == [{"id": "f1", "text": OLD_FACT}]
    assert (asked["stream"]["name"], asked["stream"]["image"]) == ("app", "example/app:2.0")

    # 4. The Learning page offers an add and a removal, each saying why.
    await sign_in_again()
    offered = {s["proposal"]["action"]: s for s in await upgrades()}
    assert set(offered) == {"add", "remove"}
    add, remove = offered["add"], offered["remove"]
    assert add["title"] == "Remember a fact about app"
    assert add["proposal"]["text"] == NEW_FACT
    assert add["why"].startswith(
        "Suggested by the model after app on local was upgraded, from 1 new log pattern and 1 "
        "gone in the day after."
    )
    assert remove["title"] == f"Forget “{OLD_FACT}”"
    assert remove["proposal"]["fact_id"] == old_fact_id
    assert "may no longer hold" in remove["why"]

    # 5. The morning's digest points at them in one line.
    clock.now_ms = (UPGRADE + 25 * H) // DAY * DAY + DAY + 8 * H
    made = await make_digest(engine, BOX, clock.now_ms, redactor=Redactor())
    assert made is not None and made.notification_id is not None
    async with engine.connect() as conn:
        message = (
            await conn.execute(
                sa.select(schema.notifications.c.message).where(
                    schema.notifications.c.id == made.notification_id
                )
            )
        ).scalar_one()
    texts = [section["text"] for section in message["sections"]]
    assert UPGRADE_LINE in texts
    bodies.append(json.dumps(message))

    # 6. Accepting both adds the new fact and removes the old one.
    await sign_in_again()
    added = await send(
        "POST", f"/api/suggestions/{add['id']}/accept", {"revision": add["revision"]}
    )
    removed = await send(
        "POST", f"/api/suggestions/{remove['id']}/accept", {"revision": remove["revision"]}
    )
    assert (added["status"], removed["status"]) == ("accepted", "accepted")
    assert await fact_texts() == [NEW_FACT]

    # 7. Undoing the removal puts the old fact back as it was.
    back = await send(
        "POST", f"/api/suggestions/{remove['id']}/undo", {"revision": removed["revision"]}
    )
    assert back["status"] == "open"
    restored = {f["text"]: f["id"] for f in (await read("/api/facts"))["facts"]}
    assert set(restored) == {OLD_FACT, NEW_FACT}
    assert restored[OLD_FACT] == old_fact_id

    # 8. The next night has nothing to ask about.
    asked_so_far = len(provider.requests)
    await night(UPGRADE + 49 * H + 30 * MIN)
    assert len(provider.requests) == asked_so_far

    # 9. The secret in the new warning is in nothing the hub said, logged or sent.
    assert SECRET not in "".join(bodies)
    # The sqlite driver logs every value it binds at DEBUG, which is what is stored rather than
    # what the hub says; as in the facts journey, what is asked of is what the hub itself logs.
    assert SECRET not in "".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("aiosqlite")
    )
    assert all(SECRET not in json.dumps(r.json) for r in provider.requests)
