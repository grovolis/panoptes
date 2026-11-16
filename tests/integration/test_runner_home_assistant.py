"""Passes of the pipeline over the fake Home Assistant beside the fake Docker: both sources'
streams, events, issues and checkpoints, version changes, add-ons coming and going, the source's
own health findings, and how the sources are opened, added and removed."""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import TOKEN, FakeHomeAssistant
from panoptes.crypto import SecretBox, derive_key
from panoptes.db import schema
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import ConnectionLost, Source, SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.sources.local import TOKEN_UNREADABLE, URL_UNUSABLE, close_sources, open_sources
from panoptes.store import pipeline as store
from panoptes.store.model import set_model_settings
from panoptes.store.secrets import get_secret, put_secret
from panoptes.store.settings import PipelineSettings, set_setting
from panoptes.triage.request import BuiltRequest, StreamRef

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
OTHER_TOKEN = "test-ha-token-not-real-either"  # noqa: S105  (made up for the tests)
REPAIR = Observation(
    "repair:example_domain:example_issue",
    "A repair is open in Home Assistant",
    "A synthetic repair.",
    hard_rule=False,
)


class CheckedSource(HomeAssistantSource):
    """The Home Assistant source with findings about itself set by the test, as Task 4's checks
    will make them."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.found: list[Observation] = []
        self.failure: Exception | None = None

    async def health(self) -> list[Observation]:
        if self.failure is not None:
            raise self.failure
        return list(self.found)


def core_line(fake: FakeHomeAssistant, level: str, logger: str, text: str) -> str:
    # The time the fake gives the entry it is about to append.
    when = fake.now + timedelta(seconds=1)
    stamp = when.strftime("%Y-%m-%d %H:%M:%S.") + f"{when.microsecond // 1000:03d}"
    return f"{stamp} {level} (MainThread) [{logger}] {text}"


@dataclass
class World:
    engine: AsyncEngine
    ha: FakeHomeAssistant
    docker: FakeDocker
    docker_id: int
    ha_id: int
    source: CheckedSource
    sources: dict[int, Source]
    built: list[tuple[StreamRef, BuiltRequest]] = field(default_factory=list)
    # The pass's start, which the Home Assistant source dates lines without a time by.
    source_clock_ms: int = 0
    _clock_ns: int = 0

    @property
    def now_ms(self) -> int:
        # Past everything the fake has written, so that every line's time counts.
        return int(self.ha.now.timestamp() * 1000) + MIN

    async def run(self, *, dry_run: bool = False) -> RunSummary:
        now_ms = self.now_ms
        self.source_clock_ms = now_ms

        def keep(stream: StreamRef, built: BuiltRequest) -> None:
            self.built.append((stream, built))

        return await run_once(
            self.engine,
            self.sources,
            now_ms=now_ms,
            box=BOX,
            dry_run=dry_run,
            dry_run_sink=keep if dry_run else None,
        )

    def container(self, name: str, *lines: str) -> FakeContainer:
        number = len(self.docker.containers) + 1
        container = FakeContainer(id=f"{number:012x}" + "0" * 52, name=name)
        self.docker.add(container)
        self.log(container, *lines)
        return container

    def log(self, container: FakeContainer, *lines: str) -> None:
        start_ns = (self.now_ms - 10 * MIN) * 1_000_000
        self._clock_ns = max(self._clock_ns, start_ns)
        for text in lines:
            self._clock_ns += 1_000
            container.lines.append((self._clock_ns, False, text.encode()))

    async def rows(self, table: sa.Table, *where: Any) -> list[Any]:
        async with self.engine.connect() as conn:
            result = await conn.execute(sa.select(table).where(*where).order_by(table.c[0].name))
            return list(result)

    async def streams(self, source_id: int) -> dict[str, Any]:
        rows = await self.rows(schema.streams, schema.streams.c.source_id == source_id)
        return {row.key: row for row in rows}

    async def events_of(self, stream_id: int) -> int:
        hours = await self.rows(schema.stream_hours, schema.stream_hours.c.stream_id == stream_id)
        return sum(row.events for row in hours)

    async def issues(self, source_id: int) -> list[Any]:
        return await self.rows(schema.issues, schema.issues.c.source_id == source_id)

    async def source_row(self, source_id: int) -> Any:
        [row] = await self.rows(schema.sources, schema.sources.c.id == source_id)
        return row

    async def end_learning(self, source_id: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.update(schema.sources)
                .where(schema.sources.c.id == source_id)
                .values(learning_until_ms=0)
            )

    async def setting(self, key: str, value: object) -> None:
        async with self.engine.begin() as conn:
            await set_setting(conn, key, value)


@pytest.fixture
async def world(
    engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant
) -> AsyncIterator[World]:
    fake = fake_home_assistant
    docker = FakeDocker()
    docker_source = DockerSource(client_for(docker))
    created_ms = int(fake.now.timestamp() * 1000)
    async with engine.begin() as conn:
        docker_id = await store.ensure_local_source(conn, None, created_ms, 0)
        ha_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url=fake.base_url, token=TOKEN, now_ms=created_ms
        )
    holder: dict[str, World] = {}
    source = CheckedSource(
        fake.base_url,
        TOKEN,
        time_zone_fallback="UTC",
        settings=PipelineSettings(),
        clock=lambda: holder["world"].source_clock_ms * 1_000_000,
    )
    world = World(
        engine, fake, docker, docker_id, ha_id, source, {docker_id: docker_source, ha_id: source}
    )
    holder["world"] = world
    yield world
    await close_sources(world.sources)


async def test_a_pass_reads_home_assistant_beside_docker(world: World) -> None:
    world.container("app", "ERROR upstream timed out after 30s", "INFO request served")
    first = await world.run()
    assert first.errors == ()

    streams = await world.streams(world.ha_id)
    # A stopped add-on is not listed.
    assert set(streams) == {"core", "supervisor", "host", "addon:example_mqtt"}
    core = streams["core"]
    assert (core.container_id, core.image, core.image_id, core.log_driver) == (
        "core",
        "Home Assistant Core",
        "2026.11.1",
        "journal",
    )
    assert streams["addon:example_mqtt"].container_id == "addons/example_mqtt"
    assert all(row.checkpoint is not None and not row.gone for row in streams.values())
    for row in streams.values():
        assert await world.events_of(row.id) > 0, row.key
    [docker_stream] = (await world.streams(world.docker_id)).values()
    assert docker_stream.name == "app"
    assert docker_stream.checkpoint is not None

    ha_issues = await world.issues(world.ha_id)
    assert {issue.stream_id for issue in ha_issues if issue.kind == "log"} >= {core.id}
    assert any("Synthetic error" in issue.title for issue in ha_issues)
    assert len(await world.issues(world.docker_id)) == 1

    # Only what is new is read again.
    world.ha.journal("core").append(
        core_line(world.ha, "ERROR", "homeassistant.components.example_new", "Synthetic crash")
    )
    second = await world.run()
    assert second.errors == ()
    assert second.events_read == 1
    assert (await world.streams(world.ha_id))["core"].checkpoint != core.checkpoint
    third = await world.run()
    assert third.events_read == 0


async def test_learning_starts_when_the_source_is_added(world: World) -> None:
    row = await world.source_row(world.ha_id)
    added_ms = row.created_ms
    assert (row.kind, row.name, row.config, row.enabled) == (
        "home_assistant",
        "Home",
        {"url": world.ha.base_url},
        True,
    )
    assert row.learning_until_ms == added_ms + PipelineSettings().learning_days * DAY
    world.container("app", "ERROR upstream timed out after 30s")
    await world.run()
    assert {issue.during_learning for issue in await world.issues(world.ha_id)} == {True}
    assert {issue.during_learning for issue in await world.issues(world.docker_id)} == {False}


async def test_learning_lasts_the_days_set(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, "pipeline.learning_days", 5)
        source_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url="http://192.0.2.10:8123", token=TOKEN, now_ms=1_000
        )
        row = (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).one()
        assert await get_secret(conn, BOX, f"ha_token.{source_id}") == TOKEN
    assert row.learning_until_ms == 1_000 + 5 * DAY


async def test_a_version_change_is_recorded_as_updated_and_told_to_triage(world: World) -> None:
    await world.end_learning(world.ha_id)
    await world.run()
    world.ha.core.version = "2026.11.2"
    world.ha.addons["example_mqtt"].version = "1.1.0"
    world.ha.journal("core").append(
        core_line(world.ha, "ERROR", "homeassistant.components.example_new", "Synthetic crash")
    )
    async with world.engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=BOX)
    summary = await world.run(dry_run=True)
    assert summary.errors == ()

    streams = await world.streams(world.ha_id)
    changes = await world.rows(schema.stream_changes)
    by_stream = {(row.stream_id, row.kind): row.detail for row in changes}
    assert by_stream == {
        (streams["core"].id, "updated"): {"from": "2026.11.1", "to": "2026.11.2"},
        (streams["addon:example_mqtt"].id, "updated"): {"from": "1.0.0", "to": "1.1.0"},
    }
    assert streams["core"].image_id == "2026.11.2"

    told = [
        group
        for _, built in world.built
        for group in json.loads(built.request.data)["groups"]
        if "Synthetic crash" in json.dumps(group)
    ]
    assert told
    assert {(c["kind"], c["detail"]["from"], c["detail"]["to"]) for c in told[0]["changes"]} == {
        ("updated", "2026.11.1", "2026.11.2")
    }


async def test_an_addon_removed_is_gone_and_one_added_reads_only_the_first_read(
    world: World,
) -> None:
    await world.setting("pipeline.first_read_entries", 50)
    await world.run()
    world.ha.remove_addon("example_mqtt")
    # Seeded with a long history, of which only the first read is read.
    world.ha.add_addon("example_new", "Example new add-on")
    summary = await world.run()
    assert summary.errors == ()

    streams = await world.streams(world.ha_id)
    removed = streams["addon:example_mqtt"]
    assert removed.gone
    assert removed.last_error is None
    source = await world.source_row(world.ha_id)
    assert (source.last_error, source.unreachable_since_ms) == (None, None)
    assert not [i for i in await world.issues(world.ha_id) if i.key == "obs:unreachable"]

    added = streams["addon:example_new"]
    assert not added.gone
    assert 0 < await world.events_of(added.id) <= 51


async def test_a_health_finding_is_raised_for_the_source_and_clears(world: World) -> None:
    world.source.found = [REPAIR]
    first = await world.run()
    assert first.errors == ()
    [found] = [i for i in await world.issues(world.ha_id) if i.kind == "observation"]
    assert (found.key, found.stream_id, found.title, found.hard_rule) == (
        "obs:repair:example_domain:example_issue",
        None,
        "A repair is open in Home Assistant",
        False,
    )
    assert found.status in {"new", "untriaged"}

    # Still there: still open.
    await world.run()
    [still] = [i for i in await world.issues(world.ha_id) if i.kind == "observation"]
    assert still.status != "resolved"

    world.source.found = []
    await world.run()
    await world.run()
    [cleared] = [i for i in await world.issues(world.ha_id) if i.kind == "observation"]
    assert cleared.status == "resolved"


@pytest.mark.parametrize(
    "failure",
    [SourceUnreachable("Home Assistant cannot be reached."), ConnectionLost("Lost.")],
)
async def test_a_health_check_that_cannot_reach_the_source_makes_it_unreachable(
    world: World, failure: Exception
) -> None:
    world.source.found = [REPAIR]
    await world.run()
    world.source.failure = failure
    summary = await world.run()
    assert f"Home: {failure}" in summary.errors
    source = await world.source_row(world.ha_id)
    assert source.last_error == str(failure)
    assert source.unreachable_since_ms is not None
    # No news is not good news: the finding stays as it was.
    [repair] = [i for i in await world.issues(world.ha_id) if i.kind == "observation"]
    assert repair.clear_runs == 0


async def test_a_health_check_that_fails_otherwise_keeps_its_findings(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.source.found = [REPAIR]
    await world.run()
    world.ha.journal("core").append(
        core_line(world.ha, "ERROR", "homeassistant.components.example_new", "Synthetic crash")
    )
    world.source.failure = RuntimeError("a message that might quote a log line")
    with caplog.at_level(logging.ERROR):
        summary = await world.run()
    [error] = summary.errors
    assert error.startswith("Home: An unexpected error (RuntimeError)")
    assert "might quote" not in error
    # The logs are read all the same, and the source counts as reached.
    assert summary.events_read == 1
    source = await world.source_row(world.ha_id)
    assert source.last_error is None
    [repair] = [i for i in await world.issues(world.ha_id) if i.kind == "observation"]
    assert repair.clear_runs == 0


async def test_the_source_reads_the_settings_of_each_pass(world: World) -> None:
    await world.run()
    assert world.source.settings == PipelineSettings()
    await world.setting("pipeline.ha_expected_offline_label", "away")
    await world.run()
    assert world.source.settings.ha_expected_offline_label == "away"


# --- opening, adding and removing sources ---------------------------------------------------------


async def add(engine: AsyncEngine, url: str = "http://192.0.2.10:8123", **values: Any) -> int:
    async with engine.begin() as conn:
        source_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url=url, token=TOKEN, now_ms=1_000
        )
        if values:
            await conn.execute(
                sa.update(schema.sources).where(schema.sources.c.id == source_id).values(**values)
            )
    return source_id


async def test_every_enabled_source_is_opened_by_its_kind(engine: AsyncEngine) -> None:
    on = await add(engine)
    off = await add(engine, enabled=False)
    opened = await open_sources(engine, BOX, "unix:///var/run/docker.sock")
    try:
        async with engine.connect() as conn:
            local = await store.get_local_source(conn)
        assert local is not None
        assert set(opened) == {local.id, on}
        assert off not in opened
        assert isinstance(opened[local.id], DockerSource)
        assert isinstance(opened[on], HomeAssistantSource)
    finally:
        await close_sources(opened)

    without_docker = await open_sources(engine, BOX, None)
    try:
        assert set(without_docker) == {on}
    finally:
        await close_sources(without_docker)


@pytest.mark.parametrize("damage", ["other key", "missing"])
async def test_a_token_that_will_not_open_makes_the_source_unreachable(
    engine: AsyncEngine, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    source_id = await add(engine)
    async with engine.begin() as conn:
        if damage == "missing":
            await conn.execute(sa.delete(schema.secrets))
        else:
            other = SecretBox(derive_key("another synthetic key for the tests only"))
            await put_secret(conn, other, f"ha_token.{source_id}", TOKEN, 2_000)
    with caplog.at_level(logging.DEBUG):
        opened = await open_sources(engine, BOX, None)
        try:
            summary = await run_once(engine, opened, now_ms=10_000, box=BOX)
        finally:
            await close_sources(opened)
    assert summary.errors == (f"Home: {TOKEN_UNREADABLE}",)
    async with engine.connect() as conn:
        row = (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).one()
    assert row.last_error == TOKEN_UNREADABLE
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("config", [{"url": "http://[::1"}, {"url": 8123}, {}])
async def test_an_address_that_cannot_be_used_makes_the_source_unreachable(
    engine: AsyncEngine, config: dict[str, object]
) -> None:
    source_id = await add(engine, config=config)
    opened = await open_sources(engine, BOX, None)
    try:
        summary = await run_once(engine, opened, now_ms=10_000, box=BOX)
    finally:
        await close_sources(opened)
    assert summary.errors == (f"Home: {URL_UNUSABLE}",)
    async with engine.connect() as conn:
        row = (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).one()
    assert row.last_error == URL_UNUSABLE


async def test_the_token_is_replaced_sealed(engine: AsyncEngine) -> None:
    source_id = await add(engine)
    async with engine.begin() as conn:
        assert await store.replace_ha_token(conn, BOX, source_id, OTHER_TOKEN, 5_000)
        assert await get_secret(conn, BOX, f"ha_token.{source_id}") == OTHER_TOKEN
        local_id = await store.ensure_local_source(conn, None, 1_000, 1_000)
        assert not await store.replace_ha_token(conn, BOX, local_id, OTHER_TOKEN, 5_000)
        assert not await store.replace_ha_token(conn, BOX, 999, OTHER_TOKEN, 5_000)
        stored = (await conn.execute(sa.select(schema.secrets.c.value))).scalars().all()
    assert all(OTHER_TOKEN not in value and TOKEN not in value for value in stored)


async def test_removing_a_source_deletes_its_token_and_its_rows(world: World) -> None:
    world.source.found = [REPAIR]
    await world.run()
    async with world.engine.begin() as conn:
        assert await store.remove_source(conn, world.ha_id)
        assert await get_secret(conn, BOX, f"ha_token.{world.ha_id}") is None
        assert not await store.remove_source(conn, world.ha_id)
    assert await world.streams(world.ha_id) == {}
    assert await world.issues(world.ha_id) == []
    assert await world.rows(schema.sources, schema.sources.c.id == world.ha_id) == []
    # The other source is untouched.
    assert await world.rows(schema.sources, schema.sources.c.id == world.docker_id)


async def test_the_local_docker_source_cannot_be_removed(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        local_id = await store.ensure_local_source(conn, None, 1_000, 1_000)
        with pytest.raises(store.SourceKept):
            await store.remove_source(conn, local_id)
        assert await store.get_local_source(conn) is not None
