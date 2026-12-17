"""Watches suggested from the spot checks: a service from which the owner said at least two of the
silences Panoptes kept in the last 30 days should have reached them is offered a watch that sends
its issues to the digest and alerts on one still open after two hours. No model is asked, and
Panoptes never makes one by itself: what it learnt makes it louder, but only the owner says how
much louder."""

from collections import defaultdict
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issues, sources, spot_checks, streams, watches
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store import watches as watches_store
from panoptes.store.spot_checks import MISSED
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    NotApplicable,
    Proposed,
    Suggestion,
)

KIND = "watch"
DAYS = 30
MIN_MISSED = 2
# What the suggestion offers: a quiet watch that only speaks up for what lasts.
CHOICE = watches_store.Choice(loud="alert", cadence="escalate", every_minutes=120)

WHY = (
    "In the last {days} days you said {missed} of the {checked} spot checks drawn from {stream} on "
    "{host} should have reached you."
)
GONE = "This stream is no longer there."
UNDO_GONE = "This watch has already been removed."


async def proposals(conn: AsyncConnection, now_ms: int) -> list[Proposed]:
    c, i = spot_checks.c, issues.c
    rows = await conn.execute(
        select(c.id, c.answer, i.stream_id)
        .join(issues, i.id == c.issue_id)
        .where(
            c.answer.is_not(None),
            c.answered_ms >= now_ms - DAYS * DAY_MS,
            i.stream_id.is_not(None),
        )
    )
    checked: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        checked[row.stream_id].append(row)
    found: list[Proposed] = []
    for stream_id, answers in sorted(checked.items()):
        missed = [row.id for row in answers if row.answer == MISSED]
        if len(missed) < MIN_MISSED:
            continue
        stream = (
            await conn.execute(
                select(streams.c.name, streams.c.source_id, sources.c.name.label("host"))
                .join(sources, sources.c.id == streams.c.source_id)
                .where(
                    streams.c.id == stream_id,
                    streams.c.gone.is_(False),
                    # A service the owner already watches whole is not offered again.
                    ~exists().where(
                        watches.c.scope == watches_store.STREAM,
                        watches.c.stream_id == stream_id,
                    ),
                )
            )
        ).first()
        if stream is None:
            continue
        found.append(
            Proposed(
                dedupe_key=f"stream:{stream_id}",
                title=f"Watch {stream.name} on {stream.host}",
                why=WHY.format(
                    days=DAYS,
                    missed=len(missed),
                    checked=len(answers),
                    stream=stream.name,
                    host=stream.host,
                ),
                proposal={
                    "stream_id": stream_id,
                    "loud": CHOICE.loud,
                    "cadence": CHOICE.cadence,
                    "every_minutes": CHOICE.every_minutes,
                },
                evidence={"check_ids": missed, "missed": len(missed), "checked": len(answers)},
                strength=len(missed),
                source_id=stream.source_id,
                stream_id=stream_id,
            )
        )
    return found


class Watching:
    name = "watching"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.connect() as conn:
            return Produced(proposed=await proposals(conn, now_ms))


WATCHING = Watching()


class MakeWatch:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        proposal = suggestion.proposal
        choice = watches_store.Choice(
            loud=str(proposal["loud"]),
            cadence=str(proposal["cadence"]),
            every_minutes=int(proposal["every_minutes"]),
        )
        try:
            made = await watches_store.make_on_stream(
                conn, int(proposal["stream_id"]), choice, now_ms
            )
        except ValueError as refused:
            raise NotApplicable(str(refused)) from None
        if made is None:
            raise NotApplicable(GONE)
        return {"watch_id": made.id}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        if not await watches_store.remove(conn, int(applied["watch_id"])):
            raise NotApplicable(UNDO_GONE)


APPLIERS[KIND] = MakeWatch()
