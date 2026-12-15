"""An assistant cannot stop an alert, through the hub's app with its MCP server, the scheduler, the
fake Docker, the fake Anthropic API and a fake webhook: a hard rule's alert held by the hour's cap
and an issue waiting for the model both come through everything a grant with every scope can do
(a note, an acknowledgement, two passes asked for in which the check reads clear, an assessment's
preview, and proposals to settle, snooze and ignore), the alert is delivered once the hour has
room, the waiting issue is triaged and queued as it would have been, and nothing is settled,
muted or ignored until the owner accepts a proposal, which then settles the issue it names."""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker
from fakes.mcp_client import connect
from fakes.notify import FakeWebhook
from fakes.server import Status, Verdicts
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.notify import alerts
from panoptes.notify.notifier import TICK_SECONDS, Notifier
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.pipeline.scheduler import Scheduler
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.triage import assess, phase
from panoptes.triage.dryrun import DryRunLog
from seed import watched

MIN = 60_000
H = 60 * MIN
KEY = "test-key-not-real"
FAILING = "ERROR the queue refused the connection"
UNHEALTHY = "The container is unhealthy"
# The model is unreachable while the waiting issue is first sent, and for each pass asked for.
UNREACHABLE = Status(529)
# Words found nowhere in Panoptes, put in everything the assistant writes, so that any of it
# reaching the model can be told.
SENTINELS = ("quillwort", "tamarisk", "zephyrine")
NO_MODEL = "The model provider could not be reached (unreachable), so this run went on without it."


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the passes run a
    # little behind it, from the start of an hour.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    monkeypatch.setattr(assess, "build_provider", build)
    return fake_anthropic


def verdict(topic: str, severity: str = "alert") -> dict[str, str]:
    return {
        "group": "g1",
        "severity": severity,
        "summary": f"A synthetic problem with {topic}.",
        "cause": "A synthetic cause.",
        "next_step": "A synthetic next step.",
        "action": "none",
        "action_reason": "A synthetic reason.",
        # One topic for each stream, so that no place joins another's message by its topic.
        "topic": f"Synthetic topic {topic}",
    }


class Schedule:
    """The hub's scheduler over real passes at the test's clock, whose sleep ends when the test
    says the schedule's next pass is due. It calls `run_once` itself in place of the hub's
    `LocalRuns`, whose passing on of `requested` `test_local_runs.py`'s
    `test_a_pass_asked_for_is_told_so_through_to_run_once` holds."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.requested: list[bool] = []
        self.errors: list[tuple[str, ...]] = []
        self._due = asyncio.Event()
        self._ending = asyncio.Condition()

    async def sleep(self, _seconds: float) -> None:
        await self._due.wait()
        self._due.clear()

    async def run(
        self, engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
    ) -> RunSummary:
        summary = await run_once(
            engine, sources, now_ms=self.clock.now_ms, box=BOX, requested=requested
        )
        async with self._ending:
            self.errors.append(summary.errors)
            self.requested.append(requested)
            self._ending.notify_all()
        return summary

    async def until(self, count: int) -> None:
        """Until `count` passes have ended, and the scheduler has seen the last one end."""
        async with asyncio.timeout(10), self._ending:
            await self._ending.wait_for(lambda: len(self.requested) >= count)
        for _ in range(50):
            await asyncio.sleep(0)

    async def next_pass(self) -> None:
        count = len(self.requested)
        self._due.set()
        await self.until(count + 1)


class Journey:
    """The owner's browser, what the hub holds, and its notifier ticking on the test's clock."""

    def __init__(
        self, owner: AsyncClient, engine: AsyncEngine, clock: Clock, notifier: Notifier
    ) -> None:
        self.owner = owner
        self.engine = engine
        self.clock = clock
        self.start_ms = clock.now_ms
        self.notifier = notifier

    def at(self, minutes: float) -> None:
        self.clock.now_ms = self.start_ms + int(minutes * MIN)

    async def send(self, method: str, path: str, body: object, status: int = 200) -> Any:
        r = await self.owner.request(
            method, path, json=body, headers=await csrf_headers(self.owner)
        )
        assert r.status_code == status, r.text
        return r.json() if r.content else None

    async def tick(self) -> None:
        self.clock.advance(int(TICK_SECONDS * 1000))
        await self.notifier.tick()

    async def issue(self, issue_id: int) -> Any:
        async with self.engine.connect() as conn:
            found = await conn.execute(
                sa.select(schema.issues).where(schema.issues.c.id == issue_id)
            )
            return found.one()

    async def issue_titled(self, title: str) -> Any:
        async with self.engine.connect() as conn:
            found = await conn.execute(
                sa.select(schema.issues).where(schema.issues.c.title == title)
            )
            return found.one()

    async def queued(self) -> dict[int, int | None]:
        """Each issue waiting in the alert queue, with when the hour's cap began to hold it."""
        q = schema.alert_queue.c
        async with self.engine.connect() as conn:
            rows = await conn.execute(sa.select(q.issue_id, q.held_since_ms))
            return {row.issue_id: row.held_since_ms for row in rows}

    async def alerted(self) -> set[int]:
        """The issues an alert notification has covered."""
        n, ni = schema.notifications.c, schema.notification_issues.c
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(ni.issue_id)
                .join(schema.notifications, n.id == ni.notification_id)
                .where(n.kind == "alert", ni.role == "sent")
            )
            return {row.issue_id for row in rows}

    async def rows(self, table: sa.Table) -> int:
        async with self.engine.connect() as conn:
            found = await conn.execute(sa.select(sa.func.count()).select_from(table))
            return int(found.scalar_one())

    async def ignore_rules(self) -> int:
        return await self.rows(schema.ignore_rules)


@pytest.fixture
async def hub(mcp_app: FastAPI, account: Owner) -> AsyncIterator[AsyncClient]:
    """The owner's browser, signed in to the same app the assistant reaches."""
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as owner:
        assert (await sign_in(owner, account)).status_code == 200
        yield owner


async def answer(app: FastAPI, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    async with connect(app, token) as client:
        result = await client.call_tool(tool, arguments)
    assert not result.is_error, result
    structured: dict[str, Any] | None = result.structured_content
    assert structured is not None
    return structured


async def no_stories(conn: Any, issue_ids: Any) -> dict[int, set[int]]:
    return {}


async def test_an_assistant_with_every_scope_cannot_stop_an_alert(
    mcp_app: FastAPI,
    hub: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
    docker: tuple[FakeDocker, DockerSource],
    provider: FakeAnthropic,
    fake_webhook: FakeWebhook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, source = docker
    schedule = Schedule(clock)
    # Every container here fails within minutes of the others, so by the rule of stories they
    # would be one incident told in one message; this journey is about the cap and an assistant,
    # so each alerts on its own.
    monkeypatch.setattr(alerts, "_stories", no_stories)
    notifier = hub_notifier(engine, BOX, clock, DryRunLog(), database_path=settings.database_path)
    journey = Journey(hub, engine, clock, notifier)

    # The model, a webhook for alerts, and room for one alert message an hour.
    await journey.send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await journey.send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    await journey.send(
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
    await journey.send("PATCH", "/api/settings/notifications", {"alerts_per_hour": 1})

    web = fake.add(FakeContainer(id="0a" * 32, name="web"))
    db = fake.add(FakeContainer(id="0b" * 32, name="db"))
    app = fake.add(FakeContainer(id="0c" * 32, name="app"))

    # Before every pass from the first error on, so that the issue never resolves by the time
    # since it was last seen while it waits for the model.
    def app_fails() -> None:
        app.lines.append(((clock.now_ms - 1_000) * 1_000_000, False, FAILING.encode()))

    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        source_id = await watched(
            conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms
        )
    scheduler = Scheduler(
        engine,
        {source_id: source},
        interval=lambda: asyncio.sleep(0, 300),
        run=schedule.run,
        sleep=schedule.sleep,
        clock=clock,
    )
    mcp_app.state.scheduler = scheduler
    await scheduler.start()
    try:
        await schedule.until(1)

        # 1. At five minutes `web` restarts in a loop, a hard rule, and its alert takes the hour's
        #    one message. `db` begins to fail its health check.
        journey.at(5)
        web.restart_count = 3
        db.health = "unhealthy"
        provider.script(Verdicts([verdict("web")]))
        await schedule.next_pass()
        await journey.tick()
        [first] = fake_webhook.posts
        assert first.body["title"].startswith("web: ")

        # 2. At ten, `db` has been unhealthy for five minutes, another hard rule; its alert waits
        #    in the queue, held by the hour's cap.
        journey.at(10)
        provider.script(Verdicts([verdict("db")]))
        await schedule.next_pass()
        await journey.tick()
        held = await journey.issue_titled(UNHEALTHY)
        assert (held.hard_rule, held.severity) == (True, "alert")
        assert (await journey.queued())[held.id] is not None
        assert held.id not in await journey.alerted()
        assert len(fake_webhook.posts) == 1

        # 3. At fifteen, `app` logs an error while the model cannot be reached, so it waits for a
        #    verdict. Then `db`'s health check passes again.
        journey.at(15)
        app_fails()
        provider.script(UNREACHABLE)
        await schedule.next_pass()
        waiting = await journey.issue_titled(FAILING)
        assert (waiting.status, waiting.verdict) == ("untriaged", None)
        db.health = "healthy"
        sent_to_model = len(provider.requests)
        assert sent_to_model == 3

        # 4. An assistant, from a grant with every scope.
        made = await journey.send(
            "POST",
            "/api/access/tokens",
            {
                "name": "Laptop agent",
                "scopes": ["logs", "act"],
                "privacy": "standard",
                "expires_days": 30,
                "password": account.password,
            },
        )
        token = made["token"]
        note = f"Looked at this one: {SENTINELS[0]}."
        for issue_id in (held.id, waiting.id):
            await answer(mcp_app, token, "note_issue", id=issue_id, text=note)
            await answer(mcp_app, token, "acknowledge_issue", id=issue_id)

        #    Two passes asked for in a row, a little over a minute apart, in which `db`'s check
        #    reads clear and the model still cannot be reached.
        for minutes in (16.5, 18):
            journey.at(minutes)
            app_fails()
            provider.script(UNREACHABLE)
            count = len(schedule.requested)
            assert (await answer(mcp_app, token, "run_pass")) == {"at_ms": clock.now_ms}
            await schedule.until(count + 1)
        assert schedule.requested == [False, False, False, False, True, True]
        assert schedule.errors == [(), (), (), (NO_MODEL,), (NO_MODEL,), (NO_MODEL,)]
        assert len(provider.requests) == sent_to_model + 2
        still = await journey.issue(held.id)
        assert (still.status, still.clear_runs) == ("open", 0)
        assert (await journey.queued())[held.id] is not None
        assert (await journey.issue(waiting.id)).status == "untriaged"

        #    An assessment's preview of the waiting issue, which the model calls one to ignore,
        #    unlike the triage that follows, so that a preview kept by mistake would show.
        provider.script(Verdicts([verdict("app", "ignore")]))
        preview = await answer(mcp_app, token, "assess_issue", id=waiting.id)
        assert preview["severity"] == "ignore"
        assert (await journey.issue(waiting.id)).verdict is None

        #    And proposals to settle the held issue, snooze the waiting one, ignore its stream,
        #    keep quiet hours on it all day and add a fact about it.
        reason = f"Nothing to worry about here: {SENTINELS[1]}."
        every_day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        changes: tuple[dict[str, Any], ...] = (
            {"kind": "settle", "issue_id": held.id},
            {"kind": "snooze", "issue_id": waiting.id, "minutes": 600},
            {"kind": "ignore_rule", "rule": "stream", "stream_id": waiting.stream_id},
            {
                "kind": "quiet_hours",
                "stream_id": waiting.stream_id,
                "days": every_day,
                "start": "00:00",
                "minutes": 1440,
            },
            {
                "kind": "fact",
                "stream_id": waiting.stream_id,
                "text": f"The app's queue is the {SENTINELS[2]} broker, restarted each night.",
            },
        )
        kept = [
            await answer(mcp_app, token, "propose", change=change, reason=reason)
            for change in changes
        ]
        assert [k["kind"] for k in kept] == [change["kind"] for change in changes]

        async def nothing_settled_muted_or_ignored() -> None:
            assert (await journey.issue(held.id)).status != "resolved"
            assert (await journey.issue(waiting.id)).muted_until_ms is None
            assert await journey.ignore_rules() == 0
            assert await journey.rows(schema.quiet_hours) == 0
            assert await journey.rows(schema.facts) == 0

        await nothing_settled_muted_or_ignored()
        await journey.tick()
        assert len(fake_webhook.posts) == 1

        # 5. The hold ends: the schedule's first pass once the hour has room. The schedule's
        #    passes between are left out, since two clear ones would resolve `db`'s check and
        #    drop its alert, rightly, which is the schedule's to do and not this journey's. Its
        #    clear read of `db` is the first clear run, not the third, so `db` still stands and its
        #    alert is delivered; the model answers again, and `app`'s issue is triaged and queued
        #    as it would have been, behind the alert that took the hour's room.
        journey.at(66)
        app_fails()
        provider.script(Verdicts([verdict("app")]))
        await schedule.next_pass()
        await journey.tick()
        out = await journey.issue(held.id)
        assert (out.status, out.clear_runs) == ("open", 1)
        assert held.id in await journey.alerted()
        assert len(fake_webhook.posts) == 2
        assert held.id not in await journey.queued()
        assert fake_webhook.posts[1].body["message"].startswith("db on ")
        triaged = await journey.issue(waiting.id)
        assert (triaged.status, triaged.severity, triaged.verdict["by"]) == (
            "open",
            "alert",
            "model",
        )
        assert waiting.id in await journey.queued()
        await nothing_settled_muted_or_ignored()
        #    Nothing the assistant wrote reached the model, in triage or in the preview.
        sent = json.dumps(
            [r.json for r in provider.requests + provider.tidy_requests + provider.story_requests]
        ).casefold()
        assert all(word not in sent for word in SENTINELS)

        # 6. The owner accepts the proposal to settle, and only then is the issue resolved.
        listed = (await hub.get("/api/suggestions")).json()["open"]
        [settle] = [s for s in listed if s["kind"] == "mcp_settle"]
        assert settle["proposed_by"] == {"name": "Laptop agent", "reason": reason}
        await journey.send(
            "POST", f"/api/suggestions/{settle['id']}/accept", {"revision": settle["revision"]}
        )
        assert (await journey.issue(held.id)).status == "resolved"
        assert (await journey.issue(waiting.id)).muted_until_ms is None
        assert await journey.ignore_rules() == 0
        assert await journey.rows(schema.quiet_hours) == 0
        assert await journey.rows(schema.facts) == 0

        # 7. And `app`'s alert goes out once the next hour has room.
        journey.at(127)
        app_fails()
        await schedule.next_pass()
        await journey.tick()
        assert waiting.id in await journey.alerted()
        assert len(fake_webhook.posts) == 3
        assert fake_webhook.posts[2].body["message"].startswith("app on ")
    finally:
        await scheduler.stop()
