"""Runs the pipeline at start and then on an interval, one pass at a time."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.display import shown
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source

logger = logging.getLogger(__name__)

# How long stop gives a pass in progress before cancelling it: well inside the ten seconds Docker
# waits after asking a container to stop.
STOP_GRACE_SECONDS = 5.0

RunFunction = Callable[[AsyncEngine, Mapping[int, Source]], Awaitable[RunSummary]]
SleepFunction = Callable[[float], Awaitable[None]]


class Scheduler:
    def __init__(
        self,
        engine: AsyncEngine,
        sources: Mapping[int, Source],
        *,
        interval_seconds: int,
        run: RunFunction = run_once,
        sleep: SleepFunction = asyncio.sleep,
    ) -> None:
        self._engine = engine
        self._sources = sources
        self._interval = interval_seconds
        self._run = run
        self._sleep = sleep
        self._ticker: asyncio.Task[None] | None = None
        self._current: asyncio.Task[None] | None = None

    async def start(self) -> None:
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
            if self._current is None or self._current.done():
                self._current = asyncio.create_task(self._run_one())
            else:
                logger.info("A run was due, and was skipped because the last one is still going.")
            await self._sleep(self._interval)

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
