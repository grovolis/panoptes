"""The step the notifier takes once a night: copy the database, keep the latest copies, then
housekeep.

It is due on the first tick at or after 03:30 in the digest's time zone, once for each calendar
day there, so that a hub down at 03:30 copies when it is back and never makes up the days it
missed. The day is recorded before anything is done, so that a failure is one attempt for that
day and not a loop of them; the copy that failed is noticed and the next night tries again.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, tzinfo
from pathlib import Path
from typing import Protocol

from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.backup import BackupFailed, nightly_name, prune_backups, write_backup
from panoptes.db.migrate import head_revision
from panoptes.db.schema import settings
from panoptes.digest.schedule import digest_zone, instant
from panoptes.errors import log_unexpected
from panoptes.notify.notices import backup_failed
from panoptes.store.notify import get_notification_settings
from panoptes.store.settings import set_setting

logger = logging.getLogger(__name__)

NIGHTLY_AT = time(3, 30)
LAST_DAY = "nightly.last_day"

# How often a copy in progress tells the notifier it is still going, and for how many times at
# most: an hour, far beyond any copy, so that one that hangs still stops the heartbeat.
COPY_PROGRESS_SECONDS = 30.0
COPY_MARKS = 120

type Progress = Callable[[], None]


class Housekeep(Protocol):
    def __call__(
        self,
        engine: AsyncEngine,
        now_ms: int,
        /,
        *,
        between_chunks: Callable[[], Awaitable[None]] | None = None,
    ) -> Awaitable[object]: ...


def due_day(now_ms: int, zone: tzinfo, last_day: date | None) -> date | None:
    """Today in `zone` when it is 03:30 or later there and the step has not run today, else
    None. A time the clocks skip is taken at the offset after the change and one they repeat at
    its second showing, as the digest's time is."""
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    if last_day == today or now_ms < instant(today, NIGHTLY_AT, zone):
        return None
    return today


async def _last_day(conn: AsyncConnection) -> date | None:
    # As text, so that a row that is not a date is ignored like any other bad row.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == LAST_DAY))
    ).scalar()
    if raw is None:
        return None
    try:
        return date.fromisoformat(json.loads(raw))
    except ValueError, TypeError:
        return None


def _copy(database_path: Path, day: date) -> str | None:
    """Write the day's copy and prune, answering why the copy failed, if it did."""
    reason = None
    try:
        write_backup(database_path, nightly_name(day, head_revision()))
    except BackupFailed as failed:
        reason = failed.reason
    # Even after a failed copy, which may have left a partial file behind.
    prune_backups(database_path)
    return reason


class Nightly:
    def __init__(
        self,
        engine: AsyncEngine,
        database_path: Path,
        *,
        housekeep: Housekeep | None = None,
        learn: Callable[[int], object] | None = None,
        progress: Progress | None = None,
    ) -> None:
        self._engine = engine
        self._database_path = database_path
        self._housekeep = housekeep
        # Only started here: the suggestions run beside the notifier, and may wait on a model
        # far longer than the notifier gives a step.
        self._learn = learn
        # The step runs inside the notifier's loop, which takes a step longer than its grace as
        # stuck; a large database's copy and housekeeping can take that long and are not stuck.
        self._progress = progress

    def _mark(self) -> None:
        if self._progress is not None:
            self._progress()

    async def _between_chunks(self) -> None:
        self._mark()

    async def _copy_marking_progress(self, day: date) -> str | None:
        copying = asyncio.ensure_future(asyncio.to_thread(_copy, self._database_path, day))
        marks = 0
        while True:
            done, _ = await asyncio.wait({copying}, timeout=COPY_PROGRESS_SECONDS)
            if done:
                return copying.result()
            if marks < COPY_MARKS:
                marks += 1
                self._mark()

    async def _analyse(self) -> None:
        """Refresh the statistics SQLite's planner chooses indexes by, once the night's pruning
        has changed the tables, sampling a bounded number of rows of each index so that it stays
        quick however large the database grows."""
        try:
            async with self._engine.begin() as conn:
                await conn.exec_driver_sql("PRAGMA analysis_limit=1000")
                await conn.exec_driver_sql("ANALYZE")
        except Exception as exc:
            # Only the planner's guesses go stale; the night's work is done.
            log_unexpected(logger, "the nightly statistics", exc, level=logging.WARNING)

    async def __call__(self, now_ms: int) -> bool:
        """Run the step if it is due and say whether it ran."""
        async with self._engine.connect() as conn:
            zone = digest_zone((await get_notification_settings(conn)).digest_timezone)
            last = await _last_day(conn)
        day = due_day(now_ms, zone, last)
        if day is None:
            return False
        async with self._engine.begin() as conn:
            await set_setting(conn, LAST_DAY, day.isoformat())
        reason = await self._copy_marking_progress(day)
        if reason is not None:
            # Only the reason, which is fixed text: the error behind it could name a path.
            logger.warning("The nightly copy of the database failed: %s.", reason)
            try:
                await backup_failed(self._engine, now_ms, day)
            except Exception as exc:
                # Housekeeping still runs: a notice that could not be recorded is no reason to
                # let the database grow for another day.
                log_unexpected(logger, "the nightly copy's notice", exc, level=logging.WARNING)
        if self._housekeep is not None:
            await self._housekeep(self._engine, now_ms, between_chunks=self._between_chunks)
        await self._analyse()
        if self._learn is not None:
            try:
                self._learn(now_ms)
            except Exception as exc:
                # Suggestions are a convenience: the night's copy and housekeeping are done, and
                # the step must still count as run.
                log_unexpected(logger, "the nightly suggestions", exc)
        return True
