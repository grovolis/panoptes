"""The maintenance journey, through the HTTP app on the test's clock, two fake Dockers, the fake
Anthropic API and a fake webhook, with the notifier made by `hub_notifier` and ticked by hand:
Docker upgraded on one host is followed by five errors on both, which the model calls alerts.
Nothing is sent and nothing needs the owner while the window is open, except a container crashing
in a loop, a hard rule, which alerts at once; once the window has settled, the four that stopped
are resolved by maintenance and one message says what changed, what followed and what is still
going, which is then a need with its alert sent."""

import itertools
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

import fakes.server
from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for, docker_ts
from fakes.notify import FakeWebhook, Posted
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.notify.notifier import TICK_SECONDS, Notifier
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.triage import phase
from panoptes.triage.dryrun import DryRunLog

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
KEY = "test-key-not-real"
_ids = itertools.count(1)


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the passes run a
    # little behind it, from the start of an hour.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


@pytest.fixture
def provider(
    fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FakeAnthropic]:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    default = fakes.server.default_verdicts

    def alerts(data: str) -> str:
        # Every group the model is sent is an alert, each with a topic of its own.
        return default(data).replace('"severity": "digest"', '"severity": "alert"')

    monkeypatch.setattr(phase, "build_provider", build)
    monkeypatch.setattr(fakes.server, "default_verdicts", alerts)
    yield fake_anthropic


def hh_mm(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime("%H:%M")


def container(docker: FakeDocker, name: str) -> FakeContainer:
    return docker.add(FakeContainer(id=f"{next(_ids):012x}" + "0" * 52, name=name))


def log(item: FakeContainer, at_ms: int, text: str) -> None:
    item.lines.append((at_ms * 1_000_000, False, text.encode()))


async def _docker_source(engine: AsyncEngine, kind: str, name: str, now_ms: int) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind=kind,
                name=name,
                config={},
                created_ms=now_ms - 10 * DAY,
                first_read_ms=now_ms - 7 * DAY,
                first_look_ms=now_ms - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        return int(result.scalar_one())


class Journey:
    def __init__(
        self,
        client: AsyncClient,
        engine: AsyncEngine,
        clock: Clock,
        sources: dict[int, Source],
        notifier: Notifier,
    ) -> None:
        self.client = client
        self.engine = engine
        self.clock = clock
        self.t1 = clock.now_ms + 5 * MIN
        self.sources = sources
        self.notifier = notifier

    async def read(self, path: str) -> Any:
        r = await self.client.get(path)
        assert r.status_code == 200, r.text
        return r.json()

    async def send(self, method: str, path: str, body: dict[str, Any], status: int = 200) -> Any:
        headers = await csrf_headers(self.client)
        r = await self.client.request(method, path, json=body, headers=headers)
        assert r.status_code == status, r.text
        return r.json() if r.content else None

    async def pass_at(self, at_ms: int) -> RunSummary:
        self.clock.now_ms = at_ms
        summary = await run_once(self.engine, self.sources, now_ms=at_ms, box=BOX)
        assert summary.errors == ()
        return summary

    async def tick(self) -> None:
        self.clock.advance(int(TICK_SECONDS * 1000))
        await self.notifier.tick()

    async def issues(self) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(schema.issues, schema.streams.c.name.label("stream")).join(
                    schema.streams, schema.streams.c.id == schema.issues.c.stream_id
                )
            )
            return {f"{row.stream}:{row.title}": row for row in rows}

    async def events(self, issue_id: int, kind: str) -> list[Any]:
        e = schema.issue_events.c
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(schema.issue_events).where(e.issue_id == issue_id, e.type == kind)
            )
            return list(rows)


@pytest.fixture
async def journey(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
) -> AsyncIterator[tuple[Journey, FakeDocker, FakeDocker]]:
    assert (await sign_in(client, account)).status_code == 200
    alpha, beta = FakeDocker(), FakeDocker()
    alpha_id = await _docker_source(engine, "docker_local", "alpha", clock.now_ms)
    beta_id = await _docker_source(engine, "docker_agent", "beta", clock.now_ms)
    sources: dict[int, Source] = {
        alpha_id: DockerSource(client_for(alpha)),
        beta_id: DockerSource(client_for(beta)),
    }
    notifier = hub_notifier(engine, BOX, clock, DryRunLog(), database_path=settings.database_path)
    yield Journey(client, engine, clock, sources, notifier), alpha, beta
    await close_sources(sources)


def text_of(post: Posted) -> str:
    return f"{post.body['title']}\n{post.body['message']}"


async def test_maintenance_is_told_once_it_settles(
    journey: tuple[Journey, FakeDocker, FakeDocker],
    provider: FakeAnthropic,
    fake_webhook: FakeWebhook,
) -> None:
    j, alpha, beta = journey
    t0, t1 = j.clock.now_ms, j.t1

    # The model for triage and its key, the digest's zone UTC and its time an hour before the
    # journey starts, so that no digest comes during it, and a webhook for alerts alone.
    await j.send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await j.send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    await j.send(
        "PATCH",
        "/api/settings/notifications",
        {"digest_timezone": "UTC", "digest_time": hh_mm(t0 - H)},
    )
    await j.send(
        "POST",
        "/api/settings/notifications/channels",
        {
            "name": "Phone",
            "kind": "apprise",
            "alerts": True,
            "digest": False,
            "notices": False,
            "url": fake_webhook.url(),
        },
        status=201,
    )

    # 1. A quiet first pass, which writes what each host says of itself.
    apps = [container(alpha, f"app{n}") for n in range(4)]
    db, cache, crasher = (container(beta, name) for name in ("db", "cache", "crasher"))
    await j.pass_at(t0)
    await j.tick()
    assert fake_webhook.posts == []

    # 2. Docker upgraded on alpha: every container started again within a minute.
    upgraded_at = t1 - 3 * MIN
    for n, app in enumerate(apps):
        app.started_at = docker_ts((upgraded_at + n * 15_000) * 1_000_000)
    alpha.server_version = "1.1.0"

    # 3. Five errors begin on the two hosts, which the model calls alerts.
    going = "ERROR lost connection to the queue"
    errors = [
        (apps[0], going),
        (apps[1], "ERROR cache warm-up failed"),
        (apps[2], "ERROR worker pool exhausted"),
        (db, "ERROR replication lag too high"),
        (cache, "ERROR upstream refused the connection"),
    ]
    for item, line in errors:
        log(item, t1 - MIN, line)
    await j.pass_at(t1)
    await j.tick()
    found = await j.issues()
    fallout = [found[f"{item.name}:{line}"] for item, line in errors]
    assert all(i.severity == "alert" for i in fallout)
    [window_id] = {i.maintenance_id for i in fallout}
    assert window_id is not None
    assert all(i.maintenance_alert for i in fallout)

    # 4. Nothing sent, and nothing that followed needs the owner.
    assert fake_webhook.posts == []
    board = await j.read("/api/dashboard")
    fallout_ids = {i.id for i in fallout}
    assert not fallout_ids & {n.get("issue_id") for n in board["needs"]}
    assert board["verdict"]["needs"] == 0

    # 5. Five minutes on, one keeps logging and the others have stopped; a container on beta
    #    crashing in a loop, a hard rule, alerts at once, inside the window.
    log(apps[0], t1 + 4 * MIN, going)
    crasher.started_at = docker_ts((t1 + 4 * MIN) * 1_000_000)
    crasher.restart_count = 4
    await j.pass_at(t1 + 5 * MIN)
    await j.tick()
    [loop_alert] = fake_webhook.posts
    assert loop_alert.body["title"].startswith("crasher: ")
    loop = (await j.issues())["crasher:The container keeps restarting"]
    assert loop.maintenance_id is None
    assert len(await j.events(loop.id, "alert_sent")) == 1
    board = await j.read("/api/dashboard")
    assert not fallout_ids & {n.get("issue_id") for n in board["needs"]}

    #    Past the window's end but inside its grace: nothing settles and nothing resolves early.
    log(apps[0], t1 + 17 * MIN, going)
    await j.pass_at(t1 + 18 * MIN)
    await j.tick()
    async with j.engine.connect() as conn:
        window = (
            await conn.execute(
                sa.select(schema.maintenance_windows).where(
                    schema.maintenance_windows.c.id == window_id
                )
            )
        ).one()
    assert window.end_ms == t1 + 15 * MIN
    assert window.settled_ms is None
    held = await j.issues()
    assert all(held[f"{item.name}:{line}"].status != "resolved" for item, line in errors)
    assert fake_webhook.posts == [loop_alert]
    board = await j.read("/api/dashboard")
    assert not fallout_ids & {n.get("issue_id") for n in board["needs"]}

    # 6. The window ends 15 minutes after the upgrade was found, and settles 10 minutes later.
    log(apps[0], t1 + 25 * MIN, going)
    await j.pass_at(t1 + 26 * MIN)
    await j.tick()
    [_, summary] = fake_webhook.posts
    text = text_of(summary)
    assert "Docker upgraded 1.0.0 → 1.1.0 on alpha" in text
    assert "5 issues began on 2 hosts" in text
    assert "4 have stopped" in text
    [_, still_lines] = text.split("Still happening:\n")
    [still_line] = still_lines.splitlines()
    assert still_line.startswith("app0 on ") and "alpha" in still_line

    after = await j.issues()
    still = after[f"app0:{going}"]
    assert still.status != "resolved"
    assert len(await j.events(still.id, "alert_sent")) == 1
    for item, line in errors[1:]:
        stopped = after[f"{item.name}:{line}"]
        assert stopped.status == "resolved"
        [resolved] = await j.events(stopped.id, "resolved")
        assert resolved.detail == {"by": "maintenance"}
        assert await j.events(stopped.id, "alert_sent") == []

    board = await j.read("/api/dashboard")
    assert still.id in {n.get("issue_id") for n in board["needs"]}
    assert not (fallout_ids - {still.id}) & {n.get("issue_id") for n in board["needs"]}

    # Nothing more is sent on the next ticks.
    for _ in range(3):
        await j.tick()
    assert len(fake_webhook.posts) == 2
