"""Passes of the pipeline over the fake Home Assistant beside the fake Docker: both sources'
streams, events, issues and checkpoints, version changes, add-ons coming and going, the source's
own health findings, and how the sources are opened, added and removed."""

import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import (
    TOKEN,
    FakeHomeAssistant,
    config_entry,
    device,
    entity,
    repair,
    state,
    trace,
)
from panoptes.crypto import SecretBox, derive_key
from panoptes.db import schema
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import ConnectionLost, Source, SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.sources.ha_client import BAD_RESPONSE
from panoptes.sources.home_assistant import (
    CHECKS_STARTING,
    CHECKS_UNREADABLE,
    POSITION_LOST,
    HomeAssistantSource,
)
from panoptes.sources.local import TOKEN_UNREADABLE, URL_UNUSABLE, close_sources, open_sources
from panoptes.store import pipeline as store
from panoptes.store import quiet_hours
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
    """The Home Assistant source, whose findings about itself a test can set in place of its
    checks over the fake."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.found: list[Observation] | None = None
        self.failure: Exception | None = None

    async def health(self) -> list[Observation]:
        if self.failure is not None:
            raise self.failure
        if self.found is None:
            return await super().health()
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

        def keep(stream: StreamRef | None, built: BuiltRequest) -> None:
            # Triage's own requests; the topic tidy-up's have no stream.
            if stream is not None:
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

    async def watched(self, source_id: int) -> None:
        """The source has had its first read and its first look, long ago."""
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.update(schema.sources)
                .where(schema.sources.c.id == source_id)
                .values(first_read_ms=0, first_look_ms=0)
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
        docker_id = await store.ensure_local_source(conn, None, created_ms)
        # Watched long ago, as the Home Assistant source beside it is not.
        await conn.execute(
            sa.update(schema.sources)
            .where(schema.sources.c.id == docker_id)
            .values(first_read_ms=0, first_look_ms=0)
        )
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


def refuse_once(target: str, pattern: str) -> Callable[[str, str | None], bool]:
    """A 400 for the first request of `target` whose Range matches `pattern`, as a Supervisor
    whose connection to the journal is reset for a moment."""
    wanted = re.compile(pattern)
    refused: list[str] = []

    def refuse(asked: str, range_: str | None) -> bool:
        if refused or asked != target or not wanted.fullmatch(range_ or ""):
            return False
        refused.append(range_ or "")
        return True

    return refuse


def crash(world: World, n: int) -> str:
    return core_line(world.ha, "ERROR", "homeassistant.components.example_new", f"Crash {n}")


async def test_a_400_on_the_cursor_s_own_entry_reads_on_from_the_last_event_counted(
    world: World,
) -> None:
    assert (await world.run()).errors == ()
    core = (await world.streams(world.ha_id))["core"]
    world.ha.journal("core").append(crash(world, 1), crash(world, 2))
    world.ha.refuse_logs = refuse_once("core", r"entries=[^:]+:0:1")
    summary = await world.run()
    assert summary.errors == (f"Home, Home Assistant Core: {POSITION_LOST}",)
    # The tail is read again, but only what came after the last event counted is counted.
    assert summary.events_read == 2
    changes = await world.rows(schema.stream_changes)
    assert [(c.stream_id, c.kind) for c in changes] == [(core.id, "checkpoint_reset")]
    world.ha.journal("core").append(crash(world, 3))
    after = await world.run()
    assert (after.errors, after.events_read) == ((), 1)


async def test_a_journal_answering_404_neither_counts_as_read_nor_resolves_quietly(
    world: World,
) -> None:
    assert (await world.run()).errors == ()
    core = (await world.streams(world.ha_id))["core"]
    [held, *_] = await log_issues_of(world, "core")
    until = held.last_seen_ms + 20 * MIN
    async with world.engine.begin() as conn:
        hours = await quiet_hours.add(
            conn,
            stream_id=core.id,
            weekdays=quiet_hours.ALL_DAYS,
            start_minute=0,
            minutes=60,
            now_ms=held.last_seen_ms,
            origin="suggestion",
        )
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == held.id)
            .values(severity="alert", quiet_hours_id=hours, quiet_until_ms=until)
        )
        await conn.execute(sa.insert(schema.alert_queue).values(issue_id=held.id, queued_ms=0))
        await conn.execute(sa.delete(schema.stream_read_hours))
    world.ha.now += timedelta(minutes=30)
    world.ha.missing_logs.add("core")

    await world.run()

    [out] = await world.rows(schema.issues, schema.issues.c.id == held.id)
    assert out.status != "resolved"
    assert (out.quiet_hours_id, out.quiet_until_ms) == (None, None)
    alerts = await world.rows(schema.notifications, schema.notifications.c.kind == "alert")
    covered = await world.rows(schema.notification_issues)
    assert alerts
    assert held.id in {row.issue_id for row in covered}
    read = await world.rows(schema.stream_read_hours)
    assert core.id not in {row.stream_id for row in read}


WORDS = ("alpha", "bravo", "charlie", "delta", "echo")


def distinct_errors(world: World) -> list[str]:
    return [
        core_line(world.ha, "ERROR", f"homeassistant.components.example_{word}", f"{word} failed")
        for word in WORDS
    ]


async def log_issues_of(world: World, stream_key: str) -> list[Any]:
    stream = (await world.streams(world.ha_id))[stream_key]
    issues = await world.issues(world.ha_id)
    return [i for i in issues if i.kind == "log" and i.stream_id == stream.id]


async def too_many_problems(world: World) -> Any:
    [found] = [i for i in await world.issues(world.ha_id) if i.key == "obs:too_many_problems"]
    table = schema.issue_samples
    [detail] = [r.text for r in await world.rows(table, table.c.issue_id == found.id)]
    return found, detail


async def test_too_many_problems_says_log(world: World) -> None:
    await world.run()
    await world.setting("pipeline.max_new_issues_per_stream_run", 2)
    world.ha.journal("core").append(*distinct_errors(world))
    summary = await world.run()
    assert summary.problems_not_recorded == 3
    found, detail = await too_many_problems(world)
    assert found.title == "The log holds too many distinct problems"
    assert "for one log" in detail and "container" not in detail


async def test_first_read_raises_no_too_many_problems(world: World) -> None:
    await world.setting("pipeline.max_new_issues_per_stream_run", 2)
    world.ha.journal("core").append(*distinct_errors(world))
    summary = await world.run()
    assert summary.errors == ()
    assert len(await log_issues_of(world, "core")) == 2
    # What a first read could not record is still counted, in the run's funnel.
    assert summary.problems_not_recorded >= 3
    assert "obs:too_many_problems" not in {i.key for i in await world.issues(world.ha_id)}


async def test_read_after_lost_position_may_raise_too_many_problems(world: World) -> None:
    await world.run()
    await world.setting("pipeline.max_new_issues_per_stream_run", 2)
    world.ha.journal("core").append(*distinct_errors(world))
    world.ha.refuse_logs = refuse_once("core", r"entries=[^:]+:0:1")
    summary = await world.run()
    assert summary.errors == (f"Home, Home Assistant Core: {POSITION_LOST}",)
    found, _ = await too_many_problems(world)
    assert found.title == "The log holds too many distinct problems"


async def test_a_journal_that_keeps_refusing_is_the_stream_s_error_and_keeps_its_place(
    world: World,
) -> None:
    await world.run()
    core = (await world.streams(world.ha_id))["core"]
    world.ha.journal("core").append(crash(world, 1))
    world.ha.refuse_logs = lambda target, _: target == "core"
    for _ in range(2):
        summary = await world.run()
        assert f"Home, Home Assistant Core: {BAD_RESPONSE}" in summary.errors
        stored = (await world.streams(world.ha_id))["core"]
        assert (stored.checkpoint, stored.last_error) == (core.checkpoint, BAD_RESPONSE)
    # The other streams are read all the same.
    assert summary.events_read == 0
    world.ha.refuse_logs = None
    cleared = await world.run()
    assert (cleared.errors, cleared.events_read) == ((), 1)


async def test_a_400_after_the_cursor_was_checked_is_an_error_that_clears(world: World) -> None:
    await world.run()
    core = (await world.streams(world.ha_id))["core"]
    world.ha.journal("core").append(crash(world, 1))
    world.ha.refuse_logs = refuse_once("core", r"entries=:-1:1")
    summary = await world.run()
    assert summary.errors == (f"Home, Home Assistant Core: {BAD_RESPONSE}",)
    assert (await world.streams(world.ha_id))["core"].checkpoint == core.checkpoint
    again = await world.run()
    assert (again.errors, again.events_read) == ((), 1)


async def test_what_a_new_source_s_first_read_finds_is_its_baseline(world: World) -> None:
    row = await world.source_row(world.ha_id)
    assert (row.kind, row.name, row.config, row.enabled) == (
        "home_assistant",
        "Home",
        {"url": world.ha.base_url},
        True,
    )
    assert row.first_read_ms is None
    world.container("app", "ERROR upstream timed out after 30s")
    await world.run()
    # The first read lasts until the end of a later pass that reads the checks.
    assert (await world.source_row(world.ha_id)).first_read_ms is None
    assert {issue.baseline for issue in await world.issues(world.ha_id)} == {True}
    world.ha.now += timedelta(minutes=5)
    second = await world.run()
    assert (await world.source_row(world.ha_id)).first_read_ms == second.started_ms
    assert {issue.baseline for issue in await world.issues(world.docker_id)} == {False}


async def test_a_home_assistant_source_is_added_unread(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        source_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url="http://192.0.2.10:8123", token=TOKEN, now_ms=1_000
        )
        row = (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).one()
        assert await get_secret(conn, BOX, f"ha_token.{source_id}") == TOKEN
    assert (row.created_ms, row.first_read_ms, row.first_look_ms) == (1_000, None, None)


async def test_a_version_change_is_recorded_as_updated_and_told_to_triage(world: World) -> None:
    await world.watched(world.ha_id)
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


def healthy(fake: FakeHomeAssistant) -> None:
    fake.repairs = []
    fake.config_entries = [config_entry("entry0001", "example_mqtt_bridge", "Example broker")]
    fake.devices = [device("device0001", "Example lamp", ["entry0001"])]
    fake.entities = [entity("light.example_lamp", "device0001")]
    fake.labels = []
    fake.states = [state("light.example_lamp", "on")]
    fake.traces = []


def just_now(fake: FakeHomeAssistant) -> dict[str, str]:
    moment = fake.now.isoformat()
    return {"start": moment, "finish": moment}


async def observations(world: World) -> dict[str, Any]:
    return {i.key: i for i in await world.issues(world.ha_id) if i.kind == "observation"}


async def test_each_check_raises_an_observation_of_the_source_and_clears_once_fixed(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    fake.repairs = [repair("example_issue", domain="example_domain")]
    fake.config_entries.append(
        config_entry("entry0002", "example_heating", "Example heating", "setup_error")
    )
    fake.states = [state("light.example_lamp", "unavailable")]
    fake.traces = [
        trace("automation", "example_night", "run0001", "error", timestamp=just_now(fake)),
        trace("script", "example_scene", "run0002", "error", timestamp=just_now(fake)),
    ]
    # A device offline is reported once two passes running have found it.
    for _ in range(2):
        assert (await world.run()).errors == ()
    found = await observations(world)
    assert {key: (i.stream_id, i.hard_rule, i.title) for key, i in found.items()} == {
        "obs:repair:example_domain:example_issue": (
            None,
            False,
            "A repair is open in Home Assistant: example_domain, example_issue",
        ),
        "obs:integration:entry0002": (
            None,
            False,
            "An integration is not working in Home Assistant: Example heating",
        ),
        "obs:device_offline:device0001": (
            None,
            False,
            "A device is offline in Home Assistant: Example lamp",
        ),
        "obs:automation_error:example_night": (
            None,
            False,
            "An automation failed in Home Assistant: example_night",
        ),
        "obs:script_error:example_scene": (
            None,
            False,
            "A script failed in Home Assistant: example_scene",
        ),
    }

    # Each problem put right; the error runs stay in the traces, already told.
    fake.repairs[0]["ignored"] = True
    fake.config_entries[1]["state"] = "loaded"
    fake.states = [state("light.example_lamp", "on")]
    for _ in range(2):
        assert (await world.run()).errors == ()
    assert {key: i.status for key, i in (await observations(world)).items()} == dict.fromkeys(
        found, "resolved"
    )
    source = await world.source_row(world.ha_id)
    assert (source.last_error, source.unreachable_since_ms) == (None, None)


def sensors(fake: FakeHomeAssistant, count: int, entry_id: str, value: str) -> None:
    fake.devices += [device(f"dev{n:04d}", f"Example sensor {n}", [entry_id]) for n in range(count)]
    fake.entities += [entity(f"sensor.example_{n}", f"dev{n:04d}") for n in range(count)]
    fake.states += [state(f"sensor.example_{n}", value) for n in range(count)]


async def test_a_failed_integration_is_one_observation_not_one_for_each_of_its_devices(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    fake.config_entries.append(
        config_entry("entry0003", "example_zigbee", "Example coordinator", "setup_retry")
    )
    sensors(fake, 50, "entry0003", "unavailable")
    assert (await world.run()).errors == ()
    assert set(await observations(world)) == {"obs:integration:entry0003"}


async def test_a_bridge_down_is_one_observation_of_its_devices_that_clears_as_they_return(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    sensors(fake, 30, "entry0001", "unavailable")
    for _ in range(2):
        assert (await world.run()).errors == ()
    found = await observations(world)
    assert set(found) == {"obs:devices_offline:entry0001"}
    assert found["obs:devices_offline:entry0001"].title == (
        "Many devices of an integration are offline in Home Assistant: Example broker"
    )
    for record in fake.states:
        record["state"] = "on"
    for _ in range(2):
        assert (await world.run()).errors == ()
    assert [i.status for i in (await observations(world)).values()] == ["resolved"]


async def test_a_few_devices_of_one_entry_offline_are_each_their_own(world: World) -> None:
    fake = world.ha
    healthy(fake)
    sensors(fake, 3, "entry0001", "unavailable")
    await world.run()
    assert set(await observations(world)) == set()
    await world.run()
    assert set(await observations(world)) == {
        "obs:device_offline:dev0000",
        "obs:device_offline:dev0001",
        "obs:device_offline:dev0002",
    }


async def test_many_devices_offline_at_once_are_one_observation_after_two_passes(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    for n in range(40):
        entry_id = f"entry{n + 100:04d}"
        fake.config_entries.append(config_entry(entry_id, "example_plug", f"Example plug {n}"))
        fake.devices.append(device(f"plug{n:04d}", f"Example plug {n}", [entry_id]))
        fake.entities.append(entity(f"switch.example_plug_{n}", f"plug{n:04d}"))
        fake.states.append(state(f"switch.example_plug_{n}", "unavailable"))
    assert (await world.run()).errors == ()
    assert await observations(world) == {}
    assert (await world.run()).errors == ()
    found = await observations(world)
    assert set(found) == {"obs:devices_offline:all"}
    assert found["obs:devices_offline:all"].title == "Many devices are offline in Home Assistant"


async def test_no_device_is_reported_while_home_assistant_is_starting(world: World) -> None:
    fake = world.ha
    healthy(fake)
    fake.states = [state("light.example_lamp", "unavailable")]
    fake.core_state = "NOT_RUNNING"
    for _ in range(3):
        assert (await world.run()).errors == (f"Home: {CHECKS_STARTING}",)
    assert await observations(world) == {}
    fake.core_state = "RUNNING"
    await world.run()
    assert await observations(world) == {}
    await world.run()
    assert set(await observations(world)) == {"obs:device_offline:device0001"}


async def test_a_device_reported_offline_stays_open_while_home_assistant_restarts(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    fake.states = [state("light.example_lamp", "unavailable")]
    for _ in range(2):
        await world.run()
    [reported] = (await observations(world)).values()
    fake.core_state = "STARTING"
    for _ in range(2):
        assert (await world.run()).errors == (f"Home: {CHECKS_STARTING}",)
    fake.core_state = "RUNNING"
    for _ in range(3):
        assert (await world.run()).errors == ()
        [still] = (await observations(world)).values()
        assert (still.id, still.clear_runs) == (reported.id, 0)
        assert still.status not in ("resolved", "returned")
    events = await world.rows(schema.issue_events, schema.issue_events.c.issue_id == reported.id)
    assert not [e for e in events if e.type in ("resolved", "returned")]


async def test_what_a_check_found_is_redacted_before_it_is_stored(world: World) -> None:
    fake = world.ha
    healthy(fake)
    fake.config_entries[0].update(
        title="Broker password=not-a-real-password",
        state="setup_error",
        reason="Could not log in to mqtt://owner:not-a-real-password@192.0.2.20",
    )
    await world.run()
    [found] = (await observations(world)).values()
    samples = await world.rows(schema.issue_samples, schema.issue_samples.c.issue_id == found.id)
    stored = json.dumps([found.title, *(row.text for row in samples)])
    assert samples
    assert "not-a-real-password" not in stored
    assert found.title.startswith("An integration is not working in Home Assistant: Broker")


async def test_a_check_refused_keeps_the_findings_and_the_logs_are_still_read(
    world: World,
) -> None:
    await world.run()
    before = await observations(world)
    assert before
    world.ha.failing_commands = {"get_states"}
    world.ha.journal("core").append(
        core_line(world.ha, "ERROR", "homeassistant.components.example_new", "Synthetic crash")
    )
    summary = await world.run()
    assert summary.errors == (f"Home: {CHECKS_UNREADABLE}",)
    assert summary.events_read == 1
    source = await world.source_row(world.ha_id)
    assert (source.last_error, source.unreachable_since_ms) == (None, None)
    after = await observations(world)
    assert set(after) == set(before)
    assert {(i.status, i.clear_runs) for i in after.values()} <= {
        ("new", 0),
        ("open", 0),
        ("untriaged", 0),
    }


async def test_a_first_read_s_findings_never_alert_and_later_ones_are_new(
    world: World,
) -> None:
    fake = world.ha
    healthy(fake)
    fake.states = [state("light.example_lamp", "unavailable")]
    await world.run()
    # Reported only once found on two passes running, which the first read lasts for.
    assert await observations(world) == {}
    assert (await world.source_row(world.ha_id)).first_read_ms is None
    fake.now += timedelta(minutes=5)
    await world.run()
    [learnt] = (await observations(world)).values()
    assert learnt.baseline
    assert (await world.source_row(world.ha_id)).first_read_ms is not None
    assert await world.rows(schema.alert_queue) == []

    fake.now += timedelta(minutes=5)
    fake.devices.append(device("device0002", "Example heater", []))
    fake.entities.append(entity("climate.example_heater", "device0002"))
    fake.states.append(state("climate.example_heater", "unavailable"))
    await world.run()
    async with world.engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=BOX)
    summary = await world.run(dry_run=True)
    assert summary.errors == ()
    groups = [g for _, built in world.built for g in json.loads(built.request.data)["groups"]]
    heater = "A device is offline in Home Assistant: Example heater"
    assert [(g["kind"], g["reason"]) for g in groups if g["title"] == heater] == [
        ("observation", "new")
    ]


async def test_a_version_that_reads_as_empty_for_a_pass_keeps_the_last_known(
    world: World,
) -> None:
    await world.run()
    world.ha.core.version = ""
    assert (await world.run()).errors == ()
    assert (await world.streams(world.ha_id))["core"].image_id == "2026.11.1"
    assert await world.rows(schema.stream_changes) == []
    world.ha.core.version = "2026.11.2"
    await world.run()
    [change] = await world.rows(schema.stream_changes)
    assert (change.kind, change.detail) == ("updated", {"from": "2026.11.1", "to": "2026.11.2"})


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
    assert "might quote" not in caplog.text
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
        local_id = await store.ensure_local_source(conn, None, 1_000)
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
        local_id = await store.ensure_local_source(conn, None, 1_000)
        with pytest.raises(store.SourceKept):
            await store.remove_source(conn, local_id)
        assert await store.get_local_source(conn) is not None
