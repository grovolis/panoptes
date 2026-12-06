"""Runs the pipeline at start and then on an interval, one pass at a time, and a pass between when
one is asked for and admitted."""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.datastructures import State

from panoptes.display import shown
from panoptes.pipeline.runner import PassFunction, RunSummary
from panoptes.sources.base import Source
from panoptes.store.pipeline import last_pass_ended_ms, lease_held
from panoptes.store.settings import PipelineSettings, get_pipeline_settings, pipeline_bounds

logger = logging.getLogger(__name__)

# How long stop gives a pass in progress before cancelling it: well inside the ten seconds Docker
# waits after asking a container to stop.
STOP_GRACE_SECONDS = 5.0
# A pass asked for is refused this soon after the end of the last pass of any kind, since sooner
# it would find little new and only cost a source's reads and the model's calls.
MANUAL_GAP_MS = 60_000
# And beyond this many admitted in an hour; the schedule's own passes are not counted.
MANUAL_PER_HOUR = 10
_HOUR_MS = 3_600_000

SleepFunction = Callable[[float], Awaitable[None]]
IntervalFunction = Callable[[], Awaitable[int]]
AfterPass = Callable[[RunSummary], Awaitable[None]]
ClockFunction = Callable[[], int]


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


@dataclass(frozen=True)
class Admission:
    """What became of a pass asked for at `at_ms`: `admitted`, or refused because a pass is
    `running` or about to, the last ended too `recent`ly, the `hourly` allowance is spent or the
    schedule is `stopped`."""

    outcome: Literal["admitted", "running", "recent", "hourly", "stopped"]
    at_ms: int


class Scheduler:
    def __init__(
        self,
        engine: AsyncEngine,
        sources: Mapping[int, Source],
        *,
        interval: IntervalFunction,
        run: PassFunction,
        sleep: SleepFunction = asyncio.sleep,
        after_pass: AfterPass | None = None,
        clock: ClockFunction = _wall_clock_ms,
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
        self._clock = clock
        # Admission is decided whole under it, so that requests at once admit one pass.
        self._admitting = asyncio.Lock()
        # Set by an admission, until the schedule's loop starts the pass.
        self._asked = asyncio.Event()
        # When each pass asked for in the last hour was admitted; in memory, so a restart forgets
        # them, which costs at most one more hour's allowance.
        self._admitted: deque[int] = deque()
        # When the last pass this scheduler started ended, recorded or not.
        self._ended_ms: int | None = None
        # When the sleep the schedule is in ends, by the clock, which a pass asked for leaves.
        self._next_ms: int | None = None

    @property
    def next_pass_ms(self) -> int | None:
        """When the schedule's next pass is due, while the schedule runs; None otherwise."""
        if self._ticker is None or self._ticker.done():
            return None
        return self._next_ms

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

    async def request(self) -> Admission:
        """Ask for a pass now. One admitted runs as soon as the schedule's loop wakes, in the
        background, and the schedule's next pass stays when it was due. The run lease still
        decides, so that even a pass admitted here never runs beside another."""
        async with self._admitting:
            now_ms = self._clock()
            if self._ticker is None or self._ticker.done():
                return Admission("stopped", now_ms)
            if self._asked.is_set() or (self._current is not None and not self._current.done()):
                return Admission("running", now_ms)
            async with self._engine.connect() as conn:
                held = await lease_held(conn, now_ms)
                last_ended = await last_pass_ended_ms(conn)
            # Asked again after the read, which let the loop run: the schedule may have stopped or
            # started its own pass meanwhile.
            if self._ticker.done():
                return Admission("stopped", now_ms)
            if held or (self._current is not None and not self._current.done()):
                return Admission("running", now_ms)
            ended = [last_ended, self._ended_ms]
            # A time ahead of now is one from before the clock was put back, and holds nothing.
            if any(e is not None and 0 <= now_ms - e < MANUAL_GAP_MS for e in ended):
                return Admission("recent", now_ms)
            while self._admitted and not 0 <= now_ms - self._admitted[0] < _HOUR_MS:
                self._admitted.popleft()
            while self._admitted and self._admitted[-1] > now_ms:
                self._admitted.pop()
            if len(self._admitted) >= MANUAL_PER_HOUR:
                return Admission("hourly", now_ms)
            self._admitted.append(now_ms)
            self._asked.set()
            return Admission("admitted", now_ms)

    async def _tick(self) -> None:
        while True:
            self._next_ms = self._clock() + self._interval * 1000
            sleeping = asyncio.ensure_future(self._sleep(self._interval))
            try:
                await self._until_due(sleeping)
            finally:
                sleeping.cancel()
            await self._due()

    async def _until_due(self, sleeping: asyncio.Future[Any]) -> None:
        """Wait out the schedule's sleep, starting each pass asked for meanwhile, so that one
        asked for neither moves the next scheduled pass nor waits for it."""
        while not sleeping.done():
            asked: asyncio.Future[Any] = asyncio.ensure_future(self._asked.wait())
            try:
                await asyncio.wait({sleeping, asked}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                asked.cancel()
            if self._asked.is_set():
                self._asked.clear()
                # Admission refuses while a pass runs, and only this loop starts one, so none can
                # be running here; were one, the run lease would refuse the second anyway.
                self._start(requested=True)
        # A sleep that failed says so here rather than as an exception never retrieved.
        sleeping.result()

    def _start(self, *, requested: bool = False) -> bool:
        if self._current is not None and not self._current.done():
            return False
        self._current = asyncio.create_task(self._run_one(requested))
        return True

    async def _due(self) -> None:
        if not self._start():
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

    async def _run_one(self, requested: bool) -> None:
        try:
            summary = await self._run(self._engine, self._sources, requested=requested)
        except Exception as exc:
            # The message is left out: it might quote a log line.
            logger.error(
                "A run failed with %s; the next one starts on schedule.", type(exc).__name__
            )
            return
        finally:
            # Whether it was recorded or not, so that a pass that could not be still counts.
            self._ended_ms = self._clock()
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


def scheduled_next_ms(state: State) -> int | None:
    """When the hub's schedule will next run a pass, while it runs; None when no schedule does,
    and the last pass's start and the interval must stand in."""
    scheduler = getattr(state, "scheduler", None)
    return None if scheduler is None else scheduler.next_pass_ms


async def scheduled_interval(state: State, conn: AsyncConnection) -> int:
    """The interval the hub's schedule is sleeping for, which may be the one before a change that
    it has not read yet; the setting when no schedule runs."""
    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:
        return (await get_pipeline_settings(conn)).interval_seconds
    return int(scheduler.interval_seconds)
