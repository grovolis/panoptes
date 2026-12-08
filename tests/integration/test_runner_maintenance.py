"""Passes of the pipeline that tell maintenance from what the hosts say of themselves: the events
a pass records, the windows they open and the issues those windows link."""

import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for, docker_ts
from fakes.home_assistant import TOKEN, FakeHomeAssistant
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.sources.local import close_sources
from panoptes.store import maintenance as maintenance_store
from panoptes.store import pipeline as store
from panoptes.store.settings import PipelineSettings, set_setting

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000
_ids = itertools.count(1)


def started(at_ms: int) -> str:
    return docker_ts(at_ms * 1_000_000)


def container(docker: FakeDocker, name: str) -> FakeContainer:
    return docker.add(FakeContainer(id=f"{next(_ids):012x}" + "0" * 52, name=name))


def log(item: FakeContainer, at_ms: int, text: str) -> None:
    item.lines.append((at_ms * 1_000_000, False, text.encode()))


@dataclass
class Hosts:
    engine: AsyncEngine
    alpha: FakeDocker
    beta: FakeDocker
    alpha_id: int
    beta_id: int
    sources: dict[int, Source]

    async def run(self, now_ms: int) -> RunSummary:
        return await run_once(self.engine, self.sources, now_ms=now_ms, box=BOX)

    async def rows(self, table: sa.Table, *where: Any) -> list[Any]:
        async with self.engine.connect() as conn:
            result = await conn.execute(sa.select(table).where(*where).order_by(table.c.id))
            return list(result)

    async def events(self) -> list[Any]:
        return await self.rows(schema.maintenance_events)

    async def issues(self, source_id: int) -> list[Any]:
        return await self.rows(schema.issues, schema.issues.c.source_id == source_id)

    async def facts(self, source_id: int) -> object:
        [row] = await self.rows(schema.sources, schema.sources.c.id == source_id)
        return row.facts


async def _docker_source(engine: AsyncEngine, kind: str, name: str) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind=kind,
                name=name,
                config={},
                created_ms=T0 - 10 * DAY,
                first_read_ms=T0 - 7 * DAY,
                first_look_ms=T0 - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        return int(result.scalar_one())


@pytest.fixture
async def hosts(engine: AsyncEngine) -> AsyncIterator[Hosts]:
    alpha, beta = FakeDocker(), FakeDocker()
    alpha_id = await _docker_source(engine, "docker_local", "alpha")
    beta_id = await _docker_source(engine, "docker_agent", "beta")
    sources: dict[int, Source] = {
        alpha_id: DockerSource(client_for(alpha)),
        beta_id: DockerSource(client_for(beta)),
    }
    yield Hosts(engine, alpha, beta, alpha_id, beta_id, sources)
    await close_sources(sources)


def four(docker: FakeDocker) -> list[FakeContainer]:
    return [container(docker, f"app{n}") for n in range(4)]


async def test_first_pass_after_migration_makes_no_event(hosts: Hosts) -> None:
    four(hosts.alpha)
    container(hosts.beta, "db")
    assert (await hosts.run(T0)).errors == ()
    assert await hosts.events() == []
    assert await hosts.rows(schema.maintenance_windows) == []
    # The facts are written all the same, so that the next pass can compare.
    assert await hosts.facts(hosts.alpha_id) == {"docker": "1.0.0", "kernel": "6.0.0-test"}


async def test_docker_upgrade_is_one_event_and_links_both_sources(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)

    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)
    hosts.alpha.server_version = "1.1.0"
    log(apps[0], T0 + 21 * MIN, "ERROR lost connection to the queue")
    log(db, T0 + 25 * MIN, "ERROR upstream refused the connection")
    assert (await hosts.run(T0 + 30 * MIN)).errors == ()

    [event] = await hosts.events()
    assert (event.kind, event.source_id, event.stream_id) == (
        "docker_upgraded",
        hosts.alpha_id,
        None,
    )
    assert event.at_ms == T0 + 20 * MIN
    assert event.detected_ms == T0 + 30 * MIN
    assert event.detail == {"from": "1.0.0", "to": "1.1.0", "containers": "4"}
    [alpha_issue] = await hosts.issues(hosts.alpha_id)
    [beta_issue] = await hosts.issues(hosts.beta_id)
    assert alpha_issue.maintenance_id == beta_issue.maintenance_id == event.window_id
    assert await hosts.facts(hosts.alpha_id) == {"docker": "1.1.0", "kernel": "6.0.0-test"}


async def test_single_restart_links_only_own_source(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)

    apps[1].started_at = started(T0 + 20 * MIN)
    log(apps[1], T0 + 21 * MIN, "ERROR lost connection to the queue")
    log(db, T0 + 22 * MIN, "ERROR upstream refused the connection")
    assert (await hosts.run(T0 + 30 * MIN)).errors == ()

    [event] = await hosts.events()
    assert (event.kind, event.source_id, event.at_ms) == (
        "container_restarted",
        hosts.alpha_id,
        T0 + 20 * MIN,
    )
    assert event.detail == {"name": "app1"}
    assert event.stream_id is not None
    [alpha_issue] = await hosts.issues(hosts.alpha_id)
    [beta_issue] = await hosts.issues(hosts.beta_id)
    assert alpha_issue.maintenance_id == event.window_id
    assert beta_issue.maintenance_id is None


async def test_crash_loop_holds_nothing(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    await hosts.run(T0)

    apps[2].started_at = started(T0 + 20 * MIN)
    apps[2].restart_count = 1
    assert (await hosts.run(T0 + 30 * MIN)).errors == ()
    assert await hosts.events() == []
    assert await hosts.rows(schema.maintenance_windows) == []


async def test_recreated_and_upgraded_containers_are_events(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    await hosts.run(T0)

    hosts.alpha.containers.pop(apps[0].id)
    moved = container(hosts.alpha, "app0")
    moved.created = started(T0 + 10 * MIN)
    moved.image_id = "sha256:" + "cd" * 32
    assert (await hosts.run(T0 + 30 * MIN)).errors == ()
    [event] = await hosts.events()
    assert (event.kind, event.at_ms) == ("container_upgraded", T0 + 10 * MIN)
    assert event.detail["name"] == "app0"


async def test_info_failure_keeps_facts_and_makes_no_event(hosts: Hosts) -> None:
    four(hosts.alpha)
    await hosts.run(T0)

    hosts.alpha.info_status = 403
    hosts.alpha.server_version = "1.1.0"
    # A failed read of the facts is not an error of the pass.
    assert (await hosts.run(T0 + 5 * MIN)).errors == ()
    assert await hosts.events() == []
    assert await hosts.facts(hosts.alpha_id) == {"docker": "1.0.0", "kernel": "6.0.0-test"}

    hosts.alpha.info_status = None
    await hosts.run(T0 + 10 * MIN)
    [event] = await hosts.events()
    assert (event.kind, event.at_ms) == ("docker_upgraded", T0 + 10 * MIN)


async def test_a_host_whose_facts_never_read_still_reports_a_cluster(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    hosts.alpha.info_status = 403
    await hosts.run(T0)
    assert await hosts.facts(hosts.alpha_id) is None

    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)
    assert (await hosts.run(T0 + 30 * MIN)).errors == ()

    [event] = await hosts.events()
    assert (event.kind, event.at_ms, event.detail) == (
        "docker_restarted",
        T0 + 20 * MIN,
        {"containers": "4"},
    )


async def test_streams_from_before_the_migration_make_no_event(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    await hosts.run(T0)
    # As a database migrated to 0019 holds them: no start time and no facts yet.
    async with hosts.engine.begin() as conn:
        await conn.execute(sa.update(schema.streams).values(started_ms=None))
        await conn.execute(sa.update(schema.sources).values(facts=None))
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)

    await hosts.run(T0 + 30 * MIN)

    assert await hosts.events() == []


async def test_late_detection_links_issues_seen_before(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)

    # Alpha is out of reach while beta logs the fallout of what alpha did.
    hosts.alpha.transport_failure = "refuse"
    log(db, T0 + 59 * MIN, "ERROR upstream refused the connection")
    await hosts.run(T0 + 60 * MIN)
    [beta_issue] = await hosts.issues(hosts.beta_id)
    assert beta_issue.maintenance_id is None

    hosts.alpha.transport_failure = None
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 58 * MIN + n * 5_000)
    hosts.alpha.kernel_version = "6.1.0-test"
    await hosts.run(T0 + 120 * MIN)

    [event] = await hosts.events()
    assert (event.kind, event.at_ms, event.detected_ms) == (
        "host_rebooted",
        T0 + 58 * MIN,
        T0 + 120 * MIN,
    )
    [beta_issue] = await hosts.issues(hosts.beta_id)
    assert beta_issue.maintenance_id == event.window_id


async def test_unreachable_source_records_no_maintenance(hosts: Hosts) -> None:
    four(hosts.alpha)
    await hosts.run(T0)
    hosts.alpha.transport_failure = "refuse"
    hosts.alpha.server_version = "1.1.0"
    await hosts.run(T0 + 5 * MIN)
    assert await hosts.events() == []
    assert await hosts.facts(hosts.alpha_id) == {"docker": "1.0.0", "kernel": "6.0.0-test"}


# --- Home Assistant ----------------------------------------------------------------------------


@dataclass
class Home:
    engine: AsyncEngine
    ha: FakeHomeAssistant
    ha_id: int
    source: HomeAssistantSource
    clock_ms: int = 0

    async def run(self) -> RunSummary:
        self.clock_ms = int(self.ha.now.timestamp() * 1000) + MIN
        return await run_once(self.engine, {self.ha_id: self.source}, now_ms=self.clock_ms, box=BOX)

    async def events(self) -> list[Any]:
        async with self.engine.connect() as conn:
            table = schema.maintenance_events
            return list(await conn.execute(sa.select(table).order_by(table.c.id)))


@pytest.fixture
async def home(engine: AsyncEngine, fake_home_assistant: FakeHomeAssistant) -> AsyncIterator[Home]:
    fake = fake_home_assistant
    created_ms = int(fake.now.timestamp() * 1000)
    async with engine.begin() as conn:
        ha_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url=fake.base_url, token=TOKEN, now_ms=created_ms
        )
    holder: dict[str, Home] = {}
    source = HomeAssistantSource(
        fake.base_url,
        TOKEN,
        time_zone_fallback="UTC",
        settings=PipelineSettings(),
        clock=lambda: holder["home"].clock_ms * 1_000_000,
    )
    home = Home(engine, fake, ha_id, source)
    holder["home"] = home
    yield home
    await source.aclose()


async def test_ha_update_is_event(home: Home) -> None:
    assert (await home.run()).errors == ()
    assert await home.events() == []
    home.ha.core.version = "2026.11.2"
    assert (await home.run()).errors == ()
    [event] = await home.events()
    assert (event.kind, event.source_id) == ("ha_updated", home.ha_id)
    assert event.detail == {"from": "2026.11.1", "to": "2026.11.2", "name": "Home Assistant Core"}
    assert event.stream_id is not None


async def test_ha_new_boot_is_event(home: Home) -> None:
    assert (await home.run()).errors == ()
    await home.run()
    assert await home.events() == []
    await home.ha.restart()
    await home.run()
    [event] = await home.events()
    assert (event.kind, event.stream_id, event.at_ms) == ("ha_rebooted", None, home.clock_ms)


async def test_an_event_found_days_late_links_nothing_from_days_before(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)

    hosts.alpha.transport_failure = "refuse"
    log(db, T0 + 59 * MIN, "ERROR upstream refused the connection")
    await hosts.run(T0 + 60 * MIN)

    # Back two days on, saying it rebooted just after it went out of reach.
    hosts.alpha.transport_failure = None
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 58 * MIN + n * 5_000)
    hosts.alpha.kernel_version = "6.1.0-test"
    detected = T0 + 2 * DAY
    await hosts.run(detected)

    [event] = await hosts.events()
    assert event.kind == "host_rebooted"
    [window] = await hosts.rows(schema.maintenance_windows)
    assert window.start_ms == detected - H - 2 * MIN
    [beta_issue] = await hosts.issues(hosts.beta_id)
    assert beta_issue.maintenance_id is None


async def test_a_failure_recording_maintenance_costs_one_sentence(
    hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)

    real = maintenance_store.record_events

    async def failing(conn: Any, source_id: int, *args: Any, **kwargs: Any) -> set[int]:
        if source_id == hosts.alpha_id:
            raise RuntimeError("synthetic")
        return await real(conn, source_id, *args, **kwargs)

    monkeypatch.setattr(maintenance_store, "record_events", failing)
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)
    log(apps[0], T0 + 21 * MIN, "ERROR lost connection to the queue")
    log(db, T0 + 22 * MIN, "ERROR upstream refused the connection")
    summary = await hosts.run(T0 + 30 * MIN)

    [error] = summary.errors
    assert error.startswith("alpha: ") and "RuntimeError" in error
    # The source's streams and issues were committed before, and the next source still read.
    streams = await hosts.rows(schema.streams, schema.streams.c.source_id == hosts.alpha_id)
    assert {s.started_ms for s in streams if s.name == "app0"} == {T0 + 20 * MIN}
    assert len(await hosts.issues(hosts.alpha_id)) == 1
    assert len(await hosts.issues(hosts.beta_id)) == 1
    assert await hosts.events() == []
    # The facts stayed as they were, with the transaction that failed.
    assert await hosts.facts(hosts.alpha_id) == {"docker": "1.0.0", "kernel": "6.0.0-test"}


async def _resolved_detail(hosts: Hosts, issue_id: int) -> list[Any]:
    return await hosts.rows(
        schema.issue_events,
        schema.issue_events.c.issue_id == issue_id,
        schema.issue_events.c.type == "resolved",
    )


async def _upgraded_with_fallout(hosts: Hosts) -> tuple[FakeContainer, int]:
    # The window runs to T0 + 45 min, since the upgrade is found at T0 + 30 min.
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)
    hosts.alpha.server_version = "1.1.0"
    log(db, T0 + 25 * MIN, "ERROR upstream refused the connection")
    await hosts.run(T0 + 30 * MIN)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.maintenance_id is not None
    return db, issue.id


async def test_stopped_fallout_resolves_after_grace(hosts: Hosts) -> None:
    _, issue_id = await _upgraded_with_fallout(hosts)

    await hosts.run(T0 + 55 * MIN)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status == "resolved"
    [event] = await _resolved_detail(hosts, issue_id)
    assert event.detail == {"by": "maintenance"}


async def test_fallout_seen_late_waits_grace_since_last_seen(hosts: Hosts) -> None:
    db, issue_id = await _upgraded_with_fallout(hosts)
    log(db, T0 + 50 * MIN, "ERROR upstream refused the connection")

    # Last seen at T0 + 52 min, the pass that read it, inside the window's grace.
    await hosts.run(T0 + 52 * MIN)
    await hosts.run(T0 + 61 * MIN + 59_000)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"

    await hosts.run(T0 + 62 * MIN)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status == "resolved"
    [event] = await _resolved_detail(hosts, issue_id)
    assert event.detail == {"by": "maintenance"}


async def test_fallout_still_happening_after_the_window_keeps_its_full_wait(
    hosts: Hosts,
) -> None:
    db, _ = await _upgraded_with_fallout(hosts)
    # Still logging after the window's end and grace (T0 + 55 min), so it is not the window's
    # fallout that stopped and keeps the ordinary wait however long it then stays quiet.
    log(db, T0 + 58 * MIN, "ERROR upstream refused the connection")
    await hosts.run(T0 + 60 * MIN)

    await hosts.run(T0 + 4 * H)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"


async def test_fallout_not_resolved_before_window_end_plus_grace(hosts: Hosts) -> None:
    await _upgraded_with_fallout(hosts)

    await hosts.run(T0 + 54 * MIN)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"


async def test_unlinked_issue_keeps_full_wait(hosts: Hosts) -> None:
    apps = four(hosts.alpha)
    db = container(hosts.beta, "db")
    await hosts.run(T0)
    log(db, T0 + 5 * MIN, "ERROR disk nearly full")
    await hosts.run(T0 + 10 * MIN)
    for n, app in enumerate(apps):
        app.started_at = started(T0 + 20 * MIN + n * 10_000)
    hosts.alpha.server_version = "1.1.0"
    await hosts.run(T0 + 30 * MIN)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.maintenance_id is None

    await hosts.run(T0 + 2 * H)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"


async def test_a_wait_that_ran_out_anyway_is_not_credited_to_maintenance(hosts: Hosts) -> None:
    _, issue_id = await _upgraded_with_fallout(hosts)

    await hosts.run(T0 + 30 * MIN + DAY)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status == "resolved"
    [event] = await _resolved_detail(hosts, issue_id)
    assert event.detail == {}


async def test_a_read_cut_short_does_not_resolve_fallout_early(hosts: Hosts) -> None:
    db, _ = await _upgraded_with_fallout(hosts)
    async with hosts.engine.begin() as conn:
        await set_setting(conn, "pipeline.max_events_per_stream", 20)
    # The read after a long silence stops at the cap, minutes after the window and before now,
    # so it says nothing about whether the error still comes.
    for second in range(1, 101):
        log(db, T0 + 46 * MIN + second * 1000, "INFO heartbeat")

    summary = await hosts.run(T0 + 70 * MIN)

    assert summary.truncated_streams >= 1
    [issue] = [i for i in await hosts.issues(hosts.beta_id) if i.maintenance_id is not None]
    assert issue.status != "resolved"


async def test_a_return_after_an_early_resolve_opens_the_issue_again(hosts: Hosts) -> None:
    db, issue_id = await _upgraded_with_fallout(hosts)
    await hosts.run(T0 + 55 * MIN)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status == "resolved"

    log(db, T0 + 56 * MIN, "ERROR upstream refused the connection")
    await hosts.run(T0 + 57 * MIN)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"
    kinds = [
        e.type
        for e in await hosts.rows(schema.issue_events, schema.issue_events.c.issue_id == issue_id)
    ]
    assert "returned" in kinds


async def test_a_return_outside_every_window_ends_the_link_and_keeps_the_full_wait(
    hosts: Hosts,
) -> None:
    db, issue_id = await _upgraded_with_fallout(hosts)
    await hosts.run(T0 + 55 * MIN)

    # The window ended at T0 + 45 min, so this line is nobody's fallout.
    log(db, T0 + 2 * H, "ERROR upstream refused the connection")
    await hosts.run(T0 + 2 * H + MIN)
    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"
    assert (issue.maintenance_id, issue.maintenance_alert) == (None, False)

    await hosts.run(T0 + 2 * H + 30 * MIN)

    [issue] = await hosts.issues(hosts.beta_id)
    assert issue.status != "resolved"
    resolved = await _resolved_detail(hosts, issue_id)
    assert [e.detail for e in resolved] == [{"by": "maintenance"}]
