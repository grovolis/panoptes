"""The nightly suggestions, run in a task of their own beside the notifier."""

import asyncio
import logging
from collections.abc import Sequence

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.api import app as app_module
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.learning.producers import Produced, Producer
from panoptes.learning.task import Learning
from panoptes.nightly import LAST_DAY
from panoptes.notify.notifier import STEP_GRACE_SECONDS, TICK_SECONDS
from panoptes.store.notify import set_notification_settings
from panoptes.triage.dryrun import DryRunLog


class Hanging:
    name = "hanging"
    kind = "hanging"
    timeout_s = 3600.0
    retires = True

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("unreachable")


class Quick:
    name = "quick"
    kind = "quick"
    timeout_s = 5.0
    retires = True

    def __init__(self) -> None:
        self.calls: list[int] = []

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        self.calls.append(now_ms)
        return Produced()


async def finished(learning: Learning) -> None:
    # Polled, since the task is the class's own and nothing else says when it ends.
    for _ in range(500):
        if not learning.running:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the run did not end")


async def test_start_runs_the_producers_and_clears_when_done(
    engine: AsyncEngine, clock: Clock
) -> None:
    quick = Quick()
    learning = Learning(engine, [quick])
    assert learning.start(clock()) is True
    assert learning.running
    await finished(learning)
    assert quick.calls == [clock()]
    assert learning.start(clock() + 1) is True
    await finished(learning)
    assert quick.calls == [clock(), clock() + 1]


async def test_start_while_running_is_refused_and_said(
    engine: AsyncEngine, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    hanging = Hanging()
    learning = Learning(engine, [hanging])
    assert learning.start(clock()) is True
    await asyncio.wait_for(hanging.started.wait(), 5)
    with caplog.at_level(logging.INFO):
        assert learning.start(clock() + 1) is False
    said = [r for r in caplog.records if r.name == "panoptes.learning.task"]
    assert len(said) == 1
    await learning.stop()


async def test_stop_cancels_the_producer(engine: AsyncEngine, clock: Clock) -> None:
    hanging = Hanging()
    learning = Learning(engine, [hanging])
    learning.start(clock())
    await asyncio.wait_for(hanging.started.wait(), 5)
    await learning.stop()
    assert hanging.cancelled
    assert not learning.running


async def test_stop_when_never_started_does_nothing(engine: AsyncEngine) -> None:
    await Learning(engine, []).stop()


async def test_a_failing_run_is_logged_without_its_message(
    engine: AsyncEngine, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    async def run(_engine: AsyncEngine, _now_ms: int, _producers: Sequence[Producer]) -> None:
        raise RuntimeError("a message that could quote a log line")

    learning = Learning(engine, [], run=run)
    with caplog.at_level(logging.WARNING):
        assert learning.start(clock()) is True
        await finished(learning)
    assert "RuntimeError" in caplog.text
    assert "could quote" not in caplog.text
    assert learning.start(clock()) is True
    await finished(learning)


async def test_a_hanging_producer_neither_delays_nor_sickens_the_notifier(
    engine: AsyncEngine,
    settings: Settings,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "UTC"})
    hanging = Hanging()
    learning = Learning(engine, [hanging])
    delivered: list[int] = []

    async def deliver_due(_engine: AsyncEngine, _box: object, now_ms: int, **_: object) -> None:
        delivered.append(now_ms)

    monkeypatch.setattr(app_module, "deliver_due", deliver_due)
    started_ms = clock()
    # Past the longest a step stuck in the loop could stay healthy, so that the old design, with
    # learning inside the nightly step, fails here.
    until_ms = started_ms + int((STEP_GRACE_SECONDS + 2 * TICK_SECONDS + 60) * 1000)
    ticks: list[int] = []
    health: list[bool] = []
    done = asyncio.Event()

    async def sleep(seconds: float) -> None:
        ticks.append(clock())
        health.append(notifier.healthy(clock()) and learning.running)
        if clock() > until_ms:
            done.set()
            await asyncio.Event().wait()
        clock.advance(int(seconds * 1000))

    notifier = hub_notifier(
        engine,
        BOX,
        clock,
        DryRunLog(),
        database_path=settings.database_path,
        sleep=sleep,
        learn=learning.start,
    )
    await notifier.start()
    try:
        await asyncio.wait_for(done.wait(), 30)
        assert hanging.started.is_set()
        async with engine.connect() as conn:
            day = await conn.execute(
                sa.select(schema.settings.c.value).where(schema.settings.c.key == LAST_DAY)
            )
            assert day.scalar() is not None
        # Every tick delivered, and the notifier was healthy after each, while the producer hung.
        assert len(ticks) > 2
        assert delivered == ticks
        assert all(health)
        # The next night is refused while last night's run still goes.
        assert learning.start(clock()) is False
    finally:
        await notifier.stop()
        await learning.stop()
    assert hanging.cancelled
