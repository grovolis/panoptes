import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import settings
from panoptes.errors import log_unexpected
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import Proposed, offer, retire, tidy

logger = logging.getLogger(__name__)

# {producer name: sentence} for each producer that could not run on the last night.
NOTES = "learning.notes"


@dataclass(frozen=True)
class Produced:
    proposed: list[Proposed] = field(default_factory=list)
    # A fixed sentence for the owner when the producer could not run, such as a retention
    # shorter than its lookback. When set, its kind is neither offered to nor retired.
    skipped: str | None = None


class Producer(Protocol):
    name: str
    kind: str
    # How long one night's run may take before it is stopped and the next producer runs.
    timeout_s: float
    # Whether a night's proposals replace the kind's open suggestions. A producer whose night
    # may see only part of what it judges, such as one that reads only what is new, leaves the
    # rest open for the owner.
    retires: bool

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced: ...


@dataclass(frozen=True)
class Night:
    """When the night began, on a monotonic clock."""

    clock: Callable[[], float]
    began: float

    def at(self, now_ms: int) -> int:
        """`now_ms`, the night's time, and however long the night has run since."""
        return now_ms + round((self.clock() - self.began) * 1000)


@runtime_checkable
class Stamping(Protocol):
    # Given by `run_producers`, so that a producer run after others stamps what it offers with
    # the time the night has taken, theirs included; None when it runs alone.
    night: Night | None


# Ample for a producer that only reads the database. Suggestions run beside the notifier rather
# than in it, so a limit here bounds a night's run, not the notifier's health.
PRODUCER_SECONDS = 300.0


async def _store(engine: AsyncEngine, producer: Producer, produced: Produced, now_ms: int) -> None:
    # One transaction, so that a night's proposals are never half retired and half offered.
    async with engine.begin() as conn:
        if producer.retires:
            await retire(conn, producer.kind, {p.dedupe_key for p in produced.proposed}, now_ms)
        await offer(conn, producer.kind, produced.proposed, now_ms)


async def run_producers(
    engine: AsyncEngine,
    now_ms: int,
    producers: Sequence[Producer] = (),
    *,
    between: Callable[[], Awaitable[None]] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> frozenset[str]:
    """Run the night's producers and say which kinds were stored: those of the producers that
    ran to their end and were not skipped."""
    night = Night(clock, clock())
    async with engine.begin() as conn:
        await tidy(conn, now_ms)
    if between is not None:
        await between()
    skipped: dict[str, str] = {}
    stored: set[str] = set()
    for producer in producers:
        if isinstance(producer, Stamping):
            producer.night = night
        try:
            async with asyncio.timeout(producer.timeout_s):
                produced = await producer(engine, now_ms)
            if produced.skipped is not None:
                skipped[producer.name] = produced.skipped
            else:
                await _store(engine, producer, produced, now_ms)
                stored.add(producer.kind)
        except Exception as exc:
            # One producer's bad data, or one that hangs, must not cost the others their night.
            # Only its name is logged, since the error may quote what it read.
            log_unexpected(logger, f"the {producer.name} suggestions", exc)
        if between is not None:
            await between()
    async with engine.begin() as conn:
        await set_setting(conn, NOTES, skipped)
    return frozenset(stored)


async def read_notes(conn: AsyncConnection) -> list[str]:
    # As text, so that a row that is not valid JSON is ignored like any other bad row.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == NOTES))
    ).scalar()
    if raw is None:
        return []
    try:
        held = json.loads(raw)
    except ValueError, RecursionError:
        return []
    if not isinstance(held, dict):
        return []
    return [sentence for sentence in held.values() if isinstance(sentence, str)]
