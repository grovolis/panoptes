"""Passes of the pipeline under quiet hours, against the fake Docker and the fake Anthropic API:
the alerts they hold, what they resolve quietly once they end, and what they let out."""

import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

import fakes.server
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for, docker_ts
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.notify.alerts import plan_alerts
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store import quiet_hours
from panoptes.store import quiet_hours as quiet_hours_store
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting
from panoptes.triage import phase

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
# Midnight UTC on a Monday, so that the quiet hours below run from 02:00 to 03:00 of it.
DAY0 = 1_767_571_200_000
KEY = "synthetic-provider-key-0123456789abcdef"
ERROR = "ERROR the queue refused the connection"
_ids = itertools.count(1)


def at(hour: int, minute: int = 0, second: int = 0) -> int:
    return DAY0 + hour * H + minute * MIN + second * 1000


@dataclass
class World:
    engine: AsyncEngine
    box: SecretBox
    docker: FakeDocker
    source_id: int
    sources: dict[int, Source]

    def add(self, name: str) -> FakeContainer:
        return self.docker.add(FakeContainer(id=f"{next(_ids):012x}" + "0" * 52, name=name))

    async def run(self, now_ms: int, *, clean: bool = True, requested: bool = False) -> RunSummary:
        summary = await run_once(
            self.engine, self.sources, now_ms=now_ms, box=self.box, requested=requested
        )
        if clean:
            assert summary.errors == ()
        return summary

    async def rows(self, table: sa.Table, *where: Any) -> list[Any]:
        async with self.engine.connect() as conn:
            result = await conn.execute(sa.select(table).where(*where).order_by(*table.primary_key))
            return list(result)

    async def stream_id(self, name: str) -> int:
        [found] = await self.rows(schema.streams, schema.streams.c.name == name)
        return int(found.id)

    async def issue(self, key: str) -> Any:
        [found] = await self.rows(schema.issues, schema.issues.c.key == key)
        return found

    async def log_issue(self) -> Any:
        [found] = await self.rows(schema.issues, schema.issues.c.kind == "log")
        return found

    async def alerts(self) -> list[Any]:
        return await self.rows(schema.notifications, schema.notifications.c.kind == "alert")

    async def queued(self) -> set[int]:
        async with self.engine.connect() as conn:
            found = await conn.execute(sa.select(schema.alert_queue.c.issue_id))
            return {row.issue_id for row in found}

    async def covered(self, notification_id: int) -> set[int]:
        ni = schema.notification_issues.c
        found = await self.rows(schema.notification_issues, ni.notification_id == notification_id)
        return {row.issue_id for row in found}

    async def resolved(self, issue_id: int) -> list[Any]:
        e = schema.issue_events.c
        return await self.rows(schema.issue_events, e.issue_id == issue_id, e.type == "resolved")

    async def quiet_on(self, *, stream: str | None = None) -> int:
        scope: dict[str, int] = (
            {"stream_id": await self.stream_id(stream)}
            if stream is not None
            else {"source_id": self.source_id}
        )
        async with self.engine.begin() as conn:
            return await quiet_hours.add(
                conn,
                **scope,
                weekdays=quiet_hours.ALL_DAYS,
                start_minute=2 * 60,
                minutes=60,
                now_ms=at(0),
                origin="suggestion",
            )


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
        result = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind="docker_local",
                name="local",
                config={},
                created_ms=DAY0 - 10 * DAY,
                first_read_ms=DAY0 - 7 * DAY,
                first_look_ms=DAY0 - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        source_id = int(result.scalar_one())
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}}, box=box)
        await put_secret(conn, box, key_name("anthropic"), KEY, 0)
        await set_notification_settings(conn, {"digest_timezone": "UTC"})

    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    default = fakes.server.default_verdicts

    def alerting(data: str) -> str:
        return default(data).replace('"severity": "digest"', '"severity": "alert"')

    monkeypatch.setattr(phase, "build_provider", provider)
    monkeypatch.setattr(fakes.server, "default_verdicts", alerting)
    yield World(engine, box, docker, source_id, {source_id: source})
    await source.aclose()


def log(item: FakeContainer, at_ms: int, text: str = ERROR) -> None:
    item.lines.append((at_ms * 1_000_000, False, text.encode()))


async def _held_at_ten_past(world: World) -> tuple[FakeContainer, Any]:
    """A log issue on `app` that alerts at 02:10, inside the stream's quiet hours."""
    app = world.add("app")
    await world.run(at(1))
    await world.quiet_on(stream="app")
    log(app, at(2, 9))
    await world.run(at(2, 10))
    issue = await world.log_issue()
    assert issue.quiet_hours_id is not None
    return app, issue


async def test_an_issue_that_begins_in_quiet_hours_waits(world: World) -> None:
    _, issue = await _held_at_ten_past(world)

    assert issue.severity == "alert"
    assert issue.quiet_until_ms == at(3)
    assert await world.queued() == {issue.id}
    assert await world.alerts() == []


async def test_restored_hours_hold_the_first_read_of_their_stream(world: World) -> None:
    app = world.add("app")
    async with world.engine.begin() as conn:
        await store.add_pending_stream(
            conn,
            world.source_id,
            "app",
            "alert",
            [],
            [store.PendingQuietHours(quiet_hours.ALL_DAYS, 2 * 60, 60)],
        )
    log(app, at(2, 9))

    await world.run(at(2, 10))

    issue = await world.log_issue()
    assert issue.quiet_hours_id is not None
    assert issue.quiet_until_ms == at(3)
    assert await world.queued() == {issue.id}
    assert await world.alerts() == []


@pytest.mark.parametrize("scope", ["stream", "source"])
async def test_a_hard_rule_alerts_at_once(world: World, scope: str) -> None:
    app = world.add("app")
    await world.run(at(1))
    await world.quiet_on(stream="app" if scope == "stream" else None)
    # The count it rises from, read within the minutes a loop is counted over.
    await world.run(at(2, 5))

    app.restart_count = 3
    await world.run(at(2, 10))

    loop = await world.issue("obs:restart_loop")
    assert (loop.hard_rule, loop.quiet_hours_id, loop.quiet_until_ms) == (True, None, None)
    [alert] = await world.alerts()
    assert loop.id in await world.covered(alert.id)
    assert await world.queued() == set()


async def test_what_stopped_resolves_quietly(world: World) -> None:
    app, issue = await _held_at_ten_past(world)
    log(app, at(2, 19))
    await world.run(at(2, 20))

    await world.run(at(3, 1))

    resolved = await world.log_issue()
    assert resolved.status == "resolved"
    [event] = await world.resolved(issue.id)
    assert event.detail == {"by": "quiet_hours"}
    assert (resolved.quiet_hours_id, resolved.quiet_until_ms) == (None, None)
    assert await world.alerts() == []
    assert await world.queued() == set()
    # Counted on the hours, for the account of what they have done.
    async with world.engine.connect() as conn:
        [hours] = await quiet_hours_store.listing(conn)
    assert (hours.held, hours.stopped) == (1, 1)


async def test_what_still_stands_goes_out_as_an_ordinary_alert(world: World) -> None:
    app, issue = await _held_at_ten_past(world)
    log(app, at(2, 54))
    await world.run(at(2, 55))
    assert await world.alerts() == []

    await world.run(at(3, 1))

    assert (await world.log_issue()).status != "resolved"
    [alert] = await world.alerts()
    assert alert.title == "app: A synthetic problem."
    assert await world.covered(alert.id) == {issue.id}


async def test_the_end_falling_mid_pass_still_holds(world: World) -> None:
    _, issue = await _held_at_ten_past(world)

    tally = await plan_alerts(world.engine, at(3, 0, 30), quiet_ms=at(2, 59, 50))

    assert tally.errors == ()
    assert await world.queued() == {issue.id}
    assert await world.alerts() == []
    # Planned without a pass's start, it judges by its own time.
    await plan_alerts(world.engine, at(3, 0, 30))
    assert len(await world.alerts()) == 1


async def test_an_issue_beginning_again_outside_loses_its_link(world: World) -> None:
    app, issue = await _held_at_ten_past(world)
    await world.run(at(3, 1))
    assert (await world.log_issue()).status == "resolved"

    log(app, at(4, 59))
    await world.run(at(5))

    returned = await world.log_issue()
    assert returned.status != "resolved"
    assert (returned.quiet_hours_id, returned.quiet_until_ms) == (None, None)
    [alert] = await world.alerts()
    assert await world.covered(alert.id) == {issue.id}


async def test_a_window_wins(world: World) -> None:
    app, issue = await _held_at_ten_past(world)
    web = world.add("web")
    db = world.add("db")
    # The streams are known before web restarts, so that its restart is told as maintenance.
    log(app, at(2, 10, 30))
    await world.run(at(2, 11))

    # Found at 02:15, the restart opens a window from 02:10 to 02:30.
    web.started_at = docker_ts(at(2, 12) * 1_000_000)
    log(app, at(2, 14))
    await world.run(at(2, 15))

    linked = await world.log_issue()
    assert linked.maintenance_id is not None
    assert (linked.quiet_hours_id, linked.quiet_until_ms) == (None, None)

    # Beginning in both the open window and the quiet hours, it is the window's alone.
    log(db, at(2, 16))
    await world.run(at(2, 17))
    [both] = await world.rows(
        schema.issues,
        schema.issues.c.kind == "log",
        schema.issues.c.stream_id == await world.stream_id("db"),
    )
    assert both.maintenance_id == linked.maintenance_id
    assert (both.quiet_hours_id, both.quiet_until_ms) == (None, None)

    # Still going, so that the window's message has it to carry once it settles at 02:40.
    log(app, at(2, 34))
    log(db, at(2, 34))
    await world.run(at(2, 35))
    assert await world.alerts() == []
    await world.run(at(2, 40))

    [settled] = await world.alerts()
    assert issue.id in await world.covered(settled.id)
    [window] = await world.rows(schema.maintenance_windows)
    assert window.notification_id == settled.id


async def test_removing_quiet_hours_lets_the_alert_out(world: World) -> None:
    _, issue = await _held_at_ten_past(world)

    async with world.engine.begin() as conn:
        assert await quiet_hours.remove(conn, issue.quiet_hours_id)
    await world.run(at(2, 20))

    [alert] = await world.alerts()
    assert await world.covered(alert.id) == {issue.id}


async def test_a_stream_not_read_whole_is_let_out_not_resolved(world: World) -> None:
    app, issue = await _held_at_ten_past(world)
    async with world.engine.begin() as conn:
        await set_setting(conn, "pipeline.max_events_per_stream", 20)
    # The read at 03:01 stops at the cap, before now, so it says nothing of whether the error
    # still comes.
    for second in range(1, 101):
        log(app, at(2, 30) + second * 1000, "INFO heartbeat")

    summary = await world.run(at(3, 1))

    assert summary.truncated_streams >= 1
    [still] = await world.rows(schema.issues, schema.issues.c.id == issue.id)
    assert still.status != "resolved"
    assert (still.quiet_hours_id, still.quiet_until_ms) == (None, None)
    # With the flood the capped read raised, in the one message for the stream.
    [alert] = await world.alerts()
    assert issue.id in await world.covered(alert.id)

    # A whole read afterwards is past the hours, so it resolves nothing on their account.
    async with world.engine.begin() as conn:
        await set_setting(conn, "pipeline.max_events_per_stream", 50_000)
    summary = await world.run(at(3, 20))
    assert summary.truncated_streams == 0
    [later] = await world.rows(schema.issues, schema.issues.c.id == issue.id)
    assert later.status != "resolved"
    assert await world.resolved(issue.id) == []


async def test_a_source_not_read_after_the_hours_lets_the_alert_out(world: World) -> None:
    _, issue = await _held_at_ten_past(world)
    world.docker.transport_failure = "refuse"

    await world.run(at(3, 1), clean=False)

    [alert] = await world.alerts()
    assert issue.id in await world.covered(alert.id)
    [out] = await world.rows(schema.issues, schema.issues.c.id == issue.id)
    assert out.status != "resolved"
    assert (out.quiet_hours_id, out.quiet_until_ms) == (None, None)

    # Back and quiet since 02:10, it waits out the ordinary day.
    world.docker.transport_failure = None
    await world.run(at(3, 20))
    assert (await world.log_issue()).status != "resolved"
    await world.run(at(3, 30) + DAY)
    assert (await world.log_issue()).status == "resolved"
    [event] = await world.resolved(issue.id)
    assert event.detail == {}


async def test_observations_are_held_and_resolve_on_their_own(world: World) -> None:
    app = world.add("app")
    await world.run(at(1))
    await world.quiet_on(stream="app")

    app.status, app.exit_code = "exited", 1
    app.finished_at = docker_ts(at(2, 9) * 1_000_000)
    await world.run(at(2, 10))
    exited = await world.issue("obs:exited")
    assert (exited.severity, exited.quiet_until_ms) == ("alert", at(3))
    assert await world.queued() == {exited.id}

    app.status, app.exit_code = "running", 0
    await world.run(at(2, 50))
    await world.run(at(3, 1))

    assert (await world.issue("obs:exited")).status == "resolved"
    [event] = await world.resolved(exited.id)
    assert event.detail == {}
    assert await world.alerts() == []


async def test_passes_asked_for_never_count_a_check_clear(world: World) -> None:
    app = world.add("app")
    await world.run(at(1))
    await world.quiet_on(stream="app")
    app.status, app.exit_code = "exited", 1
    app.finished_at = docker_ts(at(2, 9) * 1_000_000)
    await world.run(at(2, 10))
    exited = await world.issue("obs:exited")
    assert await world.queued() == {exited.id}

    app.status, app.exit_code = "running", 0
    # Two clear passes asked for a minute apart, which would otherwise resolve the check and drop
    # the alert its quiet hours hold.
    await world.run(at(2, 11), requested=True)
    await world.run(at(2, 12), requested=True)
    still = await world.issue("obs:exited")
    assert still.status != "resolved" and still.clear_runs == 0
    assert await world.queued() == {exited.id}

    # The schedule's next pass is the first clear run, not the second.
    await world.run(at(2, 50))
    after = await world.issue("obs:exited")
    assert after.status != "resolved" and after.clear_runs == 1
    assert await world.queued() == {exited.id}
    await world.run(at(3, 1))
    assert (await world.issue("obs:exited")).status == "resolved"


async def test_a_pass_asked_for_still_opens_a_check_that_fails(world: World) -> None:
    app = world.add("app")
    await world.run(at(1))
    app.status, app.exit_code = "exited", 1
    app.finished_at = docker_ts(at(1, 9) * 1_000_000)
    await world.run(at(1, 10), requested=True)
    assert (await world.issue("obs:exited")).status != "resolved"
