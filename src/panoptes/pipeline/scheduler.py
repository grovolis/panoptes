"""Runs the pipeline at start and then on an interval, one pass at a time."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.datastructures import State

from panoptes.display import shown
from panoptes.pipeline.runner import RunSummary
from panoptes.sources.base import Source
from panoptes.store.settings import PipelineSettings, get_pipeline_settings, pipeline_bounds

logger = logging.getLogger(__name__)

# How long stop gives a pass in progress before cancelling it: well inside the ten seconds Docker
# waits after asking a container to stop.
STOP_GRACE_SECONDS = 5.0

RunFunction = Callable[[AsyncEngine, Mapping[int, Source]], Awaitable[RunSummary]]
SleepFunction = Callable[[float], Awaitable[None]]
IntervalFunction = Callable[[], Awaitable[int]]
AfterPass = Callable[[RunSummary], Awaitable[None]]


class Scheduler:
    def __init__(
        self,
        engine: AsyncEngine,
        sources: Mapping[int, Source],
        *,
        interval: IntervalFunction,
        run: RunFunction,
        sleep: SleepFunction = asyncio.sleep,
        after_pass: AfterPass | None = None,
    ) -> None:
        self._engine = engine
        self._sources = sources
        self._read_interval = interval
        self._interval = PipelineSettings().interval_seconds
        self._read_failing = False
        self._run = run
        self._sleep = sleep
        self._after_pass = after_pass
        self._ticker: asyncio.Task[None] | None = None
        self._current: asyncio.Task[None] | None = None

    @property
    def interval_seconds(self) -> int:
        """The interval the schedule is sleeping, or last slept, for."""
        return self._interval

    async def start(self) -> None:
        # The first pass and the first read are made here, so that the interval is known before
        # the hub starts to answer.
        await self._due()
        self._ticker = asyncio.create_task(self._tick())

    async def stop(self) -> None:
        if self._ticker is not None:
            self._ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ticker
        current = self._current
        if current is None:
            return
        # A pass cut off keeps its streams consistent, since each is one transaction, and run_once
        # gives up its lease as the cancellation passes through it.
        await asyncio.wait({current}, timeout=STOP_GRACE_SECONDS)
        if not current.done():
            logger.warning(
                "The run in progress did not finish within %g s of stopping, so it was cut short.",
                STOP_GRACE_SECONDS,
            )
            current.cancel()
        # Waits for the cancellation to finish without taking it on as the caller's own.
        await asyncio.wait({current})

    async def _tick(self) -> None:
        while True:
            await self._sleep(self._interval)
            await self._due()

    async def _due(self) -> None:
        if self._current is None or self._current.done():
            self._current = asyncio.create_task(self._run_one())
        else:
            logger.info("A run was due, and was skipped because the last one is still going.")
        # Read after the pass has started, so that it never waits on the database, and before the
        # sleep, so that a change applies to the very next one and not to one in progress.
        try:
            # Held to the settings' bounds, so that a reader that answers with nonsense can neither
            # make the schedule spin nor stop it.
            low, high = pipeline_bounds()["interval_seconds"]
            self._interval = min(max(await self._read_interval(), low), high)
        except Exception as exc:
            # Once for a run of failures, so that a database that stays down does not fill the log.
            if not self._read_failing:
                logger.warning(
                    "The run interval could not be read (%s), so the last one stands.",
                    type(exc).__name__,
                )
            self._read_failing = True
        else:
            self._read_failing = False

    async def _run_one(self) -> None:
        try:
            summary = await self._run(self._engine, self._sources)
        except Exception as exc:
            # The message is left out: it might quote a log line.
            logger.error(
                "A run failed with %s; the next one starts on schedule.", type(exc).__name__
            )
            return
        _report(summary)
        if self._after_pass is None:
            return
        try:
            await self._after_pass(summary)
        except Exception as exc:
            # The message is left out: it might quote an address.
            logger.error("The step after a run failed with %s.", type(exc).__name__)


def _report(summary: RunSummary) -> None:
    seconds = (summary.finished_ms - summary.started_ms) / 1000
    which = "A run that was not recorded" if summary.run_id is None else f"Run {summary.run_id}"
    logger.info(
        "%s took %.1f s: %d events read, %d candidates, %d new issues.",
        which,
        seconds,
        summary.events_read,
        summary.candidates,
        summary.new_issues,
    )
    # Each error is a plain sentence that the run wrote without log text.
    for error in summary.errors:
        # They may name a container, or the Docker host as Docker calls itself.
        logger.warning("%s", shown(error))


async def scheduled_interval(state: State, conn: AsyncConnection) -> int:
    """The interval the hub's schedule is sleeping for, which may be the one before a change that
    it has not read yet; the setting when no schedule runs."""
    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:
        return (await get_pipeline_settings(conn)).interval_seconds
    return int(scheduler.interval_seconds)
