"""The words of a story, against the fake Anthropic API and a migrated database: a pass that tells
a story asks for them after its alerts, keeps them under each privacy level, and keeps the hub's
own words when no model can be had or its answer cannot be read."""

import itertools
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.server import RawText, Status, Truncated
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import stories
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting
from panoptes.store.triage import TIDY_FIRST
from panoptes.triage import phase, story_pass
from panoptes.triage.phase import DryRunSink
from panoptes.triage.request import BuiltRequest, StreamRef

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000
KEY = "synthetic-provider-key-0123456789abcdef"
REDACTOR = Redactor()


def words(title: str, cause: str, related: bool = True) -> RawText:
    return RawText(json.dumps({"title": title, "cause": cause, "related": related}))


async def always() -> bool:
    return True


@dataclass
class World:
    engine: AsyncEngine
    box: SecretBox
    docker: FakeDocker
    model: FakeAnthropic
    sources: dict[int, Source]
    source_id: int = 0
    built: list[BuiltRequest] = field(default_factory=list)
    _ids: Any = field(default_factory=lambda: itertools.count(1))

    async def configure(self, **changes: Any) -> None:
        async with self.engine.begin() as conn:
            await set_model_settings(
                conn, {"triage": {"preset": "anthropic"}} | changes, box=self.box
            )
            await put_secret(conn, self.box, key_name("anthropic"), KEY, 0)
            # The tidy-up's first run is not what these tests are about.
            await set_setting(conn, TIDY_FIRST, {"done": True, "attempts": 0})

    def add(self, name: str, at_ms: int, lines: Sequence[str]) -> FakeContainer:
        container = FakeContainer(id=f"{next(self._ids):012x}" + "0" * 52, name=name)
        self.docker.add(container)
        for n, text in enumerate(lines):
            container.lines.append(((at_ms + n) * 1_000_000, False, text.encode()))
        return container

    async def run(self, now_ms: int, *, sink: DryRunSink | None = None) -> RunSummary:
        return await run_once(
            self.engine,
            self.sources,
            now_ms=now_ms,
            box=self.box,
            dry_run_sink=sink,
            dry_run=sink is not None,
        )

    async def story(self) -> Any:
        async with self.engine.connect() as conn:
            return (await conn.execute(sa.select(schema.stories))).one()

    async def calls(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(await conn.execute(sa.select(schema.model_calls)))

    def story_data(self, index: int = 0) -> str:
        return self.model.data_of(self.model.story_requests[index].json)


@pytest.fixture
async def world(
    engine: AsyncEngine,
    box: SecretBox,
    fake_anthropic: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    docker = FakeDocker()
    source = DockerSource(client_for(docker))
    async with engine.begin() as conn:
        found = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind="docker_local",
                name="nas-a",
                config={},
                created_ms=T0 - 10 * DAY,
                first_read_ms=T0 - 7 * DAY,
                first_look_ms=T0 - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        source_id = int(found.scalar_one())
    w = World(engine, box, docker, fake_anthropic, {source_id: source}, source_id)

    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", provider)
    yield w
    await source.aclose()


def together(world: World) -> None:
    """Two issues on one host, the second naming the first's container: evidence of a chain."""
    world.add("app", T0 - 20 * MIN, ["ERROR could not reach the database at 10.0.0.7"])
    world.add("worker", T0 - 19 * MIN, ["ERROR pausing all queues: app is not answering"])


async def test_a_pass_that_tells_a_story_asks_for_its_words_after_its_alerts(
    world: World,
) -> None:
    await world.configure()
    together(world)
    world.model.script_story(
        words("The database went away for the app and the worker", "Both lost the database.")
    )
    summary = await world.run(T0)
    assert summary.errors == ()
    assert len(world.model.story_requests) == 1
    data = json.loads(world.story_data())
    assert [m["id"] for m in data["members"]] == ["m1", "m2"]
    assert data["rule"]["hosts"] == ["nas-a"]
    assert data["rule"]["evidence"] == "chain"
    story = await world.story()
    assert (story.title, story.cause, story.related) == (
        "The database went away for the app and the worker",
        "Both lost the database.",
        True,
    )
    assert (story.written_ms, story.written_members, story.tries) == (T0, 2, 0)
    calls = await world.calls()
    asked = [c for c in calls if c.job == "story"]
    assert len(asked) == 1 and asked[0].run_id == summary.run_id
    # Its cost is the run's, with triage's.
    assert summary.model_cost_micro == sum(c.cost_micro for c in calls)
    # Asked once: a later pass with nothing new asks nothing more.
    await world.run(T0 + 5 * MIN)
    assert len(world.model.story_requests) == 1


async def test_without_a_model_a_story_keeps_the_hubs_words(world: World) -> None:
    together(world)
    summary = await world.run(T0)
    assert summary.errors == ()
    assert world.model.story_requests == []
    story = await world.story()
    assert (story.title, story.written_ms, story.tries) == (None, None, 0)
    async with world.engine.connect() as conn:
        [view] = await stories.list_stories(conn, now_ms=T0)
    assert view.title == "2 issues began together on nas-a"


async def test_at_the_cap_nothing_is_sent_and_it_is_asked_again_after(world: World) -> None:
    await world.configure(monthly_cap_usd="0.01")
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
                cost_micro=10_000,
                cost_source="provider",
            )
        )
    together(world)
    await world.run(T0)
    assert world.model.story_requests == []
    assert (await world.story()).tries == 0
    await world.configure(monthly_cap_usd="10")
    await world.run(T0 + 5 * MIN)
    assert len(world.model.story_requests) == 1
    assert (await world.story()).title == "A synthetic story"


async def test_an_answer_that_cannot_be_read_counts_a_try_and_three_end_the_asking(
    world: World,
) -> None:
    await world.configure()
    together(world)
    world.model.script_story(RawText("nonsense"), Status(500), words("a\nb", "c"))
    summary = await world.run(T0)
    assert story_pass.UNREADABLE in summary.errors
    await world.run(T0 + 5 * MIN)
    await world.run(T0 + 10 * MIN)
    story = await world.story()
    assert (story.tries, story.title) == (3, None)
    await world.run(T0 + 15 * MIN)
    assert len(world.model.story_requests) == 3


async def test_an_answer_cut_short_at_the_limit_is_told_apart_and_counts_a_try(
    world: World,
) -> None:
    await world.configure()
    together(world)
    world.model.script_story(Truncated())
    summary = await world.run(T0)
    assert story_pass.CUT_SHORT in summary.errors
    assert story_pass.UNREADABLE not in summary.errors
    assert (await world.story()).tries == 1


async def test_under_strict_no_source_name_or_address_is_sent_and_the_words_are_put_back(
    world: World,
) -> None:
    await world.configure(privacy="strict")
    together(world)
    world.model.script_story(words("PLACEHOLDER", "Both lost the database."))
    summary = await world.run(T0)
    assert summary.errors == ()
    body = world.story_data()
    assert "nas-a" not in body and "10.0.0.7" not in body
    host = json.loads(body)["rule"]["hosts"][0]
    assert host.startswith("host-")
    # A second story on the same hub gets its own request, which the test answers with the
    # placeholder it was sent.
    world.add("cron", T0 + 40 * MIN, ["ERROR scheduler lost its lock"])
    world.add("mailer", T0 + 41 * MIN, ["ERROR mail queue stalled"])
    world.model.script_story(words(f"Trouble on {host}", "They share a host."))
    await world.run(T0 + 45 * MIN)
    async with world.engine.connect() as conn:
        titles = list(
            await conn.scalars(sa.select(schema.stories.c.title).order_by(schema.stories.c.id))
        )
    assert titles == ["PLACEHOLDER", "Trouble on nas-a"]


async def test_a_dry_run_reports_the_request_and_sends_nothing(world: World) -> None:
    await world.configure()
    together(world)
    kept: list[BuiltRequest] = []

    def sink(stream: StreamRef | None, built: BuiltRequest) -> None:
        kept.append(built)

    await world.run(T0, sink=sink)
    assert world.model.story_requests == []
    assert any("storyteller" in built.request.fixed for built in kept)
    assert (await world.story()).written_ms is None


async def test_words_the_model_says_are_unrelated_leave_the_hubs_own(world: World) -> None:
    await world.configure()
    together(world)
    world.model.script_story(words("Unrelated", "They only began together.", related=False))
    await world.run(T0)
    async with world.engine.connect() as conn:
        [view] = await stories.list_stories(conn, now_ms=T0)
    assert (view.title, view.cause) == ("2 issues began together on nas-a", None)


async def test_a_story_with_a_member_set_aside_is_asked_about_once(world: World) -> None:
    together(world)
    world.add("cron", T0 - 18 * MIN, ["ERROR scheduler lost the database"])
    await world.run(T0)
    async with world.engine.begin() as conn:
        members = list(await conn.scalars(sa.select(schema.story_members.c.issue_id)))
        assert len(members) == 3
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == max(members))
            .values(muted_until_ms=T0 + DAY)
        )
    await world.configure()
    world.model.script_story(words("Two lost the database", "Both lost it."))
    await world.run(T0 + 5 * MIN)
    await world.run(T0 + 10 * MIN)
    await world.run(T0 + 15 * MIN)
    assert len(world.model.story_requests) == 1
    assert len(json.loads(world.story_data())["members"]) == 2
    assert (await world.story()).written_members == 2


async def test_a_story_left_with_one_member_shown_is_not_asked_about(world: World) -> None:
    together(world)
    await world.run(T0)
    async with world.engine.begin() as conn:
        first = await conn.scalar(sa.select(sa.func.min(schema.story_members.c.issue_id)))
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == first)
            .values(muted_until_ms=T0 + DAY)
        )
    await world.configure()
    await world.run(T0 + 5 * MIN)
    assert world.model.story_requests == []


async def test_a_story_with_no_evidence_keeps_no_cause_and_no_causal_title(world: World) -> None:
    await world.configure()
    world.add("app", T0 - 20 * MIN, ["ERROR could not reach the database at 10.0.0.7"])
    world.add("worker", T0 - 19 * MIN, ["ERROR pausing all queues"])
    world.model.script_story(
        words("Queues paused because the app lost the database", "The app took the worker down.")
    )
    summary = await world.run(T0)
    assert summary.errors == ()
    assert json.loads(world.story_data())["rule"]["evidence"] is None
    story = await world.story()
    assert (story.title, story.cause, story.written_ms) == (None, None, T0)
    async with world.engine.connect() as conn:
        [view] = await stories.list_stories(conn, now_ms=T0)
    assert (view.link, view.title, view.cause) == (
        "related",
        "2 issues began together on nas-a",
        None,
    )
