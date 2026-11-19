import asyncio
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.notify import FakeWebhook
from panoptes import process
from panoptes.api.app import create_app
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.notify.message import Message, Section
from panoptes.notify.notifier import Notifier
from panoptes.pipeline import scheduler as scheduler_module
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import RunSummary
from panoptes.pipeline.scheduler import Scheduler
from panoptes.sources.base import LogBatch, LogRead, Source, StreamInfo
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import LocalRuns
from panoptes.store.notify import Assignment, add_channel, create_notification
from panoptes.store.pipeline import ensure_local_source
from panoptes.store.settings import set_setting


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


class FakeClock:
    """Stands in for asyncio.sleep: each sleep lasts until the test moves the clock on."""

    def __init__(self) -> None:
        self.slept: list[float] = []
        self._sleepers: list[asyncio.Future[None]] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        sleeper = asyncio.get_running_loop().create_future()
        self._sleepers.append(sleeper)
        await sleeper

    async def advance(self) -> None:
        await settle()
        assert self._sleepers, "nothing is waiting for the clock"
        self._sleepers.pop(0).set_result(None)
        await settle()


def summary(run_id: int | None = 1, errors: tuple[str, ...] = ()) -> RunSummary:
    return RunSummary(run_id, 0, 0, 0, 0, 0, 0, 0, 0, errors)


RunFn = Callable[[AsyncEngine, Mapping[int, Source]], Awaitable[RunSummary]]


IntervalFn = Callable[[], Awaitable[int]]


def every(seconds: int) -> IntervalFn:
    async def interval() -> int:
        return seconds

    return interval


def scheduler(
    engine: AsyncEngine, run: RunFn, clock: FakeClock, interval: IntervalFn | None = None
) -> Scheduler:
    return Scheduler(engine, {}, interval=interval or every(60), run=run, sleep=clock.sleep)


async def test_scheduler_runs_at_start_and_on_the_interval(engine: AsyncEngine) -> None:
    runs: list[int] = []

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        runs.append(len(runs))
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock)
    await s.start()
    await settle()
    assert len(runs) == 1
    await clock.advance()
    await clock.advance()
    await s.stop()
    assert len(runs) == 3 and clock.slept == [60, 60, 60]


async def test_a_changed_interval_applies_at_the_next_sleep(engine: AsyncEngine) -> None:
    current = 300

    async def interval() -> int:
        return current

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock, interval)
    await s.start()
    await settle()
    assert s.interval_seconds == 300
    # A change in the middle of a sleep waits for that sleep to end.
    current = 900
    assert clock.slept == [300] and s.interval_seconds == 300
    await clock.advance()
    await s.stop()
    assert clock.slept == [300, 900] and s.interval_seconds == 900


async def test_a_shorter_interval_does_not_overlap_a_running_pass(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="panoptes.pipeline.scheduler")
    current = 300
    release = asyncio.Event()
    running = 0
    most = 0
    runs = 0

    async def interval() -> int:
        return current

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        nonlocal running, most, runs
        runs += 1
        running += 1
        most = max(most, running)
        if runs == 1:
            await release.wait()
        running -= 1
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock, interval)
    await s.start()
    await settle()
    current = 30
    await clock.advance()
    assert runs == 1 and "skipped" in caplog.text
    assert clock.slept == [300, 30]
    release.set()
    await clock.advance()
    await s.stop()
    assert (runs, most) == (2, 1)


async def test_a_failing_interval_read_keeps_the_last_value(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    reads = 0

    async def interval() -> int:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise RuntimeError("secret-looking detail")
        return 300 if reads == 1 else 600

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock, interval)
    await s.start()
    await clock.advance()
    await clock.advance()
    await s.stop()
    assert clock.slept == [300, 300, 600]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "RuntimeError" in warnings[0].getMessage()
    assert "secret-looking detail" not in caplog.text


async def test_a_failing_interval_read_is_logged_once_for_a_run_of_failures(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    # Fails twice, answers, then fails again.
    outcomes: list[int | None] = [None, None, 300, None]

    async def interval() -> int:
        outcome = outcomes.pop(0) if outcomes else 300
        if outcome is None:
            raise RuntimeError("secret-looking detail")
        return outcome

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock, interval)
    await s.start()
    for _ in range(4):
        await clock.advance()
    await s.stop()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2 and all("RuntimeError" in w.getMessage() for w in warnings)


async def test_an_interval_outside_the_settings_bounds_is_held_to_them(
    engine: AsyncEngine,
) -> None:
    answers = iter([0, 10**9])

    async def interval() -> int:
        return next(answers)

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock, interval)
    await s.start()
    await clock.advance()
    await s.stop()
    assert clock.slept == [30, 86_400] and s.interval_seconds == 86_400


async def test_the_interval_before_the_first_read_is_the_default(engine: AsyncEngine) -> None:
    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    assert scheduler(engine, run, FakeClock()).interval_seconds == 300


async def test_overrunning_run_skips_a_tick_and_never_overlaps(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="panoptes.pipeline.scheduler")
    release = asyncio.Event()
    running = 0
    most = 0
    runs = 0

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        nonlocal running, most, runs
        runs += 1
        running += 1
        most = max(most, running)
        if runs == 1:
            await release.wait()
        running -= 1
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock)
    await s.start()
    await clock.advance()
    assert runs == 1 and "skipped" in caplog.text
    release.set()
    await clock.advance()
    await s.stop()
    assert (runs, most) == (2, 1)


async def test_a_failing_run_is_logged_plainly_and_the_schedule_continues(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    runs: list[int] = []

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("ERROR login failed for password=hunter2")
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock)
    await s.start()
    await clock.advance()
    await s.stop()
    failures = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(failures) == 1 and "RuntimeError" in failures[0].getMessage()
    assert failures[0].exc_info is None and "\n" not in failures[0].getMessage()
    assert "hunter2" not in caplog.text and len(runs) == 2


async def test_a_run_that_was_not_recorded_is_reported_without_error(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="panoptes.pipeline.scheduler")

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary(None, ("This run could not be recorded.",))

    clock = FakeClock()
    s = scheduler(engine, run, clock)
    await s.start()
    await settle()
    await s.stop()
    assert "not recorded" in caplog.text and "This run could not be recorded." in caplog.text


async def test_after_pass_called_once_per_recorded_pass(engine: AsyncEngine) -> None:
    told: list[RunSummary] = []
    ids = iter(range(1, 10))

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary(next(ids))

    async def after_pass(done: RunSummary) -> None:
        told.append(done)

    clock = FakeClock()
    s = Scheduler(engine, {}, interval=every(60), run=run, sleep=clock.sleep, after_pass=after_pass)
    await s.start()
    await clock.advance()
    await s.stop()
    assert [t.run_id for t in told] == [1, 2]


async def test_after_pass_failure_does_not_stop_the_schedule(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        return summary()

    async def after_pass(done: RunSummary) -> None:
        calls.append(1)
        raise RuntimeError("http://127.0.0.1/ping/test-heartbeat-not-real")

    clock = FakeClock()
    s = Scheduler(engine, {}, interval=every(60), run=run, sleep=clock.sleep, after_pass=after_pass)
    await s.start()
    await clock.advance()
    await clock.advance()
    await s.stop()
    assert len(calls) == 3
    assert "RuntimeError" in caplog.text and "test-heartbeat" not in caplog.text


async def test_stop_waits_for_the_run_in_progress(engine: AsyncEngine) -> None:
    release = asyncio.Event()
    finished: list[bool] = []

    async def run(engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        await release.wait()
        finished.append(True)
        return summary()

    clock = FakeClock()
    s = scheduler(engine, run, clock)
    await s.start()
    await settle()
    stopping = asyncio.create_task(s.stop())
    await settle()
    assert not stopping.done()
    release.set()
    await asyncio.wait_for(stopping, 5)
    assert finished == [True]


async def test_stop_before_start_does_nothing(engine: AsyncEngine) -> None:
    await scheduler(engine, lambda e, s: asyncio.sleep(0, summary()), FakeClock()).stop()


# --- the hub -----------------------------------------------------------------------------------


async def wait_for_a_run(engine: AsyncEngine) -> None:
    deadline = time.monotonic() + 10
    while True:
        async with engine.connect() as conn:
            if (await conn.execute(sa.select(sa.func.count()).select_from(schema.runs))).scalar():
                return
        assert time.monotonic() < deadline, "no run was recorded"
        await asyncio.sleep(0.05)


async def status_json(data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> Any:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(data_dir))
    capsys.readouterr()
    assert await asyncio.to_thread(main, ["status", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


async def test_hub_starts_and_stays_healthy_when_docker_is_unreachable(
    settings: Settings,
    engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing.sock"
    app = create_app(
        settings.model_copy(update={"docker_host": f"unix://{missing}"}), engine, box=BOX
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/health")).status_code == 200
        await wait_for_a_run(engine)
        assert (await client.get("/api/health")).status_code == 200
    out = await status_json(settings.data_dir, monkeypatch, capsys)
    [source] = out["sources"]
    assert source["name"] == "local" and source["kind"] == "docker_local"
    assert f"There is no Docker socket at {missing}" in source["error"]
    assert await asyncio.to_thread(main, ["status"]) == 0
    assert f"There is no Docker socket at {missing}" in capsys.readouterr().out


async def test_docker_host_none_turns_the_source_off(
    settings: Settings, engine: AsyncEngine
) -> None:
    app = create_app(settings.model_copy(update={"docker_host": None}), engine, box=BOX)
    async with app.router.lifespan_context(app):
        await wait_for_a_run(engine)
    async with engine.connect() as conn:
        assert list(await conn.execute(sa.select(schema.sources))) == []


async def test_hub_names_the_local_source_after_the_docker_host_and_starts_it_learning(
    settings: Settings, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDocker(host_name="dockerhost")
    fake.add(FakeContainer(id="ab" * 32, name="app"))

    def connect(docker_host: str, *, own_hostname: str | None = None) -> DockerSource:
        return DockerSource(client_for(fake), own_hostname=own_hostname)

    monkeypatch.setattr(DockerSource, "connect", connect)
    async with engine.begin() as conn:
        await set_setting(conn, "pipeline.learning_days", 5)
    before = time.time_ns() // 1_000_000
    app = create_app(
        settings.model_copy(update={"docker_host": "unix:///fake.sock"}), engine, box=BOX
    )
    async with app.router.lifespan_context(app):
        await wait_for_a_run(engine)
    async with app.router.lifespan_context(app):
        pass
    async with engine.connect() as conn:
        [source] = list(await conn.execute(sa.select(schema.sources)))
        [stream] = list(await conn.execute(sa.select(schema.streams)))
    assert (source.kind, source.name, stream.key) == ("docker_local", "dockerhost", "app")
    days = (source.learning_until_ms - source.created_ms) / 86_400_000
    assert days == 5 and source.created_ms >= before


class HangingSource:
    """A source whose Docker accepts the request and never answers."""

    async def list_streams(self) -> list[StreamInfo]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def health(self) -> list[Observation]:
        return []

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        raise AssertionError("never listed, so never read")

    async def read_logs(self, container_id: str, **kwargs: Any) -> LogRead:
        raise AssertionError("a pass never reads logs on demand")

    async def aclose(self) -> None:
        pass


async def lease_row(engine: AsyncEngine) -> Any:
    async with engine.connect() as conn:
        key = schema.settings.c.key
        return (await conn.execute(sa.select(schema.settings).where(key == "lease.run"))).first()


async def test_stop_cuts_short_a_run_that_never_returns_and_gives_up_its_lease(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(scheduler_module, "STOP_GRACE_SECONDS", 0.2)
    async with engine.begin() as conn:
        source_id = await ensure_local_source(conn, None, 0, 0)
    s = Scheduler(engine, {source_id: HangingSource()}, interval=every(60), run=LocalRuns(BOX))
    await s.start()
    deadline = time.monotonic() + 5
    while await lease_row(engine) is None:
        assert time.monotonic() < deadline, "the run never took its lease"
        await asyncio.sleep(0.01)
    started = time.monotonic()
    await asyncio.wait_for(s.stop(), 5)
    assert time.monotonic() - started < 2
    assert await lease_row(engine) is None and "cut short" in caplog.text


async def test_hub_serves_at_once_and_stops_promptly_when_docker_never_answers(
    settings: Settings, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler_module, "STOP_GRACE_SECONDS", 0.2)
    held: list[asyncio.StreamWriter] = []

    async def never_answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(never_answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    app = create_app(
        settings.model_copy(update={"docker_host": f"tcp://127.0.0.1:{port}"}), engine, box=BOX
    )
    started = time.monotonic()
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            assert (await client.get("/api/health")).status_code == 200
            assert time.monotonic() - started < 2
            await asyncio.sleep(0.2)
            stopping = time.monotonic()
        assert time.monotonic() - stopping < 2
    finally:
        for writer in held:
            writer.close()
        server.close()
        await server.wait_closed()
    async with engine.connect() as conn:
        [source] = list(await conn.execute(sa.select(schema.sources)))
    assert source.name == "local" and await lease_row(engine) is None


async def test_a_starting_hub_takes_back_the_lease_of_the_hub_it_replaces(
    settings: Settings, engine: AsyncEngine
) -> None:
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await child.wait()
    predecessor = {**process.identity(), "pid": child.pid, "started": None}
    far = time.time_ns() // 1_000_000 + 600_000
    async with engine.begin() as conn:
        await set_setting(conn, "lease.run", {**predecessor, "holder": "old", "expires_ms": far})
    app = create_app(settings, engine, box=BOX)
    async with app.router.lifespan_context(app):
        await wait_for_a_run(engine)
    assert await lease_row(engine) is None


async def test_a_starting_hub_leaves_a_live_holders_lease_alone(
    settings: Settings, engine: AsyncEngine
) -> None:
    far = time.time_ns() // 1_000_000 + 600_000
    lease = {**process.identity(), "holder": "run-once", "expires_ms": far}
    async with engine.begin() as conn:
        await set_setting(conn, "lease.run", lease)
    app = create_app(settings, engine, box=BOX)
    async with app.router.lifespan_context(app):
        await settle()
    row = await lease_row(engine)
    assert row is not None and row.value == lease


async def test_the_hub_sends_due_notifications(
    settings: Settings, engine: AsyncEngine, fake_webhook: FakeWebhook
) -> None:
    async with engine.begin() as conn:
        found = await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(True, False, False),
            url=fake_webhook.url(),
            now_ms=0,
        )
        message = Message("Disk full", (Section(None, "No space left.", False),), None)
        await create_notification(conn, "alert", message, now_ms=0, channels=[found.id])
    app = create_app(settings, engine, box=BOX)
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.notifier, Notifier)
        for _ in range(500):
            if fake_webhook.posts:
                break
            await asyncio.sleep(0.01)
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Disk full"
