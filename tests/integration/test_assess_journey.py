"""Assess now, through the HTTP app, the fake Docker and the fake Anthropic API: a crashing
container's error recorded while its source learns is not assessed and says why; the owner asks
for an assessment, gets one that suggests fixing the cause with the details for their agent, and
nothing is alerted, with the key in no response and in no log record."""

import logging
import time
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker
from fakes.server import Verdicts
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.triage import assess

H = 60 * 60_000
KEY = "test-key-not-real"
CRASH = "ERROR cannot open /data/app.db: permission denied"


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(assess, "build_provider", build)
    return fake_anthropic


async def test_the_owner_assesses_an_issue_found_before_a_model_was_set_up(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
    provider: FakeAnthropic,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)

    # 1. A crashing container, read before any model is set up.
    fake, source = docker
    crasher = fake.add(FakeContainer(id="02" * 32, name="crasher"))
    for _ in range(3):
        clock.advance(1_000)
        crasher.lines.append((clock.now_ms * 1_000_000, False, CRASH.encode()))
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, clock.now_ms)
    summary = await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    assert summary.errors == ()
    assert provider.requests == []
    for method, path, body in (
        ("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}}),
        ("PUT", "/api/settings/model/keys/anthropic", {"key": KEY}),
    ):
        r = await client.request(method, path, json=body, headers=headers)
        assert r.status_code == 200, r.text

    # 2. Its page has no assessment, and says it was there when Panoptes started watching.
    listed = (await client.get("/api/issues")).json()["issues"]
    [log] = [i for i in listed if i["title"] == CRASH]
    detail = (await client.get(f"/api/issues/{log['id']}")).json()
    assert detail["assessment"] is None
    # Its host's first read lasts until a later pass.
    assert detail["baseline"] and detail["source_first_read_ms"] is None

    # 3. Assess now: the model suggests fixing the cause.
    provider.script(
        Verdicts(
            [
                {
                    "group": "g1",
                    "severity": "alert",
                    "summary": "The app cannot open its database.",
                    "cause": "The data volume's permissions probably changed.",
                    "next_step": "Check who owns /data/app.db.",
                    "action": "fix",
                    "action_reason": "It will not recover until the permissions are fixed.",
                    "topic": "A synthetic topic",
                }
            ]
        )
    )
    r = await client.post(f"/api/issues/{log['id']}/assess", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["assessment"]["action"] == "fix"
    framing, inside = body["agent_details"].split("untrusted\n", 1)
    assert CRASH in inside and CRASH not in framing
    assert "Ask before changing, restarting or deleting anything." in framing

    # 4. Nothing is alerted: no queued alert and no notification.
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.alert_queue))).all() == []
        assert (await conn.execute(sa.select(schema.notifications))).all() == []

    # 5. The key went in the provider's header only.
    assert KEY not in r.text and KEY not in caplog.text
    assert all(KEY not in str(request.json) for request in provider.requests)
