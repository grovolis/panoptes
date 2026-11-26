"""Milestone 3b's "done when", through the HTTP app, the fake Docker and the fake Anthropic API:
the owner chooses the model and stores its key on the settings routes, a pass triages a crashing
container's error, and the issue, the dashboard, the spend and the diagnostics all show what the
model said and what it cost, with the key in no body and in no request but its header."""

import json
import time
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker
from fakes.server import Verdicts, WithUsage
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.triage import phase

H = 60 * 60_000
KEY = "test-key-not-real"
CRASH = "ERROR cannot open /data/app.db: permission denied"
SUMMARY = "The app cannot open its database."


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so this test runs a
    # little behind it, from the start of an hour so that every line falls in one.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    return fake_anthropic


async def test_owner_sets_up_the_model_and_reads_a_verdict(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
    provider: FakeAnthropic,
) -> None:
    bodies: list[str] = []

    async def read(path: str) -> dict[str, Any]:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        found: dict[str, Any] = r.json()
        return found

    async def send(method: str, path: str, body: dict[str, Any]) -> Response:
        r = await client.request(method, path, json=body, headers=await csrf_headers(client))
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        return r

    # 1. Signed in, over a Docker host with a crashing container, learning skipped.
    assert (await sign_in(client, account)).status_code == 200
    fake, source = docker
    crasher = fake.add(FakeContainer(id="01" * 32, name="crasher"))
    for _ in range(3):
        clock.advance(1_000)
        crasher.lines.append((clock.now_ms * 1_000_000, False, CRASH.encode()))
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, clock.now_ms, clock.now_ms)

    # 2. The settings page's two calls: the preset, then its key.
    await send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    assert (await read("/api/settings/model"))["triage"]["key_set"] is True

    # 3. The model calls the error an alert, and reports what the call used.
    group = {
        "group": "g1",
        "severity": "alert",
        "summary": SUMMARY,
        "cause": "A synthetic cause.",
        "next_step": "A synthetic next step.",
        "action": "none",
        "action_reason": "A synthetic reason.",
        "topic": "A synthetic topic",
    }
    provider.script(WithUsage(Verdicts([group]), {"input_tokens": 12_000, "output_tokens": 500}))
    summary = await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    assert summary.errors == () and len(provider.requests) == 1

    # 4. The issue carries the verdict and says who gave it.
    alerts = (await read("/api/issues?severity=alert"))["issues"]
    [log] = [i for i in alerts if i["title"] == CRASH]
    assert log["severity"] == "alert"
    detail = await read(f"/api/issues/{log['id']}")
    assessment = detail["assessment"]
    assert (assessment["by"], assessment["summary"]) == ("model", SUMMARY)
    assert assessment["model"] == "claude-haiku-5-5"

    # 5. On the dashboard it is urgent, the funnel shows the triage and the model is on.
    board = await read("/api/dashboard")
    [need] = [n for n in board["needs"] if n["issue_id"] == log["id"]]
    assert need["reason"] == "urgent"
    assert board["pipeline"]["triaged"] >= 1 and board["model"]["state"] == "on"

    # 6. Pinned to the digest, it is no longer urgent.
    pinned = await send("POST", f"/api/issues/{log['id']}/pin", {"pin": "digest"})
    assert pinned.json()["severity"] == "digest"
    board = await read("/api/dashboard")
    assert "urgent" not in [n["reason"] for n in board["needs"] if n["issue_id"] == log["id"]]

    # 7. The month's spend, and the run that made it.
    spend = await read("/api/settings/spend")
    assert spend["tokens"] > 0 and spend["spent_usd"] != "0.000000"
    [newest, *_] = (await read("/api/diagnostics"))["runs"]
    assert newest["triaged"] >= 1
    assert Decimal(newest["cost_usd"]) == Decimal(spend["spent_usd"])

    # 8. The key travelled in the header and nowhere else.
    assert [r.headers["x-api-key"] for r in provider.requests] == [KEY]
    assert all(KEY not in body for body in bodies)
    sent = provider.requests + provider.tidy_requests
    assert all(r.headers["x-api-key"] == KEY for r in provider.tidy_requests)
    assert all(KEY not in json.dumps(r.json) for r in sent)
