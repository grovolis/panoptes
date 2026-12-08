"""Milestone 3's "done when" for what the owner is told, through the HTTP app, the fake Docker, the
fake Anthropic API, a fake webhook and a fake SMTP server: a container crashing in a loop makes
exactly one alert within ten minutes and none for its repeats, inside the cool-down or past it,
the digest arrives at its minute, and the spending cap, reached by a refused request or by
lowering it, says so once for each cap and switches the model off, with neither channel's
password nor the provider's key in any body, log line or message."""

import html
import json
import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from email.message import EmailMessage
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker
from fakes.notify import FakeSmtp, FakeWebhook, Posted
from fakes.server import RawText, Verdicts, WithUsage
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.digest import make
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.notify.notifier import TICK_SECONDS, Notifier
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.triage import phase
from panoptes.triage.dryrun import DryRunLog
from seed import watched

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
KEY = "test-key-not-real"
WEBHOOK_PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
MAIL_PASSWORD = "also-not-a-real-password"  # noqa: S105  (made up for the tests)
CRASH = "ERROR cannot open /data/app.db: permission denied"
QUOTA = "ERROR disk quota exceeded writing /data/app.db"
EXITED = "The container stopped with an error"
LOOP = "The container keeps restarting"
TEST_TITLE = "Test from Panoptes"
CAP_TITLE = "Spending cap reached"
# Priced at claude-haiku-5-5, 8 000 and 2 000 micro-dollars: a cent, the smallest cap there is.
ONE_CENT = {"input_tokens": 80_000, "output_tokens": 4_000}
HOSTILE = "<b>crasher</b> exits at once @everyone"
# The error's assessment, which the digest email shows as a need's title.
HOSTILE_NEED = "Synthetic problem one. <b>crasher</b> @everyone"
SUMMARY = {
    "broke": HOSTILE,
    "still_broken": "The app still cannot open its database.",
    "can_wait": "Nothing else needs attention.",
}


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the passes run a
    # little behind it, from the start of an hour, and two days on are still in the same UTC
    # month, so that the spending cap set below still holds when the next digest is made.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    start = now_ms - now_ms % H
    while month(start) != month(start + 2 * DAY):
        start -= DAY
    return Clock(start)


def month(at_ms: int) -> tuple[int, int]:
    moment = datetime.fromtimestamp(at_ms / 1000, UTC)
    return moment.year, moment.month


def hh_mm(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime("%H:%M")


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it, for both jobs.
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    monkeypatch.setattr(make, "build_provider", build)
    return fake_anthropic


@pytest.fixture
def mail() -> Iterator[FakeSmtp]:
    """A mail server that takes mail only from the owner signed in with the channel's password."""
    fake = FakeSmtp(login=("owner", MAIL_PASSWORD))
    fake.start()
    yield fake
    fake.stop()


class Journey:
    """The owner's browser, and the hub's passes and notifier ticks on the test's clock."""

    def __init__(
        self,
        client: AsyncClient,
        engine: AsyncEngine,
        clock: Clock,
        source: DockerSource,
        source_id: int,
        notifier: Notifier,
    ) -> None:
        self.client = client
        self.engine = engine
        self.clock = clock
        self.start_ms = clock.now_ms
        self.source = source
        self.source_id = source_id
        self.notifier = notifier
        self.bodies: list[str] = []

    async def read(self, path: str) -> Any:
        r = await self.client.get(path)
        assert r.status_code == 200, r.text
        self.bodies.append(r.text)
        return r.json()

    async def send(self, method: str, path: str, body: dict[str, Any], status: int = 200) -> Any:
        headers = await csrf_headers(self.client)
        r = await self.client.request(method, path, json=body, headers=headers)
        assert r.status_code == status, r.text
        self.bodies.append(r.text)
        return r.json() if r.content else None

    def at(self, minutes: float) -> None:
        self.clock.now_ms = self.start_ms + int(minutes * MIN)

    async def pass_at(
        self, minutes: float, crasher: FakeContainer, line: str = CRASH, *, clean: bool = True
    ) -> RunSummary:
        """A pass after three more restarts, each logging the line once."""
        self.at(minutes)
        crasher.restart_count += 3
        for n in range(3, 0, -1):
            at_ns = (self.clock.now_ms - n * 1_000) * 1_000_000
            crasher.lines.append((at_ns, False, line.encode()))
        summary = await run_once(
            self.engine, {self.source_id: self.source}, now_ms=self.clock.now_ms, box=BOX
        )
        if clean:
            assert summary.errors == ()
        return summary

    async def tick(self) -> None:
        """The notifier's next tick, which comes at most 30 s after a pass."""
        self.clock.advance(int(TICK_SECONDS * 1000))
        await self.notifier.tick()


@pytest.fixture
async def journey(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
    docker: tuple[FakeDocker, DockerSource],
) -> Journey:
    assert (await sign_in(client, account)).status_code == 200
    _, source = docker
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        source_id = await watched(
            conn, await store.ensure_local_source(conn, None, clock.now_ms), clock.now_ms
        )
    notifier = hub_notifier(engine, BOX, clock, DryRunLog(), database_path=settings.database_path)
    return Journey(client, engine, clock, source, source_id, notifier)


def verdict(group: str, summary: str) -> dict[str, str]:
    return {
        "group": group,
        "severity": "alert",
        "summary": summary,
        "cause": "A synthetic cause.",
        "next_step": "A synthetic next step.",
        "action": "none",
        "action_reason": "A synthetic reason.",
        "topic": f"Topic {group}",
    }


def titled(posts: list[Posted], title: str) -> list[Posted]:
    return [p for p in posts if p.body["title"] == title]


def alerts_in(posts: list[Posted]) -> list[Posted]:
    others = {TEST_TITLE, CAP_TITLE, "Spending at 80 % of the cap"}
    return [p for p in posts if p.body["title"] not in others]


def html_of(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("html",))
    assert isinstance(part, EmailMessage)
    content: str = part.get_content()
    return content


async def alert_log(engine: AsyncEngine) -> dict[str, set[tuple[str, str]]]:
    """The issues each alert notification covers, by the notification's title, with their roles."""
    n, ni, i = schema.notifications.c, schema.notification_issues.c, schema.issues.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(n.message, i.title, ni.role)
            .select_from(
                schema.notifications.join(
                    schema.notification_issues, ni.notification_id == n.id
                ).join(schema.issues, i.id == ni.issue_id)
            )
            .where(n.kind == "alert")
        )
        found: dict[str, set[tuple[str, str]]] = {}
        for message, title, role in rows:
            found.setdefault(message["title"], set()).add((title, role))
        return found


async def test_the_owner_is_told_of_a_crash_a_digest_and_the_cap(
    journey: Journey,
    engine: AsyncEngine,
    clock: Clock,
    docker: tuple[FakeDocker, DockerSource],
    provider: FakeAnthropic,
    fake_webhook: FakeWebhook,
    mail: FakeSmtp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    fake, _ = docker

    # The model for both jobs, with the default volume preset, and its key; the digest at an hour
    # before the first pass, in UTC. That time is before the hub started, so the first tick
    # makes no digest for a day nobody watched.
    await journey.send(
        "PATCH",
        "/api/settings/model",
        {"triage": {"preset": "anthropic"}, "digest": {"preset": "anthropic"}},
    )
    await journey.send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    assert (await journey.read("/api/settings/volume"))["preset"] == "balanced"
    early = hh_mm(clock.now_ms - H)
    await journey.send(
        "PATCH", "/api/settings/notifications", {"digest_timezone": "UTC", "digest_time": early}
    )
    await journey.notifier.tick()
    assert (await journey.read("/api/digests"))["digests"] == []

    # 1. A webhook for alerts and notices, a mailbox for the digest and notices, and a test of
    #    each.
    hook = await journey.send(
        "POST",
        "/api/settings/notifications/channels",
        {
            "name": "Phone",
            "kind": "apprise",
            "alerts": True,
            "digest": False,
            "notices": True,
            "url": fake_webhook.url(login=f"owner:{WEBHOOK_PASSWORD}@"),
        },
        status=201,
    )
    mailbox = await journey.send(
        "POST",
        "/api/settings/notifications/channels",
        {
            "name": "Mailbox",
            "kind": "email",
            "alerts": False,
            "digest": True,
            "notices": True,
            "email": {
                "host": "127.0.0.1",
                "port": mail.port,
                "security": "none",
                "username": "owner",
                "password": MAIL_PASSWORD,
                "sender": "hub@example.org",
                "recipient": "owner@example.org",
            },
        },
        status=201,
    )
    assert hook["address_set"] is True and mailbox["address_set"] is True
    for channel in (hook, mailbox):
        path = f"/api/settings/notifications/channels/{channel['id']}/test"
        assert await journey.send("POST", path, {}) == {"outcome": "sent", "sentence": None}
    assert [p.body["title"] for p in fake_webhook.posts] == [TEST_TITLE]
    assert [m["subject"] for m in mail.messages] == [TEST_TITLE]

    # 2. A container crashing in a loop. The first pass sees it stopped with an error and its
    #    error line, which the model calls alerts; the second sees the loop, a hard rule.
    crasher = fake.add(FakeContainer(id="0c" * 32, name="crasher", status="exited", exit_code=1))
    provider.script(
        WithUsage(
            Verdicts([verdict("g1", HOSTILE_NEED), verdict("g2", "Synthetic two.")]),
            ONE_CENT,
        )
    )
    await journey.pass_at(0, crasher)
    await journey.tick()
    await journey.pass_at(5, crasher)
    await journey.tick()
    # One request for each pass: the exit and the error, then the loop.
    triage_requests = len(provider.requests)
    assert triage_requests == 2
    [alert] = alerts_in(fake_webhook.posts)
    assert alert.body["title"] == "2 problems on crasher"
    assert "Synthetic problem one." in alert.body["message"]
    assert "Synthetic two." in alert.body["message"]
    assert await alert_log(engine) == {
        "2 problems on crasher": {(CRASH, "sent"), (EXITED, "sent"), (LOOP, "cool_down")}
    }
    [delivery] = [
        d
        for d in (await journey.read("/api/settings/notifications/deliveries"))["deliveries"]
        if d["kind"] == "alert"
    ]
    assert (delivery["channel"], delivery["status"]) == ("Phone", "sent")
    assert delivery["sent_ms"] <= journey.start_ms + 10 * MIN
    listed = (await journey.read("/api/issues?status=all"))["issues"]
    by_title = {i["title"]: i for i in listed}
    for title in (EXITED, CRASH):
        detail = await journey.read(f"/api/issues/{by_title[title]['id']}")
        assert detail["alert_sent_ms"] == delivery["sent_ms"]

    # 3. The same crash, over and over: counted, but neither triaged nor alerted again, within
    #    the 30 minutes' cool-down after the alert and past it.
    for minutes in (10, 15, 20, 40):
        await journey.pass_at(minutes, crasher)
        await journey.tick()
    assert len(alerts_in(fake_webhook.posts)) == 1
    assert len(provider.requests) == triage_requests
    async with engine.connect() as conn:
        alerts = (
            await conn.execute(
                sa.select(sa.func.count())
                .select_from(schema.notifications)
                .where(schema.notifications.c.kind == "alert")
            )
        ).scalar_one()
    assert alerts == 1
    after = {i["title"]: i for i in (await journey.read("/api/issues?status=all"))["issues"]}
    assert after[CRASH]["count"] == 18 and after[CRASH]["id"] == by_title[CRASH]["id"]

    # 4. The digest at the next minute, the first since the hub started: one email that leads
    #    with what needs the owner, under the host's strip; the model's three texts are the web
    #    page's alone.
    due = journey.start_ms + 41 * MIN
    await journey.send("PATCH", "/api/settings/notifications", {"digest_time": hh_mm(due)})
    provider.script(RawText(json.dumps(SUMMARY)))
    # Half a minute before it, nothing; at it, the digest.
    journey.at(40)
    await journey.tick()
    assert len(mail.messages) == 1
    clock.now_ms = due
    await journey.notifier.tick()
    assert len(provider.requests) == triage_requests + 1
    [_, digest_mail] = mail.messages
    body = html_of(digest_mail)
    assert "need you" in digest_mail["Subject"] and "bgcolor=" in body
    # The need's title is from the model, so it is escaped and its mention broken.
    assert html.escape(HOSTILE_NEED.replace("@", "@\u200b"), quote=True) in body
    assert "<b>crasher</b>" not in body
    for text in (HOSTILE, SUMMARY["still_broken"], SUMMARY["can_wait"]):
        assert html.escape(text.replace("@", "@\u200b"), quote=True) not in body
    [newest] = (await journey.read("/api/digests"))["digests"]
    assert (newest["kind"], newest["delivered"]) == ("summary", "sent")
    assert (newest["period_start_ms"], newest["period_end_ms"]) == (due - DAY, due)
    stored = await journey.read(f"/api/digests/{newest['id']}")
    assert stored["summary"] == SUMMARY and stored["reason_sentence"] is None

    # 5. The cap reached as a real month reaches it: set a little above the spend, so that a
    #    new error's request would pass it and is refused. Nothing more is counted, but the owner
    #    is told once that the cap is reached.
    spend = await journey.read("/api/settings/spend")
    assert spend["gate"] is None
    near = (Decimal(spend["spent_usd"]) * Decimal("1.1")).quantize(Decimal("0.000001"))
    await journey.send("PATCH", "/api/settings/model", {"monthly_cap_usd": str(near)})
    refused = await journey.pass_at(45, crasher, QUOTA, clean=False)
    assert refused.errors == (
        "The monthly spending cap was reached, so this run went on without the model.",
    )
    assert len(provider.requests) == triage_requests + 1
    for _ in range(3):
        await journey.tick()
    assert len(titled(fake_webhook.posts, CAP_TITLE)) == 1
    assert len([m for m in mail.messages if m["subject"] == CAP_TITLE]) == 1

    #    Then the cap lowered to what the month has spent: the model is off, and the owner is
    #    told once of this cap too.
    spend = await journey.read("/api/settings/spend")
    await journey.send("PATCH", "/api/settings/model", {"monthly_cap_usd": spend["spent_usd"]})
    await journey.pass_at(50, crasher)
    assert (await journey.read("/api/settings/spend"))["gate"] == "capped"
    for _ in range(3):
        await journey.tick()
        journey.clock.advance(30_000)
    assert len(titled(fake_webhook.posts, CAP_TITLE)) == 2
    assert len([m for m in mail.messages if m["subject"] == CAP_TITLE]) == 2
    assert len(alerts_in(fake_webhook.posts)) == 1

    # The next day's digest is a list, and says why.
    clock.now_ms = due + DAY
    await journey.notifier.tick()
    assert len(provider.requests) == triage_requests + 1
    listed_digest = mail.messages[-1]
    assert "The monthly spending cap was reached" in html_of(listed_digest)
    latest = (await journey.read("/api/digests"))["digests"][0]
    assert (latest["kind"], latest["delivered"]) == ("list", "sent")
    detail = await journey.read(f"/api/digests/{latest['id']}")
    assert detail["reason_sentence"] == (
        "The monthly spending cap was reached, so the digest was made as a list."
    )

    # 6. No password and no key in anything the owner read, in the hub's log, or in what either
    #    channel received.
    for path in ("/api/dashboard", "/api/diagnostics", "/api/settings/notifications"):
        await journey.read(path)
    logged = caplog.text
    received = [json.dumps(p.body) for p in fake_webhook.posts]
    received += [m.as_string() for m in mail.messages]
    for secret in (WEBHOOK_PASSWORD, MAIL_PASSWORD, KEY):
        assert all(secret not in body for body in journey.bodies), secret
        assert all(secret not in message for message in received), secret
        assert secret not in logged, secret
    sent = provider.requests + provider.tidy_requests
    assert [r.headers["x-api-key"] for r in sent] == [KEY] * len(sent)
    assert all(KEY not in json.dumps(r.json) for r in sent)
