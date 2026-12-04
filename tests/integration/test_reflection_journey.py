"""The journey of a week's reflection, through the HTTP app, a pass of the pipeline against the fake
Docker API and the fake Anthropic API: a stream read all week alerts three times and the owner
mutes two of the alerts, giving a reason; the night after, learning from reasons sends that reason,
as it is the producer that does. On the next Monday's night the reflection asks the model once
about the week, without the reasons, and offers a pin, a fact and a forget. The digest counts them,
accepting them pins the stream as a suggestion does, which leaves a crash alerting, and changes the
facts; Undo clears the pin, and Tuesday's night asks nothing. A secret in a warning is in no body
read, no line logged and no request sent."""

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
from panoptes.learning import calibration, registry
from panoptes.learning.producers import run_producers
from panoptes.learning.reflection import KIND
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import close_sources
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage import phase
from panoptes.triage.severity import Severity
from seed import Seed

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
# Monday 2 February 2026, 00:00 UTC: long before the tests run, since the Docker source holds back
# lines stamped ahead of the wall clock.
BASE = 1_767_571_200_000 + 28 * DAY
KEY = "synthetic-provider-key-0123456789abcdef"
SECRET = secret_corpus.GITHUB_PAT_CLASSIC
LINES = (
    "WARN the disk cache is nearly full",
    "WARN the backup queue is slow to drain",
    f"WARN the session store refused token {SECRET}",
)
TYPED = "Muted since the nightly backup always does this on purpose."
FACT = "The app container answers on port 8080."
NEW = "The app container fills its disk cache during the nightly backup."
REASON = "The owner muted two of its three alerts."
STILL_ALERT = calibration.STILL_ALERT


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


def entry(kind: str, subject: str, *, pin: str = "", text: str = "") -> dict[str, str]:
    return {"kind": kind, "subject": subject, "pin": pin, "text": text, "reason": REASON}


async def verdict_for(engine: AsyncEngine, issue_id: int, now_ms: int) -> None:
    given = Verdict(
        severity=Severity.ALERT,
        model_severity=Severity.ALERT,
        summary="The app container is running short of a resource.",
        cause="It is busy while the backup runs.",
        next_step="Check the container's disk and queue.",
        by="model",
        note=None,
        model="example-model",
        base=Severity.ALERT,
    )
    async with engine.begin() as conn:
        status = (
            await conn.execute(
                sa.select(schema.issues.c.status).where(schema.issues.c.id == issue_id)
            )
        ).scalar_one()
        written = await write_verdict(
            conn,
            issue_id,
            status,
            given,
            reason="new",
            baseline=False,
            now_ms=now_ms,
            queue_alert=False,
        )
    assert written is not None


async def test_a_weeks_reflection_from_the_owners_actions_to_suggestions_and_back(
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
    seed = Seed(engine, BASE)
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

    async def night(now_ms: int) -> None:
        clock.now_ms = now_ms
        await run_producers(engine, now_ms, registry.producers(BOX))

    async def decide(shown: dict[str, Any], verb: str) -> dict[str, Any]:
        done: dict[str, Any] = await send(
            "POST", f"/api/suggestions/{shown['id']}/{verb}", {"revision": shown["revision"]}
        )
        return done

    async def stream_pin() -> tuple[str | None, str | None]:
        [src] = (await read("/api/dashboard"))["sources"]
        [shown] = src["streams"]
        return shown["pin"], shown["pin_origin"]

    async def severity(issue_id: int) -> str:
        return str((await read(f"/api/issues/{issue_id}"))["severity"])

    # 1. A stream read for the whole week from Monday, with three warnings that the first pass
    # makes issues of; the hours read are written straight in. Its container was running long
    # before that pass.
    app = fake.add(
        FakeContainer(id="a1" * 32, name="app", created=docker_ts((BASE - 20 * DAY) * 1_000_000))
    )
    for line in LINES:
        app.lines.append(((BASE + 5 * MIN) * 1_000_000, False, line.encode()))
    clock.now_ms = BASE + 10 * MIN
    summary = await run_once(engine, {source_id: source}, now_ms=clock.now_ms, box=BOX)
    assert summary.errors == ()
    i = schema.issues.c
    async with engine.connect() as conn:
        stream_id = int((await conn.execute(sa.select(schema.streams.c.id))).scalar_one())
        warned = [int(row.id) for row in await conn.execute(sa.select(i.id).order_by(i.id))]
    assert len(warned) == 3
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_read_hours).prefix_with("OR IGNORE"),
            [{"stream_id": stream_id, "hour_ms": h} for h in range(BASE, BASE + 7 * DAY, H)],
        )

    # Each warning is rated an alert, and its alert delivered, on one of the first three days.
    for n, issue in enumerate(warned):
        sent_ms = BASE + n * DAY + 9 * H
        await verdict_for(engine, issue, sent_ms - H)
        notification = await seed.notification("alert", sent_ms)
        await seed.put(
            schema.notification_issues, notification_id=notification, issue_id=issue, role="sent"
        )
        await seed.delivery(notification, "sent", sent_ms=sent_ms)
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=sent_ms,
            type="alert_sent",
            detail={"notification_id": notification},
        )

    # On Wednesday the owner mutes two of them, giving a reason, and the stream has one fact.
    clock.now_ms = BASE + 2 * DAY + 12 * H
    await sign_in_again()
    await send("POST", f"/api/issues/{warned[0]}/mute", {"for_minutes": None, "reason": TYPED})
    await send("POST", f"/api/issues/{warned[2]}/mute", {"for_minutes": None, "reason": TYPED})
    created = await send(
        "POST", "/api/facts", {"text": FACT, "source_id": source_id, "stream_id": stream_id}
    )
    old_fact_id = created["id"]
    await send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY})
    await send("PATCH", "/api/settings/notifications", {"digest_timezone": "UTC"})

    # Thursday's night: learning from reasons asks about the reason, as it is meant to. The
    # reflection's week before Thursday is the one before the stream was read, so it asks nothing.
    provider.script(RawText(json.dumps({"facts": []})))
    await night(BASE + 3 * DAY + 3 * H + 30 * MIN)
    [about_reasons] = provider.requests
    assert TYPED in json.dumps(about_reasons.json)

    # 2. The next Monday's night asks the model once, about that week.
    provider.script(
        RawText(
            json.dumps(
                {
                    "suggestions": [
                        entry("pin", "s1", pin="digest"),
                        entry("fact", "s1", text=NEW),
                        entry("forget", "f1"),
                    ]
                }
            )
        )
    )
    monday = BASE + 7 * DAY + 3 * H + 30 * MIN
    await night(monday)
    assert len(provider.requests) == 2
    reflecting = provider.requests[1]
    asked = json.loads(provider.data_of(reflecting.json))
    assert asked["week"] == {"from": "2026-02-02", "to": "2026-02-08"}
    [host] = asked["hosts"]
    [stream] = host["streams"]
    assert stream["may_pin"] == "digest"
    assert stream["facts"] == [{"id": "f1", "text": FACT}]
    titles = [issue["title"] for issue in stream["issues"]]
    assert len(titles) == 3
    assert set(LINES[:2]) <= set(titles)
    [hidden] = [t for t in titles if "session store" in t]
    assert "[redacted]" in hidden
    assert TYPED not in json.dumps(reflecting.json)

    # 3. The Learning page offers a pin, a fact and a forget, each with Panoptes's why and the
    # model's reason.
    await sign_in_again()
    offered = {
        s["proposal"]["action"]: s
        for s in (await read("/api/suggestions"))["open"]
        if s["kind"] == KIND
    }
    assert set(offered) == {"pin", "add", "remove"}
    pin, add, forget = offered["pin"], offered["add"], offered["remove"]
    assert pin["title"] == "Send the log issues of app to the digest only"
    assert pin["why"] == (
        "In the week of 2 February to 8 February, 3 alerts came from app on local; after 2 of "
        "them you muted or ignored the issue, or lowered its pin. The model suggests the pin from "
        f"that week. {STILL_ALERT}"
    )
    assert add["title"] == "Remember a fact about app"
    assert add["proposal"]["text"] == NEW
    assert add["why"].startswith(
        "Suggested by the model from what you did with 2 issues of app on local in the week of "
        "2 February to 8 February."
    )
    assert forget["title"] == f"Forget “{FACT}”"
    assert forget["proposal"]["fact_id"] == old_fact_id
    for card in (pin, add, forget):
        assert card["proposal"]["reason"] == REASON

    # 4. The morning's digest counts the three.
    clock.now_ms = BASE + 7 * DAY + 8 * H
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
    assert "3 new suggestions on the Learning page." in texts
    bodies.append(json.dumps(message))

    # 5. Accepting all three pins the stream as a suggestion and swaps the facts.
    await sign_in_again()
    accepted = {action: await decide(card, "accept") for action, card in offered.items()}
    assert {done["status"] for done in accepted.values()} == {"accepted"}
    assert await stream_pin() == ("digest", "suggestion")
    assert [f["text"] for f in (await read("/api/facts"))["facts"]] == [NEW]

    # 6. A crash of the stream still alerts, while a new warning goes to the digest.
    crash = await seed.observation(
        source_id,
        stream_id,
        "restart_loop",
        status="new",
        hard_rule=True,
        last_seen_ms=clock.now_ms,
    )
    plain = await seed.issue(
        source_id, stream_id, "WARN the cache was rebuilt", status="new", last_seen_ms=clock.now_ms
    )
    for issue in (crash, plain):
        await verdict_for(engine, issue, clock.now_ms)
    assert await severity(crash) == "alert"
    assert await severity(plain) == "digest"

    # 7. Undoing the pin leaves the stream with none.
    reopened = await decide(accepted["pin"], "undo")
    assert reopened["status"] == "open"
    assert await stream_pin() == (None, None)
    assert await severity(plain) == "alert"

    # 8. Tuesday's night asks nothing.
    await night(monday + DAY)
    assert len(provider.requests) == 2

    # 9. The secret is in nothing the hub said, logged or sent, and the reflection sent no reason.
    await read(f"/api/issues/{warned[2]}")
    assert SECRET not in "".join(bodies)
    assert SECRET not in "".join(r.getMessage() for r in caplog.records)
    assert all(SECRET not in json.dumps(r.json) for r in provider.requests)
    assert [r for r in provider.requests if TYPED in json.dumps(r.json)] == [about_reasons]
