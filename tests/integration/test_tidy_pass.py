"""The topic tidy-up, against the fake Anthropic API and a migrated database: which passes send
it, what it merges, and what it leaves alone when it cannot be had."""

import itertools
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.server import RawText, Status, Verdicts
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.triage import MAX_TOPICS, TIDY_FIRST
from panoptes.triage import phase, tidy
from panoptes.triage.dryrun import DryRunReport
from panoptes.triage.request import BuiltRequest, StreamRef
from panoptes.triage.tidy import TidyTally, tidy_pass

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000
KEY = "synthetic-provider-key-0123456789abcdef"
REDACTOR = Redactor()


def merges(*pairs: tuple[str, str]) -> RawText:
    return RawText(json.dumps({"merges": [{"from": a, "into": b} for a, b in pairs]}))


def verdict(group: str, topic: str) -> dict[str, str]:
    return {
        "group": group,
        "severity": "alert",
        "summary": "A synthetic problem.",
        "cause": "A synthetic cause.",
        "next_step": "A synthetic next step.",
        "action": "none",
        "action_reason": "A synthetic reason.",
        "topic": topic,
    }


async def always() -> bool:
    return True


@dataclass
class World:
    engine: AsyncEngine
    box: SecretBox
    docker: FakeDocker
    model: FakeAnthropic
    sources: dict[int, Source]
    built: list[tuple[StreamRef | None, BuiltRequest]] = field(default_factory=list)
    _ids: Any = field(default_factory=lambda: itertools.count(1))
    _keys: Any = field(default_factory=lambda: itertools.count(1))
    _clock_ns: int = (T0 - 10 * MIN) * 1_000_000
    _hosts: dict[str, int] = field(default_factory=dict)

    async def configure(self, **changes: Any) -> None:
        async with self.engine.begin() as conn:
            await set_model_settings(
                conn, {"triage": {"preset": "anthropic"}} | changes, box=self.box
            )
            await put_secret(conn, self.box, key_name("anthropic"), KEY, 0)

    async def first_run(self, *, done: bool, attempts: int = 0) -> None:
        async with self.engine.begin() as conn:
            await set_setting(conn, TIDY_FIRST, {"done": done, "attempts": attempts})

    async def first_run_state(self) -> Any:
        async with self.engine.connect() as conn:
            raw = await conn.scalar(
                sa.select(sa.cast(schema.settings.c.value, sa.Text)).where(
                    schema.settings.c.key == TIDY_FIRST
                )
            )
        return None if raw is None else json.loads(raw)

    async def host(self, name: str) -> int:
        if name in self._hosts:
            return self._hosts[name]
        async with self.engine.begin() as conn:
            found = await conn.execute(
                sa.insert(schema.sources)
                .values(
                    kind="docker_local",
                    name=name,
                    config={},
                    created_ms=T0 - 10 * DAY,
                    learning_until_ms=T0 - 7 * DAY,
                )
                .returning(schema.sources.c.id)
            )
            self._hosts[name] = int(found.scalar_one())
        return self._hosts[name]

    async def issue(
        self,
        host: str,
        topic: str,
        *,
        title: str = "sensor <id> unavailable",
        status: str = "open",
        last_seen_ms: int = T0 - MIN,
        kind: str = "log",
        key: str | None = None,
    ) -> int:
        source_id = await self.host(host)
        async with self.engine.begin() as conn:
            found = await conn.execute(
                sa.insert(schema.issues)
                .values(
                    source_id=source_id,
                    kind=kind,
                    key=key or f"log:synthetic-{next(self._keys)}",
                    title=title,
                    status=status,
                    first_seen_ms=T0 - DAY,
                    last_seen_ms=last_seen_ms,
                    count=3,
                    episode_started_ms=T0 - DAY,
                    returns=[],
                    topic=topic,
                )
                .returning(schema.issues.c.id)
            )
            return int(found.scalar_one())

    async def topic_of(self, issue_id: int) -> str | None:
        async with self.engine.connect() as conn:
            topic: str | None = await conn.scalar(
                sa.select(schema.issues.c.topic).where(schema.issues.c.id == issue_id)
            )
            return topic

    async def tidy(
        self,
        new_topics: Sequence[str] = (),
        *,
        dry_run: bool = False,
        sink: bool = False,
        renew: Any = always,
    ) -> TidyTally:
        async with self.engine.connect() as conn:
            settings = await get_pipeline_settings(conn)

        def keep(stream: StreamRef | None, built: BuiltRequest) -> None:
            self.built.append((stream, built))

        return await tidy_pass(
            self.engine,
            self.box,
            now_ms=T0,
            run_id=None,
            new_topics=new_topics,
            settings=settings,
            redactor=REDACTOR,
            dry_run_sink=keep if sink else None,
            dry_run=dry_run,
            renew=renew,
        )

    def add(self, name: str, lines: Sequence[str]) -> FakeContainer:
        container = FakeContainer(id=f"{next(self._ids):012x}" + "0" * 52, name=name)
        self.docker.add(container)
        for text in lines:
            self._clock_ns += 1_000
            container.lines.append((self._clock_ns, False, text.encode()))
        return container

    async def run(self, now_ms: int) -> RunSummary:
        return await run_once(self.engine, self.sources, now_ms=now_ms, box=self.box)

    def tidy_data(self, index: int = 0) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(
            self.model.data_of(self.model.tidy_requests[index].json)
        )
        return result


@pytest.fixture
async def world(
    engine: AsyncEngine,
    box: SecretBox,
    fake_anthropic: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    docker = FakeDocker()
    source = DockerSource(client_for(docker))
    w = World(engine, box, docker, fake_anthropic, {})
    w.sources[await w.host("local")] = source

    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", provider)
    yield w
    await source.aclose()


async def test_two_topics_named_in_one_pass_merge_before_alerts(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    world.add("office", ["ERROR office humidity sensor unavailable"])
    world.add("hall", ["ERROR hall humidity sensor unavailable"])
    world.model.script(
        Verdicts([verdict("g1", "Office humidity sensor unavailable")]),
        Verdicts([verdict("g1", "Humidity sensors unavailable")]),
    )
    # The new topics are sent in order, whatever order the requests came back in.
    world.model.script_tidy(merges(("t2", "t1")))
    s = await world.run(T0)
    assert s.errors == ()
    assert [entry["topic"] for entry in world.tidy_data()["new"]] == [
        "Humidity sensors unavailable",
        "Office humidity sensor unavailable",
    ]
    async with world.engine.connect() as conn:
        topics = (await conn.execute(sa.select(schema.issues.c.topic))).scalars().all()
        alerts = (
            await conn.execute(
                sa.select(schema.notifications).where(schema.notifications.c.kind == "alert")
            )
        ).all()
    assert topics == ["Humidity sensors unavailable"] * 2
    # One problem on two streams, so one message.
    assert len(alerts) == 1
    # The tidy-up's call is the run's, and its cost is in the run's.
    async with world.engine.connect() as conn:
        calls = (await conn.execute(sa.select(schema.model_calls))).all()
        run = (await conn.execute(sa.select(schema.runs))).one()
    assert len(calls) == 3 and {c.run_id for c in calls} == {s.run_id}
    assert run.model_cost_micro == sum(c.cost_micro for c in calls) == s.model_cost_micro


async def test_no_new_topic_sends_nothing(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    await world.issue("nas-a", "Backups failing")
    tally = await world.tidy([])
    assert tally == TidyTally(0, 0, (), ())
    assert world.model.tidy_requests == []


async def test_a_new_topic_is_asked_about_with_the_open_ones(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    old = await world.issue("nas-a", "Backups failing", title="restic: snapshot <hex> failed")
    new = await world.issue("box-b", "Daily backup failure", title="backrest: backup failed")
    # An observation of a source as a whole joins no topic and is never sent.
    await world.issue(
        "box-b",
        "Host unreachable",
        title="unreachable",
        kind="observation",
        key="obs:unreachable",
    )
    world.model.script_tidy(merges(("t1", "t2")))
    tally = await world.tidy(["Daily backup failure"])
    assert tally.errors == () and tally.merged == 1 and len(tally.calls) == 1
    data = world.tidy_data()
    assert data["new"] == [
        {"id": "t1", "topic": "Daily backup failure", "example": "backrest: backup failed"}
    ]
    assert data["open"] == [
        {"id": "t2", "topic": "Backups failing", "example": "restic: snapshot <hex> failed"}
    ]
    assert await world.topic_of(new) == await world.topic_of(old) == "Backups failing"


async def test_first_run_sends_every_open_topic_in_batches(world: World) -> None:
    await world.configure()
    count = MAX_TOPICS + 15
    for n in range(count):
        await world.issue("nas-a", f"Synthetic problem {n}", last_seen_ms=T0 - (n + 1) * MIN)
    tally = await world.tidy([])
    assert tally.errors == ()
    assert len(world.model.tidy_requests) == 2 == len(tally.calls)
    sent = [entry["topic"] for i in range(2) for entry in world.tidy_data(i)["new"]]
    assert sorted(sent) == sorted(f"Synthetic problem {n}" for n in range(count))
    assert await world.first_run_state() == {"done": True, "attempts": 1}
    await world.tidy([])
    assert len(world.model.tidy_requests) == 2


async def test_first_run_gives_up_after_three_attempts(world: World) -> None:
    await world.configure()
    await world.issue("nas-a", "Backups failing")
    await world.issue("box-b", "Daily backup failure")
    world.model.script_tidy(Status(500), Status(500), Status(500))
    errors: list[str] = []
    for attempt in range(1, 4):
        tally = await world.tidy([])
        errors += tally.errors
        assert await world.first_run_state() == {"done": attempt == 3, "attempts": attempt}
    assert len(errors) == 3 and len(set(errors)) == 1
    await world.tidy([])
    assert len(world.model.tidy_requests) == 3


async def test_unreadable_answer_merges_nothing(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    first = await world.issue("nas-a", "Backups failing")
    second = await world.issue("box-b", "Daily backup failure")
    world.model.script_tidy(RawText("nonsense"))
    tally = await world.tidy(["Daily backup failure"])
    assert tally.errors == (tidy.UNREADABLE,) and tally.merged == 0
    assert len(tally.calls) == 1 and tally.cost_micro > 0
    assert await world.topic_of(first) == "Backups failing"
    assert await world.topic_of(second) == "Daily backup failure"


async def test_a_capped_month_sends_nothing_and_says_so(world: World) -> None:
    await world.configure(monthly_cap_usd="0.01")
    # Spent to just under the cap, so that the gate is open and the reservation is refused.
    async with world.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.model_calls).values(
                at_ms=T0 - MIN,
                job="triage",
                preset="anthropic",
                model="claude-haiku-5-5",
                outcome="ok",
                input_tokens=0,
                output_tokens=0,
                cache_read_tokens=0,
                cache_write_tokens=0,
                cost_micro=9_999,
                cost_source="provider",
            )
        )
    await world.first_run(done=True)
    await world.issue("nas-a", "Backups failing")
    tally = await world.tidy(["Backups failing"])
    assert tally.errors == (tidy.CAPPED,) and tally.calls == ()
    assert world.model.tidy_requests == []


async def test_dry_run_sends_nothing_and_reports_the_request(world: World) -> None:
    await world.configure()
    await world.issue("nas-a", "Backups failing")
    tally = await world.tidy([], dry_run=True, sink=True)
    assert tally.errors == () and tally.calls == ()
    assert world.model.tidy_requests == []
    [(stream, built)] = world.built
    assert stream is None and built.request.fixed == tidy.FIXED
    # Nothing was tried, so the first run is still to come.
    assert await world.first_run_state() is None
    report = DryRunReport()
    report(stream, built)
    text = report.text()
    assert "Every tidy-up request begins with this" in text
    assert "the topic tidy-up" in text and "Backups failing" in text
    assert report.as_json()["requests"][0]["job"] == "tidy-up"


async def test_merge_rewrites_resolved_issues_too(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    await world.issue("nas-a", "Backups failing")
    await world.issue("box-b", "Daily backup failure")
    resolved = await world.issue("box-b", "daily backup FAILURE", status="resolved")
    world.model.script_tidy(merges(("t1", "t2")))
    tally = await world.tidy(["Daily backup failure"])
    assert tally.merged == 2
    assert await world.topic_of(resolved) == "Backups failing"


async def test_nothing_is_merged_once_the_lease_is_lost(world: World) -> None:
    await world.configure()
    await world.first_run(done=True)
    await world.issue("nas-a", "Backups failing")
    second = await world.issue("box-b", "Daily backup failure")
    world.model.script_tidy(merges(("t1", "t2")))
    held = iter([True, False])

    async def renew() -> bool:
        return next(held)

    tally = await world.tidy(["Daily backup failure"], renew=renew)
    assert tally.merged == 0 and tally.errors == (tidy.TAKEN_OVER,)
    assert await world.topic_of(second) == "Daily backup failure"


async def test_strict_hides_the_names_and_merges_the_stored_topics(world: World) -> None:
    await world.configure(privacy="strict")
    await world.first_run(done=True)
    await world.issue("nas-a", "NAS-A backups failing", title="backup to nas-a.lan failed")
    second = await world.issue("box-b", "Daily backup failure")
    world.model.script_tidy(merges(("t1", "t2")))
    tally = await world.tidy(["Daily backup failure"])
    assert tally.errors == ()
    sent = json.dumps(world.tidy_data())
    assert "nas-a" not in sent.lower()
    assert await world.topic_of(second) == "NAS-A backups failing"


async def test_the_key_is_in_no_request_body_or_log(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await world.configure()
    await world.issue("nas-a", "Backups failing")
    world.model.script_tidy(Status(401))
    tally = await world.tidy([])
    assert len(tally.errors) == 1
    [request] = world.model.tidy_requests
    assert request.headers["x-api-key"] == KEY
    assert KEY not in json.dumps(request.json)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(KEY not in sentence for sentence in tally.errors)
