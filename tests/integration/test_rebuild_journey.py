"""The rebuild's "done when", over the fakes and through the HTTP app on the test's clock: a hub
with every kind of thing set up exports its configuration, and a second, fresh hub restores it in
its setup wizard. The owner types each secret again, which turns on what the first hub had on,
pairs the Docker host again with the new snippet, and after one pass the host's streams carry
their pins and rules. The second hub's export is the first's. No secret is in either export, in
any response or in any log record."""

import logging
import re
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pyotp
import pytest
import sqlalchemy as sa
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, KEY, PASSWORD, SECRET_KEY, Clock, Owner, csrf_headers, sign_in
from fakes.agent import ADDRESS, ServedAgent
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import TOKEN as HA_TOKEN
from fakes.home_assistant import FakeHomeAssistant
from fakes.notify import FakeWebhook
from panoptes.agent.keys import fingerprint
from panoptes.api.app import create_app
from panoptes.config import Settings, load_settings
from panoptes.db import schema
from panoptes.db.engine import create_engine
from panoptes.db.migrate import upgrade_to_head
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.pipeline.types import Level
from panoptes.rebuild.document import Document, read_document
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import dependencies as dependency_store
from panoptes.store import facts as fact_store
from panoptes.store import pipeline as store
from panoptes.store.heartbeat import store_url
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel, set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_pipeline_settings
from panoptes.triage import phase
from seed import watched

MIN = 60_000
H = 60 * MIN
HOSTS = "/api/sources/hosts"
SETUP_CODE = "abcde-fghjk"
# Never connected to: hub B's local Docker is the fixture's fake, put in its place.
DOCKER_HOST = "unix:///nonexistent/docker.sock"
NOISE = "ERROR job 42 failed"
NOISE_AGAIN = "ERROR job 43 failed"
NOISE_TITLE = "ERROR job <n> failed"
PROVIDER_KEY = "synthetic-provider-key-rebuild-0001"
HEARTBEAT = "https://monitor.example.test/ping/synthetic-rebuild-0002"
PHONE_LOGIN = "synthetic-user-0003:synthetic-pass-0004@"
FORM_LOGIN = "synthetic-user-0005:synthetic-pass-0006@"
_TOKEN = re.compile(r'PANOPTES_AGENT_TOKEN: "([A-Za-z0-9_-]{43})"')


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the hubs run a little
    # behind it.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


def token_in(snippet: str) -> str:
    found = _TOKEN.search(snippet)
    assert found is not None, snippet
    return found.group(1)


class Hub:
    """One hub, its sources opened as the lifespan opens them, the owner's browser, and its
    passes on the test's clock."""

    def __init__(
        self,
        settings: Settings,
        engine: AsyncEngine,
        clock: Clock,
        local: DockerSource,
        seen: list[str],
        *,
        setup_code: str | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.local = local
        self.local_id = 0
        self.seen = seen
        self.app: FastAPI = create_app(
            settings, engine, box=BOX, clock=clock, setup_code=setup_code
        )
        self.browser = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")

    async def start(self) -> None:
        live = self.app.state.live_sources
        await live.start()
        async with self.engine.connect() as conn:
            local = await store.get_local_source(conn)
        assert local is not None
        self.local_id = local.id
        # The fixture's fake in place of the Docker the settings name.
        opened: Source | None = live.opened.pop(self.local_id, None)
        if opened is not None:
            await opened.aclose()
        live.opened[self.local_id] = self.local
        self.app.state.sources = live.opened

    async def stop(self) -> None:
        live = self.app.state.live_sources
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

    async def export(self) -> str:
        r = await self.browser.post(
            "/api/settings/export", headers=await csrf_headers(self.browser)
        )
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("application/yaml")
        self.keep(r)
        return r.text

    async def run(self) -> RunSummary:
        async def once(engine: AsyncEngine, sources: Any, *, requested: bool = False) -> RunSummary:
            return await run_once(
                engine, sources, now_ms=self.clock.now_ms, box=BOX, requested=requested
            )

        live = self.app.state.live_sources
        summary: RunSummary = await live.runs(once)(self.engine, live.opened)
        self.clock.advance(MIN)
        return summary

    async def source(self, name: str) -> dict[str, Any]:
        for found in (await self.read("/api/sources"))["sources"]:
            if found["name"] == name:
                held: dict[str, Any] = found
                return held
        raise AssertionError(f"no source {name}")

    async def stream_pins(self, source_id: int) -> dict[str, str | None]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(schema.streams.c.key, schema.streams.c.pin).where(
                    schema.streams.c.source_id == source_id
                )
            )
            return {key: pin for key, pin in rows}

    async def issues(self, source_id: int) -> list[dict[str, Any]]:
        body = await self.read("/api/issues", status="all", limit=200)
        return [i for i in body["issues"] if i["source"]["id"] == source_id]


def stamp(clock: Clock, container: FakeContainer, text: str) -> None:
    clock.advance(1_000)
    container.lines.append((clock.now_ms * 1_000_000, False, text.encode()))


def comparable(document: Document) -> dict[str, Any]:
    """The document with its lists as sets, since the order of streams and rules follows the
    order each hub stored them in."""
    return {
        "pipeline": document.pipeline,
        "model": document.model,
        "notifications": document.notifications,
        "hosts": document.hosts,
        "streams": set(document.streams),
        "channels": document.channels,
        "rules": set(document.rules),
        "facts": set(document.facts),
        "dependencies": set(document.dependencies),
        "heartbeat": document.heartbeat,
    }


@pytest.fixture
async def hub_b_engine(tmp_path: Path) -> AsyncIterator[tuple[Settings, AsyncEngine]]:
    data_dir = tmp_path / "hub-b"
    data_dir.mkdir()
    settings = load_settings(
        {
            "PANOPTES_DATA_DIR": str(data_dir),
            "PANOPTES_DOCKER_HOST": DOCKER_HOST,
            "PANOPTES_SECRET_KEY": SECRET_KEY,
        }
    )
    upgrade_to_head(settings.database_path, KEY)
    engine = create_engine(settings.database_path)
    yield settings, engine
    await engine.dispose()


async def test_rebuilding_a_hub_from_its_exported_file(
    settings: Settings,
    engine: AsyncEngine,
    clock: Clock,
    account: Owner,
    docker: tuple[FakeDocker, DockerSource],
    served_agent: ServedAgent,
    fake_home_assistant: FakeHomeAssistant,
    fake_webhook: FakeWebhook,
    fake_anthropic: FakeAnthropic,
    hub_b_engine: tuple[Settings, AsyncEngine],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "panoptes", "uvicorn", "asyncio"):
        caplog.set_level(logging.DEBUG, logger=name)

    # A model at the fake's address, should a pass find something to assess.
    def build(job: Any, key: str | None) -> Provider:
        assert key == PROVIDER_KEY
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    local_fake, local_a = docker
    agent = served_agent
    seen: list[str] = []
    phone_url = fake_webhook.url("json", PHONE_LOGIN)
    form_url = fake_webhook.url("form", FORM_LOGIN)
    agent_tokens: list[str] = []

    # --- Hub A, with every kind of thing set up ------------------------------------------------
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        await watched(conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms)
    a = Hub(settings, engine, clock, local_a, seen)
    await a.start()
    assert (await sign_in(a.browser, account)).status_code == 200

    app = local_fake.add(FakeContainer(id="0a" * 32, name="app"))
    chatty = local_fake.add(FakeContainer(id="0b" * 32, name="chatty"))
    web = agent.fake.add(FakeContainer(id="ab" * 32, name="web"))
    jobs = agent.fake.add(FakeContainer(id="cd" * 32, name="jobs"))

    # The Docker host is added and paired through its agent, as the owner does it.
    added = await a.call(
        "POST", HOSTS, {"name": "media-box", "port": agent.port, "network": "Home"}, 201, kept=False
    )
    agent_a = added["id"]
    agent_tokens.append(token_in(added["snippet"]))
    agent.token = agent_tokens[0]
    await agent.restart_as(agent.data_dir)
    found = await a.call("POST", f"{HOSTS}/{agent_a}/fingerprint", {"address": ADDRESS})
    await a.call("POST", f"{HOSTS}/{agent_a}/pin", found)

    stamp(clock, app, "INFO app started")
    stamp(clock, chatty, "INFO chatty says hello")
    stamp(clock, web, "INFO web served a request")
    stamp(clock, jobs, NOISE)
    assert (await a.run()).errors == ()

    # Pins on both Docker hosts' streams, and every kind of rule: an ignore pressed on an issue,
    # a whole stream, a pattern for every stream and one for a stream, and a title.
    local_pins = await a.stream_pins(a.local_id)
    assert set(local_pins) == {"app", "chatty"}
    streams_a = (await a.read("/api/dashboard"))["sources"]
    ids = {(s["id"], st["name"]): st["id"] for s in streams_a for st in s["streams"]}
    await a.call("POST", f"/api/streams/{ids[(a.local_id, 'app')]}/pin", {"pin": "alert"})
    await a.call("POST", f"/api/streams/{ids[(agent_a, 'web')]}/pin", {"pin": "digest"})
    [noise] = [i for i in await a.issues(agent_a) if i["kind"] == "log"]
    assert noise["title"] == NOISE_TITLE
    pressed = await a.call("POST", f"/api/issues/{noise['id']}/ignore", {"reason": "Known"})
    assert pressed["rule_id"] is not None
    await a.call(
        "POST",
        "/api/ignore-rules",
        {"kind": "stream", "stream_id": ids[(a.local_id, "chatty")], "note": "Noisy"},
        201,
    )
    await a.call("POST", "/api/ignore-rules", {"kind": "regex", "value": r"health ?check"}, 201)
    await a.call(
        "POST",
        "/api/ignore-rules",
        {"kind": "regex", "stream_id": ids[(a.local_id, "app")], "value": r"cache (hit|miss)"},
        201,
    )
    async with engine.begin() as conn:
        # A title rule is made only by a restore, so it is stored as one would leave it.
        await store.insert_rule(
            conn,
            kind="title",
            stream_id=ids[(a.local_id, "app")],
            value="WARN slow request <n>",
            note=None,
            now_ms=clock.now_ms,
        )
        # Facts of each scope, one of them from a suggestion, which travels as the owner's.
        await fact_store.add(conn, text="The hub's backups warn on purpose.", now_ms=clock.now_ms)
        await fact_store.add(
            conn, text="This host reboots on Sunday.", source_id=agent_a, now_ms=clock.now_ms
        )
        await fact_store.add(
            conn,
            text="Jobs is noisy by design.",
            stream_id=ids[(agent_a, "jobs")],
            now_ms=clock.now_ms,
            origin="suggestion",
        )

    # Changed settings, the model's key, Home Assistant, two channels and the heartbeat.
    async with engine.begin() as conn:
        await set_pipeline_settings(
            conn,
            {"interval_seconds": 600, "min_level": int(Level.ERROR), "silence_after_hours": 2},
        )
        await set_model_settings(
            conn,
            {
                "triage": {"preset": "anthropic", "model": "synthetic-model"},
                "privacy": "strict",
                "monthly_cap_usd": 12.5,
            },
            box=BOX,
        )
        await put_secret(conn, BOX, key_name("anthropic"), PROVIDER_KEY, clock.now_ms)
        await set_notification_settings(
            conn, {"base_url": "https://hub.example.test", "digest_time": "07:30"}
        )
        await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=True),
            url=phone_url,
            now_ms=clock.now_ms,
        )
        await add_channel(
            conn,
            BOX,
            name="Form",
            kind="apprise",
            assignment=Assignment(alerts=False, digest=True, notices=False),
            url=form_url,
            now_ms=clock.now_ms,
            enabled=False,
        )
        await store.add_home_assistant_source(
            conn,
            BOX,
            name="House",
            url=fake_home_assistant.base_url,
            token=HA_TOKEN,
            now_ms=clock.now_ms,
            network="Home",
        )
        await store_url(conn, BOX, HEARTBEAT, clock.now_ms)
        hosts = {
            row.name: row.id
            for row in await conn.execute(sa.select(schema.sources.c.id, schema.sources.c.name))
        }
        await dependency_store.add(conn, hosts["House"], hosts["media-box"], clock.now_ms)

    text_a = await a.export()
    await a.stop()
    document_a = read_document(text_a)
    assert text_a.startswith("# Panoptes configuration, exported ")
    assert [(h.kind, h.name) for h in document_a.hosts] == [
        ("docker_local", "local"),
        ("docker_agent", "media-box"),
        ("home_assistant", "House"),
    ]
    assert {r.kind for r in document_a.rules} == {"stream", "regex", "title"}
    assert [(d.host, d.on) for d in document_a.dependencies] == [("House", "media-box")]
    assert [(f.host, f.stream) for f in document_a.facts] == [
        (None, None),
        ("media-box", None),
        ("media-box", "jobs"),
    ]
    # The ignore pressed on the issue travels as the title it stood for.
    assert ("title", "media-box", "jobs", NOISE_TITLE) in {
        (r.kind, r.host, r.stream, r.value) for r in document_a.rules
    }
    # The file is plain YAML, with the rule's text under `value`.
    assert any("value" in rule for rule in yaml.safe_load(text_a)["ignore_rules"])

    # --- Hub B, fresh: started once, so its local Docker row exists ----------------------------
    settings_b, engine_b = hub_b_engine
    local_b = DockerSource(client_for(local_fake))
    b = Hub(settings_b, engine_b, clock, local_b, seen, setup_code=SETUP_CODE)
    try:
        await b.start()
        await rebuild(b, text_a, agent, agent_tokens, fake_webhook, phone_url, form_url)

        # One pass: the restored streams take their pins and rules as they are first listed.
        stamp(clock, app, "INFO app started again")
        stamp(clock, web, "INFO web served another request")
        stamp(clock, jobs, NOISE_AGAIN)
        stamp(clock, chatty, "ERROR chatty is always loud")
        assert (await b.run()).errors == ()
        agent_b = (await b.source("media-box"))["id"]
        pins = await b.stream_pins(agent_b)
        assert pins == {"web": "digest", "jobs": None}
        assert (await b.stream_pins(b.local_id))["app"] == "alert"
        # The title rule ignored the line whose issue the first hub's owner had ignored, and the
        # stream rule the loud one.
        assert [i for i in await b.issues(agent_b) if i["kind"] == "log"] == []
        assert [i for i in await b.issues(b.local_id) if i["kind"] == "log"] == []
        async with engine_b.connect() as conn:
            assert (await conn.execute(select(schema.pending_streams))).all() == []
            # Held with the stream until it was listed, and the owner's whatever they were.
            assert [(n.scope, n.name, n.fact.origin) for n in await fact_store.listing(conn)] == [
                ("hub", None, "owner"),
                ("source", "media-box", "owner"),
                ("stream", "jobs", "owner"),
            ]

        await b.call("POST", "/api/setup/finish", status=204)
        await b.call("GET", "/api/setup/restore/needs", status=409)
        text_b = await b.export()
    finally:
        await b.stop()
        await local_b.aclose()

    # B's export is A's: the rule pressed on an issue is a title rule in both.
    assert comparable(read_document(text_b)) == comparable(document_a)

    # No secret in either export, in any response, or in any log record. The agent's certificate
    # is public, and only kept out of the file, which pins nothing.
    agent_cert_body = agent.cert_pem.splitlines()[1]
    for text in (text_a, text_b, *seen):
        assert agent_cert_body not in text
    secrets = (
        PROVIDER_KEY,
        HA_TOKEN,
        HEARTBEAT,
        PHONE_LOGIN,
        FORM_LOGIN,
        "synthetic-pass-0004",
        "synthetic-pass-0006",
        *agent_tokens,
    )
    for secret in secrets:
        assert secret not in text_a and secret not in text_b, secret
        assert not [text for text in seen if secret in text], secret
    records = caplog.get_records("setup") + caplog.get_records("call")
    assert {"httpx"} <= {record.name for record in records}
    for record in records:
        logged = record.getMessage() + repr(record.args) + repr(record.exc_info)
        assert not [secret for secret in secrets if secret in logged], record.name


async def rebuild(
    b: Hub,
    text: str,
    agent: ServedAgent,
    agent_tokens: list[str],
    webhook: FakeWebhook,
    phone_url: str,
    form_url: str,
) -> None:
    """Hub B's setup wizard: the account, the file restored, each secret typed again and the
    host paired again."""
    r = await b.browser.post(
        "/api/setup/account",
        json={"setup_code": SETUP_CODE, "username": "owner", "password": PASSWORD},
        headers=await csrf_headers(b.browser),
    )
    assert r.status_code == 200, r.text
    code = pyotp.TOTP(r.json()["secret"]).at(b.clock.now_ms // 1000)
    r = await b.browser.post(
        "/api/setup/second-factor", json={"code": code}, headers=await csrf_headers(b.browser)
    )
    assert r.status_code == 200, r.text

    checked = await b.call("POST", "/api/setup/restore/check", {"text": text})
    summary = {"hosts": 3, "streams": 4, "channels": 2, "rules": 5, "left_out": 0}
    # Every address the file chooses is named, for the owner to check.
    addresses = checked["summary"].pop("addresses")
    assert checked == {"summary": summary}
    assert addresses and all(set(a) == {"what", "address"} for a in addresses)
    restored = await b.call("POST", "/api/setup/restore", {"text": text})
    assert restored["summary"] == {**summary, "addresses": addresses}
    found = (await b.read("/api/setup/restore/needs"))["needs"]
    assert restored["needs"] == found
    by_kind = {(n["kind"], n["name"]): n for n in found}
    assert set(by_kind) == {
        ("model_key", "Anthropic"),
        ("channel", "Phone"),
        ("channel", "Form"),
        ("home_assistant", "House"),
        ("heartbeat", "Heartbeat"),
        ("host", "media-box"),
    }
    assert by_kind[("channel", "Phone")]["turns_on"] is True
    assert by_kind[("channel", "Form")]["turns_on"] is False
    assert by_kind[("home_assistant", "House")]["turns_on"] is True

    # Everything restored that needs a secret is off until it is typed.
    house = await b.source("House")
    assert (house["enabled"], house["token_set"]) == (False, False)
    channels = {c["name"]: c for c in (await b.read("/api/settings/notifications"))["channels"]}
    assert [(c["enabled"], c["address_set"]) for c in channels.values()] == [(False, False)] * 2
    # Turned on by hand before its secret, each is refused.
    await b.call("PATCH", f"/api/sources/{house['id']}", {"enabled": True}, 409)
    await b.call(
        "PATCH",
        f"/api/settings/notifications/channels/{channels['Phone']['id']}",
        {"enabled": True},
        409,
    )

    # The secrets, typed again through the routes their pages use.
    await b.call("PUT", "/api/settings/model/keys/anthropic", {"key": PROVIDER_KEY})
    phone, form = channels["Phone"]["id"], channels["Form"]["id"]
    await b.call(
        "PUT", f"/api/settings/notifications/channels/{phone}/address", {"url": phone_url}, 204
    )
    await b.call(
        "PUT", f"/api/settings/notifications/channels/{form}/address", {"url": form_url}, 204
    )
    await b.call("PUT", f"/api/sources/{house['id']}/token", {"token": HA_TOKEN})
    await b.call("PUT", "/api/settings/heartbeat", {"url": HEARTBEAT})

    # Each comes on as the first hub had it.
    channels = {c["name"]: c for c in (await b.read("/api/settings/notifications"))["channels"]}
    assert (channels["Phone"]["enabled"], channels["Phone"]["address_set"]) == (True, True)
    assert (channels["Form"]["enabled"], channels["Form"]["address_set"]) == (False, True)
    house = await b.source("House")
    assert (house["enabled"], house["token_set"]) == (True, True)
    assert house["id"] in b.app.state.live_sources.opened
    tested = await b.call("POST", f"/api/settings/notifications/channels/{phone}/test")
    assert tested["outcome"] == "sent"
    assert webhook.posts

    # The host is waiting with a new token: the agent is given the new snippet and paired again.
    waiting = await b.source("media-box")
    assert waiting["host"]["state"] == "waiting"
    assert waiting["host"]["port"] == agent.port
    snippet = (await b.read(f"{HOSTS}/{waiting['id']}/snippet", kept=False))["snippet"]
    agent_tokens.append(token_in(snippet))
    assert agent_tokens[1] != agent_tokens[0]
    agent.token = agent_tokens[1]
    await agent.restart_as(agent.data_dir)
    shown = await b.call("POST", f"{HOSTS}/{waiting['id']}/fingerprint", {"address": ADDRESS})
    assert shown == {"fingerprint": fingerprint(agent.cert_pem)}
    paired = await b.call("POST", f"{HOSTS}/{waiting['id']}/pin", shown)
    assert (paired["enabled"], paired["host"]["state"]) == (True, "paired")

    assert (await b.read("/api/setup/restore/needs"))["needs"] == []
