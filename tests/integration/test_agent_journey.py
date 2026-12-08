"""Milestone 5's "done when", over the fakes and through the HTTP app: the owner adds a Docker host,
whose snippet survives a restart of the hub, pairs it by the agent's fingerprint, and the hub, on
the test's clock, reads its containers through the agent beside the local Docker, incrementally,
turns a crashing container into its issues and shows its logs, live too. An agent whose identity
changes is unreachable until it is checked again, and keeps its issues once it is; one of another
protocol is unreachable; a revoked host is refused by its agent and leaves nothing behind. The
token is in no response but the two that hold the snippet, in no log record and in no file
unsealed, and the agent's Docker is only read."""

import logging
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.agent import ADDRESS, ServedAgent
from fakes.docker import FakeContainer, FakeDocker
from panoptes.agent import relay
from panoptes.agent.keys import fingerprint
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.agent_client import AGENT_CERT_CHANGED, AGENT_PROTOCOL, AGENT_REVOKED, hello
from panoptes.sources.base import SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret
from panoptes.store.views import source_label
from seed import watched

MIN = 60_000
H = 60 * MIN
HOSTS = "/api/sources/hosts"
NAME = "media-box"
CRASH = "ERROR cannot open /data/app.db: permission denied"
LOOP = "The container keeps restarting"
_TOKEN = re.compile(r'PANOPTES_AGENT_TOKEN: "([A-Za-z0-9_-]{43})"')
_ID = "[0-9a-f]{64}"
# The four reads the agent lets through to Docker, with only their allowed parameters.
READS = re.compile(
    r"/info"
    r"|/containers/json(\?all=[01])?"
    rf"|/containers/{_ID}/json"
    rf"|/containers/{_ID}/logs\?(?:(?:stdout|stderr|timestamps)=[01]"
    r"|since=\d{1,10}(?:\.\d{1,9})?|until=\d{1,10}(?:\.\d{1,9})?|tail=(?:\d{1,7}|all))"
    r"(?:&(?:(?:stdout|stderr|timestamps)=[01]"
    r"|since=\d{1,10}(?:\.\d{1,9})?|until=\d{1,10}(?:\.\d{1,9})?|tail=(?:\d{1,7}|all)))*"
)


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the hub runs a little
    # behind it.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


def token_in(snippet: str) -> str:
    found = _TOKEN.search(snippet)
    assert found is not None, snippet
    return found.group(1)


class Journey:
    """The owner's browser, a hub that can be restarted on the same database, and its passes on
    the test's clock."""

    def __init__(
        self,
        settings: Settings,
        engine: AsyncEngine,
        clock: Clock,
        local: DockerSource,
        local_fake: FakeDocker,
        agent: ServedAgent,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.local = local
        self.local_fake = local_fake
        self.agent = agent
        self.local_id = 0
        self.app: FastAPI | None = None
        self.client: AsyncClient | None = None
        # Every response but the two that carry the snippet, with its headers.
        self.seen: list[str] = []
        # Every error of every pass, as each pass returned it.
        self.errors: list[str] = []

    @property
    def hub(self) -> FastAPI:
        assert self.app is not None
        return self.app

    @property
    def browser(self) -> AsyncClient:
        assert self.client is not None
        return self.client

    async def start_hub(self) -> None:
        """A hub on the database as it is, its sources opened from it as the lifespan opens
        them, and the browser still signed in."""
        app = create_app(self.settings, self.engine, box=BOX, clock=self.clock)
        cookies = self.client.cookies if self.client is not None else None
        self.app = app
        self.client = AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", cookies=cookies
        )
        live = app.state.live_sources
        await live.start()
        # The local Docker is the fixture's, which the settings leave out.
        live.opened[self.local_id] = self.local
        app.state.sources = live.opened

    async def stop_hub(self) -> None:
        live = self.hub.state.live_sources
        live.opened.pop(self.local_id, None)
        await live.close()
        await self.browser.aclose()

    def keep(self, r: Response) -> Response:
        self.seen.append(r.text)
        self.seen.extend(f"{k}: {v}" for k, v in r.headers.items())
        return r

    async def call(
        self, method: str, path: str, body: Any = None, status: int = 200, *, kept: bool = True
    ) -> Any:
        headers = await csrf_headers(self.browser)
        r = await self.browser.request(method, path, json=body, headers=headers)
        assert r.status_code == status, r.text
        if kept:
            self.keep(r)
        return r.json() if r.content else None

    async def read(self, path: str, *, kept: bool = True, **params: Any) -> Any:
        r = await self.browser.get(path, params=params)
        assert r.status_code == 200, r.text
        if kept:
            self.keep(r)
        return r.json()

    async def run(self) -> RunSummary:
        """One pass of the hub's schedule over the sources it holds open."""

        async def once(engine: AsyncEngine, sources: Any, *, requested: bool = False) -> RunSummary:
            return await run_once(
                engine, sources, now_ms=self.clock.now_ms, box=BOX, requested=requested
            )

        live = self.hub.state.live_sources
        summary: RunSummary = await live.runs(once)(self.engine, live.opened)
        self.errors.extend(summary.errors)
        self.clock.advance(MIN)
        return summary

    async def host(self, source_id: int) -> dict[str, Any] | None:
        for source in (await self.read("/api/sources"))["sources"]:
            if source["id"] == source_id:
                found: dict[str, Any] = source
                return found
        return None

    async def issues(self, source_id: int) -> list[dict[str, Any]]:
        body = await self.read("/api/issues", status="all", limit=200)
        return [i for i in body["issues"] if i["source"]["id"] == source_id]

    async def streams(self, source_id: int) -> dict[str, dict[str, Any]]:
        body = await self.read("/api/dashboard")
        for source in body["sources"]:
            if source["id"] == source_id:
                return {s["name"]: s for s in source["streams"]}
        return {}

    def stamp(self, container: FakeContainer, text: str) -> None:
        self.clock.advance(1_000)
        container.lines.append((self.clock.now_ms * 1_000_000, False, text.encode()))

    def crash(self, container: FakeContainer) -> None:
        """Each start logs one line and exits, and Docker starts it again."""
        container.restart_count += 3
        for _ in range(3):
            self.stamp(container, CRASH)


@pytest.fixture
async def journey(
    settings: Settings,
    engine: AsyncEngine,
    clock: Clock,
    account: Owner,
    docker: tuple[FakeDocker, DockerSource],
    served_agent: ServedAgent,
    caplog: pytest.LogCaptureFixture,
) -> AsyncIterator[Journey]:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "panoptes", "uvicorn", "asyncio"):
        caplog.set_level(logging.DEBUG, logger=name)
    fake, source = docker
    j = Journey(settings, engine, clock, source, fake, served_agent)
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        j.local_id = await watched(
            conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms
        )
    await j.start_hub()
    assert (await sign_in(j.browser, account)).status_code == 200
    yield j
    if j.app is not None:
        await j.stop_hub()


async def test_watching_a_docker_host_through_an_agent(
    journey: Journey,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    j, agent = journey, journey.agent
    local_app = j.local_fake.add(FakeContainer(id="0a" * 32, name="app"))
    web = agent.fake.add(FakeContainer(id="ab" * 32, name="web"))
    crasher = agent.fake.add(FakeContainer(id="cd" * 32, name="crasher"))
    j.stamp(local_app, "INFO app started")
    j.stamp(web, "INFO web served a request")

    # 1. The owner adds a host by its name and port; the snippet holds the token.
    r = await j.call("POST", HOSTS, {"name": NAME, "port": agent.port}, status=201, kept=False)
    source_id, snippet = r["id"], r["snippet"]
    token = token_in(snippet)

    # 2. The hub restarts: the host is still waiting, with the same snippet.
    await j.stop_hub()
    await j.start_hub()
    waiting = await j.host(source_id)
    assert waiting is not None
    assert (waiting["kind"], waiting["name"], waiting["enabled"]) == (
        store.AGENT_KIND,
        NAME,
        False,
    )
    assert waiting["host"]["state"] == "waiting"
    assert source_id not in j.hub.state.live_sources.opened
    again = await j.read(f"{HOSTS}/{source_id}/snippet", kept=False)
    assert again == {"snippet": snippet}

    # 3. The owner runs the agent with the snippet, gives its address, compares the fingerprint
    # and confirms it. Reading the certificate sends the agent nothing.
    agent.token = token
    await agent.restart_as(agent.data_dir)
    found = await j.call("POST", f"{HOSTS}/{source_id}/fingerprint", {"address": ADDRESS})
    assert found == {"fingerprint": fingerprint(agent.cert_pem)}
    assert agent.requests == []
    paired = await j.call("POST", f"{HOSTS}/{source_id}/pin", found)
    assert (paired["enabled"], paired["host"]["state"], paired["host"]["address"]) == (
        True,
        "paired",
        ADDRESS,
    )
    assert paired["host"]["fingerprint"] == found["fingerprint"]
    assert isinstance(j.hub.state.live_sources.opened[source_id], DockerSource)
    await j.call("GET", f"{HOSTS}/{source_id}/snippet", status=409)

    # 4. Passes list the host's containers beside the local ones and read them incrementally.
    j.crash(crasher)
    first = await j.run()
    assert first.errors == ()
    assert first.events_read == 1 + 1 + 3
    assert set(await j.streams(source_id)) == {"web", "crasher"}
    assert set(await j.streams(j.local_id)) == {"app"}
    j.stamp(web, "INFO web served another request")
    j.crash(crasher)
    second = await j.run()
    assert second.errors == ()
    assert second.events_read == 1 + 3
    assert (await j.run()).events_read == 0

    # 5. The crashing container is one issue on the host, and its restart loop the hard rule.
    issues = await j.issues(source_id)
    [log] = [i for i in issues if i["kind"] == "log"]
    [loop] = [i for i in issues if i["kind"] == "observation"]
    assert (log["stream"]["name"], log["count"], log["source"]["name"]) == ("crasher", 6, NAME)
    assert (loop["title"], loop["stream"]["name"], loop["hard_rule"]) == (LOOP, "crasher", True)
    assert source_label(store.AGENT_KIND, NAME) == f"docker · {NAME}"

    # 6. The logs view reads the host's stream, and its live tail reads on from its position.
    stream_id = (await j.streams(source_id))["web"]["id"]
    viewed = await j.read(f"/api/streams/{stream_id}/logs", from_ms=j.clock.now_ms - H)
    assert [e["text"] for e in viewed["events"]] == [
        "INFO web served a request",
        "INFO web served another request",
    ]
    tail = f"/api/streams/{stream_id}/logs"
    assert (await j.read(tail, after_ns=viewed["until_ns"]))["events"] == []
    j.stamp(web, "INFO web served a third request")
    live = await j.read(tail, after_ns=viewed["until_ns"])
    assert [e["text"] for e in live["events"]] == ["INFO web served a third request"]
    assert (await j.run()).events_read == 1

    # 7. The agent's identity changes: the next pass finds the host unreachable, and sends the
    # new agent no token.
    first_cert = agent.cert_pem
    await agent.restart_as(tmp_path / "reinstalled")
    assert agent.cert_pem != first_cert
    j.crash(crasher)
    changed = await j.run()
    assert AGENT_CERT_CHANGED in " ".join(changed.errors)
    assert not any("authorization" in headers for _, headers in agent.requests)
    unreachable = await j.host(source_id)
    assert unreachable is not None
    assert (unreachable["state"], unreachable["error"]) == ("unreachable", AGENT_CERT_CHANGED)
    activity = [a["text"] for a in (await j.read("/api/dashboard"))["activity"]]
    assert f"docker · {NAME} could not be read" in activity

    # The owner checks the fingerprint again and confirms it; the host carries on with its issues.
    found = await j.call("POST", f"{HOSTS}/{source_id}/fingerprint", {"address": ADDRESS})
    assert found == {"fingerprint": fingerprint(agent.cert_pem)}
    assert found["fingerprint"] != fingerprint(first_cert)
    repinned = await j.call("POST", f"{HOSTS}/{source_id}/pin", found)
    # Its first read is kept: the host is the one it was, at another certificate.
    assert repinned["enabled"] is True and repinned["first_read_ms"] is not None
    back = await j.run()
    assert back.errors == ()
    after = await j.issues(source_id)
    assert {i["id"] for i in after} == {log["id"], loop["id"]}
    [log_after] = [i for i in after if i["id"] == log["id"]]
    assert log_after["count"] == 9
    reachable = await j.host(source_id)
    assert reachable is not None and reachable["state"] != "unreachable"

    # 8. The agent is upgraded to another protocol while the hub runs: at the next pass the host
    # is unreachable, and Docker behind it is not asked.
    monkeypatch.setattr(relay, "PROTOCOL", 2)
    before = len(agent.fake.requests)
    other = await j.run()
    assert AGENT_PROTOCOL in " ".join(other.errors)
    assert len(agent.fake.requests) == before
    mismatched = await j.host(source_id)
    assert mismatched is not None
    assert (mismatched["state"], mismatched["error"]) == ("unreachable", AGENT_PROTOCOL)
    # The same version on both again, and the host is read as before.
    monkeypatch.setattr(relay, "PROTOCOL", 1)
    j.stamp(web, "INFO web served a fourth request")
    assert (await j.run()).events_read == 1

    # The token is stored only sealed.
    async with j.engine.connect() as conn:
        assert await get_secret(conn, BOX, store.agent_token_name(source_id)) == token
    files = [p for p in settings.data_dir.rglob("*") if p.is_file()]
    assert any(p.name == "panoptes.db" for p in files)
    assert not [p for p in files if token.encode() in p.read_bytes()]

    # 9. The owner revokes the host: the agent refuses the token, and the host's streams and
    # issues are gone.
    assert await j.call("POST", f"{HOSTS}/{source_id}/revoke") == {"agent_told": True}
    with pytest.raises(SourceUnreachable) as refused:
        await hello(ADDRESS, agent.port, agent.cert_pem, token)
    assert str(refused.value) == AGENT_REVOKED
    assert await j.host(source_id) is None
    assert source_id not in j.hub.state.live_sources.opened
    assert await j.issues(source_id) == []
    assert await j.streams(source_id) == {}
    async with j.engine.connect() as conn:
        assert await store.host_config(conn, source_id) is None
        assert await get_secret(conn, BOX, store.agent_token_name(source_id)) is None
    after_revoke = await j.run()
    assert after_revoke.errors == ()

    # Throughout, the token was in no other response, no log record and no file.
    assert not [text for text in j.seen if token in text]
    records = caplog.get_records("setup") + caplog.get_records("call")
    assert {"httpx", "httpcore.http11"} <= {record.name for record in records}
    for record in records:
        assert token not in record.getMessage() + repr(record.args) + repr(record.exc_info)
    files = [p for p in settings.data_dir.rglob("*") if p.is_file()]
    assert not [p for p in files if token.encode() in p.read_bytes()]
    # Nor in any run's errors, as the passes returned them and as they were stored.
    assert AGENT_CERT_CHANGED in " ".join(j.errors) and AGENT_PROTOCOL in " ".join(j.errors)
    assert not [error for error in j.errors if token in error]
    async with j.engine.connect() as conn:
        stored = (await conn.execute(sa.select(schema.runs.c.error))).scalars().all()
    assert any(stored)
    assert not [error for error in stored if error is not None and token in error]

    # The agent's Docker was only read, by the four reads it lets through.
    assert agent.fake.requests
    assert {method for method, _ in agent.fake.requests} == {"GET"}
    assert [path for _, path in agent.fake.requests if not READS.fullmatch(path)] == []
