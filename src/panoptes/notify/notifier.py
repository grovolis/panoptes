"""The hub's notification loop: every 30 s it runs its steps in order, the last of them sending
the deliveries that are due."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox

logger = logging.getLogger(__name__)

TICK_SECONDS = 30.0

type Step = Callable[[int], Awaitable[object]]


class Notifier:
    def __init__(
        self,
        engine: AsyncEngine,
        box: SecretBox,
        *,
        clock: Callable[[], int],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        steps: Sequence[Step],
    ) -> None:
        self.engine = engine
        self.box = box
        self._clock = clock
        self._sleep = sleep
        self._steps = tuple(steps)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        # A send cut off here leaves its delivery claimed; the claim runs out and the delivery is
        # due again.
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def tick(self) -> None:
        """Run each step once. A step that fails does not stop the ones after it."""
        for step in self._steps:
            try:
                # Read for each step, since a step before it may have taken minutes.
                await step(self._clock())
            except Exception as exc:
                # The message is left out: it might quote a log line or an address.
                logger.error(
                    "A notification step failed with %s; it runs again in %g s.",
                    type(exc).__name__,
                    TICK_SECONDS,
                )

    async def _loop(self) -> None:
        while True:
            await self.tick()
            await self._sleep(TICK_SECONDS)
