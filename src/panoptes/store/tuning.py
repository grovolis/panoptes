"""What the Tuning page reads of its own: how much each of its tabs holds, what the rules took
of the day's candidate lines, and the pins the owner or a suggestion set."""

from dataclasses import dataclass

from sqlalchemy import ColumnElement, Table, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    facts,
    ignore_rules,
    issues,
    quiet_hours,
    routines,
    runs,
    sources,
    streams,
    suggestions,
)
from panoptes.store.suggestions import Status
from panoptes.store.views import Ref

MAX_PINNED_ISSUES = 200
MAX_PINNED_STREAMS = 500


@dataclass(frozen=True)
class Counts:
    suggestions: int
    facts: int
    rules: int
    # The streams with a pin and the issues with one of their own.
    severity: int
    quiet_hours: int
    routines: int
    # The hosts still in their first days.
    learning: int


@dataclass(frozen=True)
class Today:
    # The candidate lines of the passes since the page's midnight, and those of them an ignore
    # rule took.
    candidates: int
    ignored: int


@dataclass(frozen=True)
class PinnedStream:
    id: int
    name: str
    pin: str
    # `owner` or `suggestion`.
    origin: str | None
    source: Ref


@dataclass(frozen=True)
class PinnedIssue:
    id: int
    title: str
    pin: str
    status: str
    last_seen_ms: int
    source: Ref
    stream: Ref | None


@dataclass(frozen=True)
class Pins:
    streams: list[PinnedStream]
    issues: list[PinnedIssue]
    issues_total: int


# A stream the host no longer lists keeps its pin for when it comes back, until housekeeping
# forgets the stream, but there is nothing of it to tune meanwhile.
_PINNED_STREAM = (streams.c.pin.is_not(None), streams.c.gone.is_(False))
_PINNED_ISSUE = (issues.c.pin.is_not(None),)


async def _count(conn: AsyncConnection, table: Table, *where: ColumnElement[bool]) -> int:
    return int(await conn.scalar(select(func.count()).select_from(table).where(*where)) or 0)


async def read_counts(conn: AsyncConnection, now_ms: int) -> Counts:
    return Counts(
        suggestions=await _count(conn, suggestions, suggestions.c.status == Status.OPEN),
        facts=await _count(conn, facts),
        rules=await _count(conn, ignore_rules),
        severity=await _count(conn, streams, *_PINNED_STREAM)
        + await _count(conn, issues, *_PINNED_ISSUE),
        quiet_hours=await _count(conn, quiet_hours),
        routines=await _count(conn, routines),
        learning=await _count(
            conn, sources, sources.c.enabled.is_(True), sources.c.learning_until_ms > now_ms
        ),
    )


async def read_today(conn: AsyncConnection, day_start_ms: int) -> Today:
    r = runs.c
    row = (
        await conn.execute(
            select(
                func.coalesce(func.sum(r.candidates), 0),
                func.coalesce(func.sum(r.ignored_events), 0),
            ).where(r.started_ms >= day_start_ms, r.finished_ms.is_not(None))
        )
    ).one()
    return Today(candidates=int(row[0]), ignored=int(row[1]))


async def read_pins(conn: AsyncConnection) -> Pins:
    s, i = streams.c, issues.c
    stream_rows = await conn.execute(
        select(s.id, s.name, s.pin, s.pin_origin, s.source_id, sources.c.name.label("host"))
        .join(sources, sources.c.id == s.source_id)
        .where(*_PINNED_STREAM)
        .order_by(sources.c.name, s.name, s.id)
        .limit(MAX_PINNED_STREAMS)
    )
    issue_rows = await conn.execute(
        select(
            i.id,
            i.title,
            i.pin,
            i.status,
            i.last_seen_ms,
            i.source_id,
            sources.c.name.label("host"),
            i.stream_id,
            s.name.label("stream_name"),
        )
        .join(sources, sources.c.id == i.source_id)
        .outerjoin(streams, s.id == i.stream_id)
        .where(*_PINNED_ISSUE)
        .order_by(i.last_seen_ms.desc(), i.id.desc())
        .limit(MAX_PINNED_ISSUES)
    )
    return Pins(
        streams=[
            PinnedStream(
                id=row.id,
                name=row.name,
                pin=row.pin,
                origin=row.pin_origin,
                source=Ref(row.source_id, row.host),
            )
            for row in stream_rows
        ],
        issues=[
            PinnedIssue(
                id=row.id,
                title=row.title,
                pin=row.pin,
                status=row.status,
                last_seen_ms=row.last_seen_ms,
                source=Ref(row.source_id, row.host),
                stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
            )
            for row in issue_rows
        ],
        issues_total=await _count(conn, issues, *_PINNED_ISSUE),
    )


async def routine_hosts(conn: AsyncConnection) -> list[Ref]:
    """The hosts that have a routine, or one offered and not yet decided, by name."""
    kept = select(routines.c.source_id)
    offered = select(suggestions.c.source_id).where(
        suggestions.c.kind == "routine", suggestions.c.status == Status.OPEN
    )
    rows = await conn.execute(
        select(sources.c.id, sources.c.name)
        .where(sources.c.id.in_(kept) | sources.c.id.in_(offered))
        .order_by(sources.c.name, sources.c.id)
    )
    return [Ref(row.id, row.name) for row in rows]
