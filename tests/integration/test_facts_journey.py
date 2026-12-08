"""The journey of a fact, through the HTTP app, the fake Docker API and the fake Anthropic API: the
owner resolves an issue and says why, the night offers a fact from the reason, accepting it puts it
in the next request, editing it makes it the owner's and takes its Undo away, and after two months
in which no request needed it the night offers to forget it, which accepting does and Undo undoes.
A secret planted in the reason is in no body read, no line logged and no request sent."""

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from corpus import secrets as secret_corpus
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker
from fakes.server import RawText, Verdicts
from panoptes.learning import registry
from panoptes.learning.decisions import UNDO_CHANGED
from panoptes.learning.producers import run_producers
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.runner import run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.triage import phase
from seed import watched

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
KEY = "synthetic-provider-key-0123456789abcdef"
SECRET = secret_corpus.GITHUB_PAT_CLASSIC
FIRST = "ERROR the backup could not reach the share"
SECOND = "ERROR the backup ran out of room on the share"
REASON = f"Backups run nightly at 02:00, and the deploy token {SECRET} was rotated after it."
FACT = "Backups run nightly at 02:00 and may log errors until 02:30."
EDITED = "Backups run nightly at 03:00 and may log errors until 03:30."


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the journey starts
    # far enough behind it, at the start of an hour, for its two months to be over before now.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H - 66 * DAY)


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    return fake_anthropic


@pytest.fixture
async def source_id(engine: AsyncEngine, clock: Clock) -> int:
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        return await watched(
            conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms
        )


@pytest.fixture
async def host(docker: tuple[FakeDocker, DockerSource]) -> AsyncIterator[FakeContainer]:
    fake, _ = docker
    yield fake.add(FakeContainer(id="a1" * 32, name="backup"))


def verdict(severity: str = "digest") -> dict[str, str]:
    return {
        "group": "g1",
        "severity": severity,
        "summary": "A synthetic problem.",
        "cause": "A synthetic cause.",
        "next_step": "A synthetic next step.",
        "action": "none",
        "action_reason": "A synthetic reason.",
        "topic": "Backups failing",
    }


async def test_a_fact_from_a_reason_to_the_request_and_to_being_forgotten(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
    host: FakeContainer,
    source_id: int,
    provider: FakeAnthropic,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    _, source = docker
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
        # Hours and days pass between the steps, and the session idles out.
        assert (await sign_in(client, account)).status_code == 200

    async def pass_over(line: str) -> None:
        clock.advance(1_000)
        host.lines.append((clock.now_ms * 1_000_000, False, line.encode()))
        summary = await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
        assert summary.errors == ()

    async def night(day: int) -> None:
        # The step is due at 03:30; the clock's days are counted from its start of an hour.
        clock.now_ms = (start // DAY + day) * DAY + 3 * H + 30 * MIN
        await run_producers(engine, clock.now_ms, registry.producers(BOX))

    async def open_of(kind: str) -> list[dict[str, Any]]:
        return [s for s in (await read("/api/suggestions"))["open"] if s["kind"] == kind]

    start = clock.now_ms
    await sign_in_again()
    await send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})

    # 1. A problem is triaged, and the owner resolves it, saying why.
    provider.script(Verdicts([verdict()]))
    await pass_over(FIRST)
    [triaged] = provider.requests
    assert "facts" not in json.loads(provider.data_of(triaged.json))
    issue_id = next(
        i["id"] for i in (await read("/api/issues?status=all"))["issues"] if i["title"] == FIRST
    )
    await send("POST", f"/api/issues/{issue_id}/resolve", {"reason": REASON})

    # 2. The night asks the model what the reason says about the setup, and offers one fact.
    provider.script(RawText(json.dumps({"facts": [{"text": FACT, "stream": "s1"}]})))
    await night(1)
    asked = json.loads(provider.data_of(provider.requests[-1].json))
    assert [r["stream"] for r in asked["reasons"]] == ["s1"]
    assert SECRET not in json.dumps(provider.requests[-1].json) and "[redacted]" in json.dumps(
        asked["reasons"]
    )
    await sign_in_again()
    [offered] = await open_of("fact")
    assert offered["title"].startswith("Remember a fact about backup")
    assert "reason" in offered["why"]
    assert offered["proposal"]["text"] == FACT
    assert (await read("/api/facts"))["facts"] == []

    # 3. Accepting it makes it a fact, and says it came from a suggestion.
    accepted = await send(
        "POST", f"/api/suggestions/{offered['id']}/accept", {"revision": offered["revision"]}
    )
    assert accepted["status"] == "accepted"
    [fact] = (await read("/api/facts"))["facts"]
    assert (fact["text"], fact["origin"], fact["scope"]) == (FACT, "suggestion", "stream")
    assert fact["last_used_ms"] is None

    # 4. The next problem on its stream is sent with it, and that is the use that is counted.
    clock.now_ms = (start // DAY + 1) * DAY + 4 * H
    provider.script(Verdicts([verdict()]))
    before = len(provider.requests)
    await pass_over(SECOND)
    assert len(provider.requests) == before + 1
    assert json.loads(provider.data_of(provider.requests[-1].json))["facts"] == [FACT]
    [fact] = (await read("/api/facts"))["facts"]
    assert fact["last_used_ms"] is not None and fact["last_used_ms"] >= clock.now_ms - 5 * MIN

    # 5. Editing it makes it the owner's, and the suggestion's Undo then leaves it alone.
    await send("PUT", f"/api/facts/{fact['id']}", {"text": EDITED})
    [edited] = (await read("/api/facts"))["facts"]
    assert (edited["id"], edited["text"], edited["origin"]) == (fact["id"], EDITED, "owner")
    refused = await call(
        "POST", f"/api/suggestions/{offered['id']}/undo", {"revision": accepted["revision"]}
    )
    assert (refused.status_code, refused.json()["detail"]) == (409, UNDO_CHANGED)
    assert [f["text"] for f in (await read("/api/facts"))["facts"]] == [EDITED]

    # 6. Two months in which a model was set up and no request needed it, and the night offers to
    # forget it. The marker the offer rests on needs every night in between to have found a model.
    requests = len(provider.requests)
    for day in range(2, 63):
        await night(day)
        if day == 59:
            await sign_in_again()
            assert await open_of("stale_fact") == []
    await sign_in_again()
    assert len(provider.requests) == requests
    [stale] = await open_of("stale_fact")
    assert stale["proposal"] == {
        "delete_facts": [fact["id"]],
        "texts": {str(fact["id"]): EDITED},
    }
    gone = await send(
        "POST", f"/api/suggestions/{stale['id']}/accept", {"revision": stale["revision"]}
    )
    assert (await read("/api/facts"))["facts"] == []
    back = await send(
        "POST", f"/api/suggestions/{stale['id']}/undo", {"revision": gone["revision"]}
    )
    assert back["status"] == "open"
    [restored] = (await read("/api/facts"))["facts"]
    assert (restored["id"], restored["text"]) == (fact["id"], EDITED)

    # 7. The secret in the reason is in nothing the hub said, logged or sent.
    assert SECRET not in "".join(bodies)
    # The sqlite driver logs every value it binds at DEBUG, the owner's reason as typed among them,
    # since the reason is kept as the owner gave it on the issue; what the hub itself logs is
    # what is asked of.
    assert SECRET not in "".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("aiosqlite")
    )
    assert all(SECRET not in json.dumps(r.json) for r in provider.requests)
