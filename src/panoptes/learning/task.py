"""The nightly suggestions, in a task of their own, so that a producer that waits on a model for
many minutes neither holds up the notifier's deliveries nor counts against its health."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.errors import log_unexpected
from panoptes.learning.producers import Producer, run_producers

logger = logging.getLogger(__name__)

type Run = Callable[[AsyncEngine, int, Sequence[Producer]], Awaitable[object]]


class Learning:
    def __init__(
        self,
        engine: AsyncEngine,
        producers: Sequence[Producer],
        *,
        run: Run = run_producers,
    ) -> None:
        self._engine = engine
        self._producers = tuple(producers)
        self._run = run
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, now_ms: int) -> bool:
        """Begin the night's run and return at once; False, and nothing begun, while the last
        night's run still goes, since two runs would offer and retire over each other."""
        if self.running:
            logger.info("The last night's suggestions are still being made; tonight's are skipped.")
            return False
        task = asyncio.create_task(self._guarded(now_ms))
        task.add_done_callback(self._forget)
        # Held, since the event loop keeps only a weak reference to a task.
        self._task = task
        return True

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._task = None

    async def _guarded(self, now_ms: int) -> None:
        try:
            await self._run(self._engine, now_ms, self._producers)
        except Exception as exc:
            # Nothing awaits the task, so this is the only place its failure can be seen.
            log_unexpected(logger, "the nightly suggestions", exc)

    def _forget(self, task: asyncio.Task[None]) -> None:
        if self._task is task:
            self._task = None
