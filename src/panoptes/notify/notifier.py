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
# How long one step may take before the notifier counts as stuck: far above a digest's model
# call or a night's copy of a large database.
STEP_GRACE_SECONDS = 600.0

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
        # When a step last started or ended, by the notifier's clock.
        self._progress_ms: int | None = None
        self._started_ms: int | None = None
        # For each step, when it last returned without raising, and whether its latest run
        # raised; a step failing on every tick still makes progress, so it is told apart here.
        self._last_ok_ms: list[int | None] = [None] * len(self._steps)
        self._raised: list[bool] = [False] * len(self._steps)

    async def start(self) -> None:
        if self._task is None:
            self._started_ms = self._clock()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        # A send cut off here leaves its delivery claimed; the claim runs out and the delivery is
        # due again.
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def healthy(self, now_ms: int) -> bool:
        """Whether the loop is running, a step started or ended lately, and no step has done
        nothing but raise for as long: each within two ticks and the grace one step is given.
        The heartbeat is held back otherwise, so that a hub that cannot tell its owner anything
        is reported down by the outside monitor."""
        if self._task is None or self._task.done() or self._progress_ms is None:
            return False
        window_ms = (2 * TICK_SECONDS + STEP_GRACE_SECONDS) * 1000
        if now_ms - self._progress_ms > window_ms:
            return False
        for raised, last_ok in zip(self._raised, self._last_ok_ms, strict=True):
            since = last_ok if last_ok is not None else self._started_ms
            if raised and since is not None and now_ms - since > window_ms:
                return False
        return True

    def mark_progress(self) -> None:
        """Say that a long step is still getting on, so that it is not taken as stuck."""
        self._progress_ms = self._clock()

    async def tick(self) -> None:
        """Run each step once. A step that fails does not stop the ones after it."""
        if self._started_ms is None:
            self._started_ms = self._clock()
        for index, step in enumerate(self._steps):
            # Read for each step, since a step before it may have taken minutes.
            self._progress_ms = self._clock()
            try:
                await step(self._progress_ms)
            except Exception as exc:
                self._raised[index] = True
                # The message is left out: it might quote a log line or an address.
                logger.error(
                    "A notification step failed with %s; it runs again in %g s.",
                    type(exc).__name__,
                    TICK_SECONDS,
                )
            else:
                self._raised[index] = False
                self._last_ok_ms[index] = self._clock()
            self._progress_ms = self._clock()

    async def _loop(self) -> None:
        while True:
            await self.tick()
            await self._sleep(TICK_SECONDS)
