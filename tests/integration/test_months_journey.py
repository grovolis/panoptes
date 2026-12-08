"""Milestone 6a's "done when", through the HTTP app on the test's clock, over the fake Docker with a
container crashing in a loop, the fake Anthropic API and a fake webhook that is both the notice
channel and the outside monitor: the heartbeat goes after a recorded pass of a healthy hub and
only then, three failed pings raise one notice, the nightly step copies the database and prunes
what is past keeping, `doctor` finds nothing wrong but the failed heartbeat, an upgrade takes its
copy first, and the monitor's address is in no body, log record or file."""

import asyncio
import logging
import shutil
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, KEY, Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.notify import FakeWebhook
from panoptes import doctor, process
from panoptes.api import app as app_module
from panoptes.api.app import hub_notifier
from panoptes.backup import list_backups, nightly_name
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.db.migrate import _config, head_revision, stored_revision, upgrade_to_head
from panoptes.digest.make import DigestState
from panoptes.digest.schedule import digest_zone
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.notify.heartbeat import Heartbeat
from panoptes.notify.notices import raise_notices
from panoptes.notify.notifier import STEP_GRACE_SECONDS, TICK_SECONDS
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.pipeline.scheduler import Scheduler
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.triage import phase
from panoptes.triage.dryrun import DryRunLog
from seed import watched as already_watched

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
GIB = 1024**3
KEY_TEXT = "test-key-not-real"
SECRET_PART = "test-heartbeat-not-real"  # noqa: S105  (made up for the tests)
CRASH = "ERROR cannot open /data/app.db: permission denied"
FAILING = "Heartbeat failing"


@pytest.fixture
def clock() -> Clock:
    # The Docker source holds back lines stamped ahead of the wall clock, so the journey runs
    # behind it, from the start of an hour at least two hours back, which leaves room for the
    # 90 minutes it spans.
    now_ms = time.time_ns() // 1_000_000 - 3 * H
    return Clock(now_ms - now_ms % H)


def zone_at_two(start_ms: int) -> str:
    """A fixed-offset zone in which `start_ms`, on the hour, is 02:00, so that 03:30 comes 90
    minutes into the journey whenever it runs."""
    offset = (2 - datetime.fromtimestamp(start_ms / 1000, UTC).hour) % 24
    if offset > 14:
        offset -= 24
    # The tz database's Etc zones name the offset with the opposite sign.
    return "UTC" if offset == 0 else f"Etc/GMT{-offset:+d}"


@pytest.fixture
def models(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(phase, "build_provider", build)
    monkeypatch.setattr(doctor, "build_provider", build)
    return fake_anthropic


class Passes:
    """The hub's schedule with the heartbeat after each pass, as the lifespan wires it, its
    sleeps ended by the test rather than by time."""

    def __init__(
        self,
        engine: AsyncEngine,
        sources: Mapping[int, Source],
        clock: Clock,
        after_pass: Callable[[RunSummary], Awaitable[None]],
    ) -> None:
        self.done: asyncio.Queue[RunSummary] = asyncio.Queue()
        self._sleepers: asyncio.Queue[asyncio.Future[None]] = asyncio.Queue()
        self._started = False

        async def run(
            engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
        ) -> RunSummary:
            return await run_once(
                engine, sources, now_ms=clock.now_ms, box=BOX, requested=requested
            )

        async def interval() -> int:
            async with engine.connect() as conn:
                return (await get_pipeline_settings(conn)).interval_seconds

        async def after(summary: RunSummary) -> None:
            await after_pass(summary)
            self.done.put_nowait(summary)

        self.scheduler = Scheduler(
            engine, sources, interval=interval, run=run, sleep=self._sleep, after_pass=after
        )

    async def _sleep(self, seconds: float) -> None:
        sleeper = asyncio.get_running_loop().create_future()
        self._sleepers.put_nowait(sleeper)
        await sleeper

    async def next(self) -> RunSummary:
        """The next pass, run to its end with the step after it."""
        if not self._started:
            self._started = True
            await self.scheduler.start()
        else:
            async with asyncio.timeout(5):
                sleeper = await self._sleepers.get()
            sleeper.set_result(None)
        async with asyncio.timeout(30):
            return await self.done.get()


async def forever(_seconds: float) -> None:
    # The notifier's loop is running, as the hub's is, but ticks only when the test ticks it.
    await asyncio.Event().wait()


def files_under(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


async def test_the_hub_runs_for_months(
    account: Owner,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
    docker: tuple[FakeDocker, DockerSource],
    models: FakeAnthropic,
    fake_webhook: FakeWebhook,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    fake, source = docker
    start_ms = clock.now_ms
    bodies: list[str] = []

    async def read(path: str) -> Any:
        r = await client.get(path)
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        return r.json()

    async def send(method: str, path: str, body: dict[str, Any], status: int = 200) -> Any:
        r = await client.request(method, path, json=body, headers=await csrf_headers(client))
        assert r.status_code == status, r.text
        bodies.append(r.text)
        return r.json() if r.content else None

    def at(minutes: float) -> None:
        clock.now_ms = start_ms + int(minutes * MIN)

    # The owner signs in, chooses the model for triage, a zone in which the journey starts at
    # 02:00, a webhook for notices only, and the outside monitor's address.
    assert (await sign_in(client, account)).status_code == 200
    async with engine.begin() as conn:
        # Watched for a while already, as the end-to-end test runs it.
        source_id = await already_watched(
            conn, await store.ensure_local_source(conn, None, start_ms), start_ms
        )
    await send("PATCH", "/api/settings/model", {"triage": {"preset": "anthropic"}})
    await send("PUT", "/api/settings/model/keys/anthropic", {"key": KEY_TEXT})
    zone = zone_at_two(start_ms)
    await send("PATCH", "/api/settings/notifications", {"digest_timezone": zone})
    await send(
        "POST",
        "/api/settings/notifications/channels",
        {
            "name": "Phone",
            "kind": "apprise",
            "alerts": False,
            "digest": False,
            "notices": True,
            "url": fake_webhook.url(),
        },
        status=201,
    )
    monitor = f"http://127.0.0.1:{fake_webhook.port}/ping/{SECRET_PART}?status=up"
    stored = await send("PUT", "/api/settings/heartbeat", {"url": monitor})
    assert stored["url_set"] is True and stored["last_ms"] is None

    # The hub's notifier and schedule, wired as the lifespan wires them.
    digest_state = DigestState()
    notifier = hub_notifier(
        engine,
        BOX,
        clock,
        DryRunLog(),
        database_path=settings.database_path,
        digest_state=digest_state,
        sleep=forever,
    )
    beat = Heartbeat(
        engine,
        BOX,
        clock=clock,
        healthy=lambda now: notifier.healthy(now) and not digest_state.failing,
    )
    passes = Passes(engine, {source_id: source}, clock, beat.after_pass)
    crasher = fake.add(FakeContainer(id="0c" * 32, name="crasher", status="exited", exit_code=1))

    async def tick() -> None:
        clock.advance(int(TICK_SECONDS * 1000))
        await notifier.tick()

    async def pass_at(minutes: float) -> RunSummary:
        """A pass after the crasher restarts three more times, each logging its error once."""
        at(minutes)
        crasher.restart_count += 3
        for n in range(3, 0, -1):
            crasher.lines.append(((clock.now_ms - n * 1_000) * 1_000_000, False, CRASH.encode()))
        return await passes.next()

    await notifier.start()
    try:
        # 1. A recorded pass of a healthy hub: one plain GET to the monitor.
        await tick()
        first = await pass_at(1)
        assert first.run_id is not None and first.errors == ()
        assert [p.path for p in fake_webhook.pings] == [f"/ping/{SECRET_PART}"]
        assert (await read("/api/settings/heartbeat"))["ok"] is True

        # 2. Another holder has the run lease: the pass touches nothing and nothing is sent.
        at(5)
        await tick()
        async with engine.begin() as conn:
            lease = {**process.identity(), "holder": "run-once", "expires_ms": clock.now_ms + MIN}
            await set_setting(conn, store.LEASE_KEY, lease)
        held = await pass_at(6)
        assert held.run_id is None
        assert len(fake_webhook.pings) == 1
        async with engine.begin() as conn:
            await conn.execute(
                sa.delete(schema.settings).where(schema.settings.c.key == store.LEASE_KEY)
            )

        # 3. A notifier step hangs. Past two ticks and the grace a step is given, the hub counts
        #    as unhealthy and the next pass, recorded as it is, sends no ping.
        entered = asyncio.Event()
        release = asyncio.Event()

        async def stuck(engine: AsyncEngine, now_ms: int) -> int:
            entered.set()
            await release.wait()
            return await raise_notices(engine, now_ms)

        monkeypatch.setattr(app_module, "raise_notices", stuck)
        at(10)
        hung = asyncio.create_task(notifier.tick())
        async with asyncio.timeout(5):
            await entered.wait()
        grace_ms = int((2 * TICK_SECONDS + STEP_GRACE_SECONDS) * 1000)
        clock.now_ms = start_ms + 10 * MIN + grace_ms + 1_000
        assert not notifier.healthy(clock.now_ms)
        unhealthy = await passes.next()
        assert unhealthy.run_id is not None
        assert len(fake_webhook.pings) == 1
        monkeypatch.setattr(app_module, "raise_notices", raise_notices)
        release.set()
        await hung
        assert notifier.healthy(clock.now_ms)

        # 4. The monitor answers 500 to three pings running: one "Heartbeat failing" notice
        #    reaches the channel, however often the notifier ticks after.
        fake_webhook.answer(500, 500, 500)
        for minutes in (25, 30, 35):
            at(minutes - 0.5)
            await tick()
            assert (await pass_at(minutes)).run_id is not None
        assert len(fake_webhook.pings) == 4
        assert fake_webhook.posts == []
        heartbeat = await read("/api/settings/heartbeat")
        assert heartbeat["ok"] is False
        assert heartbeat["problem"] == "The monitor answered with an error status."
        for _ in range(3):
            await tick()
        [notice] = fake_webhook.posts
        assert notice.body["title"] == FAILING
        assert "has not been able to reach your outside monitor" in notice.body["message"]

        # 5. At 03:30 in the digest's zone one tick writes the night's copy and housekeeps: a run
        #    from 100 days back goes, yesterday's stays.
        async with engine.begin() as conn:
            seeded = []
            for days in (100, 1):
                started = start_ms - days * DAY
                found = await conn.execute(
                    sa.insert(schema.runs)
                    .values(
                        started_ms=started,
                        finished_ms=started + 1_000,
                        events_read=0,
                        candidates=0,
                        patterns=0,
                        known_or_ignored=0,
                        new_issues=0,
                        truncated_streams=0,
                    )
                    .returning(schema.runs.c.id)
                )
                seeded.append(found.scalar_one())
        old_run, yesterdays_run = seeded
        at(89)
        await tick()
        assert [b for b in list_backups(settings.database_path) if b.kind == "nightly"] == []
        at(90)
        assert (
            datetime.fromtimestamp(clock.now_ms / 1000, digest_zone(zone)).strftime("%H:%M")
            == "03:30"
        )
        await notifier.tick()
        day = datetime.fromtimestamp(clock.now_ms / 1000, digest_zone(zone)).date()
        [nightly] = list_backups(settings.database_path)
        assert (nightly.kind, nightly.path.name) == ("nightly", nightly_name(day, head_revision()))
        async with engine.connect() as conn:
            kept = set((await conn.execute(sa.select(schema.runs.c.id))).scalars())
        assert old_run not in kept and yesterdays_run in kept
        assert {first.run_id, unhealthy.run_id} <= kept
        await tick()
        assert len(list_backups(settings.database_path)) == 1

        # 6. doctor over the same hub finds nothing wrong but the failed heartbeat.
        def connect(docker_host: str, *, own_hostname: str | None = None) -> DockerSource:
            return DockerSource(client_for(fake), own_hostname=own_hostname)

        monkeypatch.setattr(DockerSource, "connect", connect)
        usage = shutil.disk_usage("/")
        # Whatever the disk running the tests has free.
        monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=100 * GIB))
        watched = settings.model_copy(update={"docker_host": "unix:///fake.sock"})
        checks = await doctor.run_checks(watched, now_ms=clock.now_ms)
        rendered = doctor.render(checks)
        assert {c.name: c.status for c in checks if c.status != "ok"} == {"heartbeat": "warn"}, (
            rendered
        )
        assert {"backups", "model triage", "channel Phone", "heartbeat"} <= {
            c.name for c in checks
        }, rendered
        assert doctor.exit_code(checks) == 0
        bodies.append(rendered)
    finally:
        await notifier.stop()
        await passes.scheduler.stop()

    # 7. A copy of the database set back to revision 0012 takes its copy before it is upgraded.
    upgraded = settings.data_dir / "upgrade" / "panoptes.db"
    upgraded.parent.mkdir()
    with (
        closing(sqlite3.connect(settings.database_path)) as live,
        closing(sqlite3.connect(upgraded)) as copy,
    ):
        live.backup(copy)
    command.downgrade(_config(upgraded, KEY), "0012")
    assert stored_revision(upgraded) == "0012"
    upgrade_to_head(upgraded, KEY)
    assert stored_revision(upgraded) == head_revision()
    [before_upgrade] = list_backups(upgraded)
    assert before_upgrade.kind == "premigrate" and before_upgrade.revision == "0012"
    assert stored_revision(before_upgrade.path) == "0012"

    # 8. The monitor's address in no body read, no record logged at DEBUG and no file of the
    #    data directory, the database and its copies included, which hold it sealed.
    for path in ("/api/settings/heartbeat", "/api/dashboard", "/api/diagnostics"):
        await read(path)
    assert all(SECRET_PART not in body for body in bodies)
    assert SECRET_PART not in caplog.text
    assert all(SECRET_PART not in r.getMessage() for r in caplog.records)
    files = files_under(settings.data_dir)
    assert settings.database_path in files and nightly.path in files
    for found_file in files:
        assert SECRET_PART.encode() not in found_file.read_bytes(), found_file
