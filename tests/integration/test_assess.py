"""Assessing one issue when the owner asks, against the fake Anthropic and OpenAI APIs: one
request for that issue alone, under the same gate, budget and privacy as a pass, and no alert."""

import asyncio
import json
import logging
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from fakes.anthropic import FakeAnthropic
from fakes.openai import FakeOpenAI
from fakes.server import Status, Verdicts
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.model.openai_api import OpenAIProvider
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store import triage as store_triage
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage import assess, phase
from panoptes.triage.assess import ALREADY_ASSESSING, Assessed, Assessing, assess_issue
from panoptes.triage.severity import Severity
from seed import DAY, MIN, Seed

KEY = "synthetic-provider-key-0123456789abcdef"


def answer(severity: str = "digest", action: str = "fix", summary: str = "It broke.") -> Verdicts:
    return Verdicts(
        [
            {
                "group": "g1",
                "severity": severity,
                "summary": summary,
                "cause": "A synthetic cause.",
                "next_step": "Restart it.",
                "action": action,
                "action_reason": "It will not recover by itself.",
                "topic": "A synthetic topic",
            }
        ]
    )


class Hub:
    def __init__(self, engine: AsyncEngine, box: SecretBox, seed: Seed, model: Any) -> None:
        self.engine = engine
        self.box = box
        self.seed = seed
        self.model = model
        self.assessing = Assessing()

    async def configure(self, preset: str = "anthropic", **changes: Any) -> None:
        async with self.engine.begin() as conn:
            await set_model_settings(conn, {"triage": {"preset": preset}} | changes, box=self.box)
            await put_secret(conn, self.box, key_name(preset), KEY, 0)

    async def issue(self, title: str = "ERROR db down", **values: Any) -> int:
        source = values.pop("source", None) or await self.seed.source("nas")
        stream = await self.seed.stream(source, "app", image="example/app:1")
        issue = await self.seed.issue(source, stream, title, **({"status": "untriaged"} | values))
        await self.seed.insert(
            schema.issue_samples,
            issue_id=issue,
            at_ms=self.seed.now_ms - MIN,
            slot="latest",
            text=f"{title} at nas.example.org",
        )
        return issue

    async def assess(self, issue_id: int) -> Assessed:
        return await assess_issue(
            self.engine,
            self.box,
            issue_id,
            self.seed.now_ms,
            redactor=Redactor(),
            assessing=self.assessing,
        )

    async def row(self, issue_id: int) -> Any:
        async with self.engine.connect() as conn:
            return (
                await conn.execute(sa.select(schema.issues).where(schema.issues.c.id == issue_id))
            ).one()

    async def rows(self, table: sa.Table) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(await conn.execute(sa.select(table)))

    def data(self, index: int = 0) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.model.data_of(self.model.requests[index].json))
        return found


@pytest.fixture
async def hub(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    fake_anthropic: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> Hub:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(assess, "build_provider", provider)
    return Hub(engine, box, Seed(engine, clock.now_ms), fake_anthropic)


async def test_an_untriaged_issue_gets_a_verdict_with_its_action(hub: Hub) -> None:
    await hub.configure()
    other = await hub.issue("ERROR other")
    issue = await hub.issue()
    hub.model.script(answer())
    assert await hub.assess(issue) == Assessed(None)
    row = await hub.row(issue)
    assert row.status == "open"
    assert row.verdict["by"] == "model"
    assert row.verdict["action"] == "fix"
    assert row.verdict["action_reason"] == "It will not recover by itself."
    [call] = await hub.rows(schema.model_calls)
    assert (call.job, call.run_id) == ("triage", None)
    [group] = hub.data()["groups"]
    assert group["reason"] == "untriaged"
    assert group["title"] == "ERROR db down"
    assert (await hub.row(other)).verdict is None


async def test_an_assessed_issue_is_assessed_again_as_asked(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue(status="untriaged")
    hub.model.script(answer(summary="First."), answer(summary="Second.", action="mute_day"))
    await hub.assess(issue)
    assert await hub.assess(issue) == Assessed(None)
    row = await hub.row(issue)
    assert row.verdict["summary"] == "Second."
    assert row.verdict["action"] == "mute_day"
    assert hub.data(1)["groups"][0]["reason"] == "asked"


async def test_an_alert_from_an_assessment_queues_no_alert(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(answer("alert"))
    await hub.assess(issue)
    assert (await hub.row(issue)).severity == "alert"
    assert await hub.rows(schema.alert_queue) == []


async def test_an_issue_of_a_learning_source_is_sent_as_baseline_and_stays_held(
    hub: Hub,
) -> None:
    await hub.configure()
    source = await hub.seed.source("nas", first_read_ms=None)
    issue = await hub.issue(source=source, baseline=True)
    hub.model.script(answer("alert"))
    assert await hub.assess(issue) == Assessed(None)
    assert hub.data()["groups"][0]["reason"] == "baseline"
    assert (await hub.row(issue)).verdict["by"] == "model"
    assert await hub.rows(schema.alert_queue) == []


async def test_dry_run_sends_nothing(hub: Hub) -> None:
    await hub.configure(dry_run=True)
    issue = await hub.issue()
    found = await hub.assess(issue)
    assert found.refused == assess.REFUSED["dry_run"]
    assert hub.model.requests == []
    assert (await hub.row(issue)).verdict is None


async def test_no_provider_refuses(hub: Hub) -> None:
    issue = await hub.issue()
    found = await hub.assess(issue)
    assert found.refused == assess.REFUSED["no_provider"]
    assert hub.model.requests == []


async def test_a_reached_cap_refuses_and_sends_nothing(hub: Hub) -> None:
    await hub.configure(monthly_cap_usd=Decimal("1"))
    await hub.seed.call(hub.seed.now_ms - MIN, None, "reported", cost_micro=2_000_000)
    issue = await hub.issue()
    found = await hub.assess(issue)
    assert found.refused == assess.REFUSED["capped"]
    assert hub.model.requests == []


async def test_a_provider_failure_is_a_fixed_sentence_and_no_key_is_logged(
    hub: Hub, caplog: pytest.LogCaptureFixture
) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(Status(500))
    with caplog.at_level(logging.DEBUG):
        found = await hub.assess(issue)
    assert found.refused is not None and found.refused.endswith("Nothing was changed.")
    assert "(" not in found.refused
    assert KEY not in caplog.text
    assert (await hub.row(issue)).verdict is None


async def test_an_unusable_answer_twice_changes_nothing(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(Verdicts([]), Verdicts([]))
    found = await hub.assess(issue)
    assert found.refused == assess.UNUSABLE
    assert len(hub.model.requests) == 2
    assert (await hub.row(issue)).verdict is None


async def test_strict_hides_names_in_the_request_and_reveals_them_in_the_verdict(
    hub: Hub,
) -> None:
    await hub.configure(privacy="strict")
    issue = await hub.issue()
    # The source's name takes host-1, so the sample's host is host-2.
    hub.model.script(answer(summary="host-2 is down."))
    await hub.assess(issue)
    sent = json.dumps(hub.model.requests[0].json)
    assert "nas.example.org" not in sent and "host-2" in sent
    assert (await hub.row(issue)).verdict["summary"] == "nas.example.org is down."


async def test_a_missing_issue_is_refused(hub: Hub) -> None:
    await hub.configure()
    assert (await hub.assess(999_999)).refused == assess.NO_SUCH_ISSUE


async def test_two_assessments_of_one_issue_send_one_request(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.assessing.claim(issue)
    assert (await hub.assess(issue)).refused == ALREADY_ASSESSING
    assert hub.model.requests == []
    hub.assessing.release(issue)
    hub.model.script(answer())
    first, second = await asyncio.gather(hub.assess(issue), hub.assess(issue))
    assert sorted([first.refused or "", second.refused or ""]) == ["", ALREADY_ASSESSING]
    assert len(hub.model.requests) == 1


async def test_a_pass_that_settles_the_issue_meanwhile_wins(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(answer(summary="From the owner's request."))
    real = phase._attempt

    async def pass_writes_first(sender: Any, request: Any) -> Any:
        async with hub.engine.begin() as conn:
            await write_verdict(
                conn,
                issue,
                "untriaged",
                Verdict(
                    Severity.DIGEST,
                    Severity.DIGEST,
                    "From the pass.",
                    "",
                    "",
                    "model",
                    None,
                    "m",
                    Severity.DIGEST,
                ),
                reason="untriaged",
                baseline=False,
                now_ms=hub.seed.now_ms,
            )
        return await real(sender, request)

    monkeypatch.setattr(assess, "_attempt", pass_writes_first)
    assert await hub.assess(issue) == Assessed(None)
    assert (await hub.row(issue)).verdict["summary"] == "From the pass."
    events = [
        e
        for e in await hub.rows(schema.issue_events)
        if e.issue_id == issue and e.type == "verdict"
    ]
    assert len(events) == 1


async def test_it_works_over_an_openai_compatible_provider(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    fake_openai: FakeOpenAI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return OpenAIProvider(
            base_url=fake_openai.base_url, key=key, auth="bearer", capability="json_schema"
        )

    monkeypatch.setattr(assess, "build_provider", provider)
    hub = Hub(engine, box, Seed(engine, clock.now_ms), fake_openai)
    await hub.configure("openai")
    issue = await hub.issue()
    hub.model.script(answer(action="pin_digest"))
    assert await hub.assess(issue) == Assessed(None)
    assert (await hub.row(issue)).verdict["action"] == "pin_digest"


def test_a_refused_key_is_not_called_unreachable() -> None:
    sentence = assess.provider_refused("auth")
    assert "refused the key" in sentence and "reached" not in sentence
    assert "(auth)" not in sentence
    assert assess.provider_refused("unknown-kind").endswith("Nothing was changed.")


async def test_an_unexpected_failure_is_a_fixed_sentence_logged_by_its_type(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await hub.configure()
    issue = await hub.issue()

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a message that quotes ERROR db down at nas.example.org")

    monkeypatch.setattr(assess, "_attempt", broken)
    with caplog.at_level(logging.DEBUG):
        found = await hub.assess(issue)
    assert found.refused == assess.UNEXPECTED
    assert "RuntimeError" in caplog.text
    assert "nas.example.org" not in caplog.text
    assert hub.assessing.claim(issue)


async def test_a_busy_store_at_the_write_is_tried_once_more(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(answer())
    real = store_triage.write_verdict
    calls: list[int] = []

    async def busy_once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("UPDATE issues", {}, Exception("database is locked"))
        return await real(*args, **kwargs)

    monkeypatch.setattr(store_triage, "write_verdict", busy_once)
    assert await hub.assess(issue) == Assessed(None)
    assert len(calls) == 2
    assert (await hub.row(issue)).verdict["by"] == "model"


async def test_an_assessment_sends_the_topics_in_use_and_keeps_its_own(hub: Hub) -> None:
    await hub.configure()
    source = await hub.seed.source("nas")
    cache = await hub.seed.stream(source, "cache")
    other = await hub.seed.issue(source, cache, "ERROR cache gone", status="open")
    async with hub.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == other)
            .values(topic="Cache unavailable")
        )
    issue = await hub.issue(source=source)
    hub.model.script(answer())
    assert await hub.assess(issue) == Assessed(None)
    assert hub.data()["topics"] == ["Cache unavailable"]
    assert (await hub.row(issue)).topic == "A synthetic topic"


async def test_strict_hides_another_sources_name_in_a_topic(hub: Hub) -> None:
    await hub.configure(privacy="strict")
    elsewhere = await hub.seed.source("box-b")
    stream = await hub.seed.stream(elsewhere, "backup")
    await hub.seed.issue(
        elsewhere, stream, "ERROR backup failed", status="open", topic="Box-B backups failing"
    )
    hub.model.script(answer())
    await hub.assess(await hub.issue())
    assert not any("box-b" in topic.lower() for topic in hub.data()["topics"])


async def test_an_assessment_sends_the_recent_maintenance(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    now = hub.seed.now_ms
    [source] = [r.id for r in await hub.rows(schema.sources)]
    window = await hub.seed.insert(
        schema.maintenance_windows, start_ms=now - 40 * MIN, end_ms=now - 20 * MIN, limit_ms=now
    )
    await hub.seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=source,
        kind="docker_upgraded",
        at_ms=now - 40 * MIN,
        detected_ms=now - 40 * MIN,
        detail={"from": "1.1", "to": "1.2"},
    )
    hub.model.script(answer())
    assert await hub.assess(issue) == Assessed(None)
    [entry] = hub.data()["maintenance"]
    assert entry["what"] == "Docker upgraded 1.1 \u2192 1.2 on nas"


async def test_an_assessment_carries_the_issues_facts_and_stamps_them(hub: Hub) -> None:
    await hub.configure()
    source = await hub.seed.source("nas")
    issue = await hub.issue(source=source)
    stream = (await hub.row(issue)).stream_id
    other = await hub.seed.source("box")
    async with hub.engine.begin() as conn:
        for text, source_id, stream_id in (
            ("The app writes its cache at night.", source, stream),
            ("Backups run at 02:00 and are loud.", None, None),
            ("This other host is never on.", other, None),
        ):
            await facts_store.add(
                conn,
                text=text,
                source_id=source_id,
                stream_id=stream_id,
                now_ms=hub.seed.now_ms - DAY,
            )
    hub.model.script(answer())
    assert await hub.assess(issue) == Assessed(None)
    assert hub.data()["facts"] == [
        "The app writes its cache at night.",
        "Backups run at 02:00 and are loud.",
    ]
    stamped = {row.text: row.last_used_ms for row in await hub.rows(schema.facts)}
    assert stamped == {
        "The app writes its cache at night.": hub.seed.now_ms,
        "Backups run at 02:00 and are loud.": hub.seed.now_ms,
        "This other host is never on.": None,
    }


async def test_an_assessment_tells_of_the_earlier_times_and_records_what_was_given(
    hub: Hub,
) -> None:
    await hub.configure()
    now = hub.seed.now_ms
    issue = await hub.issue(first_seen_ms=now - 3 * DAY, status="returned")
    for kind, at_ms, detail in (
        ("alert_sent", now - 3 * DAY + MIN, {}),
        ("muted", now - 3 * DAY + 2 * MIN, {"by": "owner"}),
        ("resolved", now - 3 * DAY + 90 * MIN, {}),
        ("returned", now - 25 * MIN, {}),
    ):
        await hub.seed.insert(
            schema.issue_events, issue_id=issue, at_ms=at_ms, type=kind, detail=detail
        )
    hub.model.script(answer())
    assert await hub.assess(issue) == Assessed(None)
    [group] = hub.data()["groups"]
    assert group["before"] == {
        "episodes": 1,
        "alerted": 1,
        "muted": 1,
        "ignored": 0,
        "resolved_by_owner": 0,
        "cleared_alone": 1,
        "usual_minutes": 90,
        "this_time_minutes": 25,
    }
    assert (await hub.row(issue)).verdict["given"] == {"episodes": 1, "facts": 0}
