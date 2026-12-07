"""Read-only queries for the status command: the sources, their streams, the last run and the
issues that are still open."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, runs, sources, stream_hours, streams
from panoptes.pipeline.lifecycle import Status

# Far more than a small setup has; they bound what one status reads.
MAX_SOURCES = 100
MAX_STREAMS = 1_000
# The state of a stream whose container is no longer listed, which no container reports of itself.
GONE = "gone"
MAX_ISSUES = 500
_HOUR_MS = 3_600_000


@dataclass(frozen=True)
class SourceStatus:
    id: int
    name: str
    kind: str
    enabled: bool
    last_ok_ms: int | None
    unreachable_since_ms: int | None
    error: str | None


@dataclass(frozen=True)
class StreamStatus:
    source: str
    key: str
    name: str
    state: str
    restart_count: int
    events_last_hour: int
    last_event_ms: int | None
    last_event_age_s: int | None
    # Why the stream is not read, when it is not.
    no_logs: str | None
    error: str | None


@dataclass(frozen=True)
class RunStatus:
    id: int
    started_ms: int
    finished_ms: int | None
    events_read: int
    candidates: int
    patterns: int
    known_or_ignored: int
    new_issues: int
    truncated_streams: int
    errors: list[str]


@dataclass(frozen=True)
class IssueStatus:
    id: int
    source: str
    stream: str | None
    kind: str
    key: str
    title: str
    status: str
    hard_rule: bool
    level: int | None
    count: int
    first_seen_ms: int
    last_seen_ms: int


@dataclass(frozen=True)
class Overview:
    sources: list[SourceStatus]
    streams: list[StreamStatus]
    last_run: RunStatus | None
    issues: list[IssueStatus]


async def read_status(conn: AsyncConnection, now_ms: int) -> Overview:
    return Overview(
        sources=await _sources(conn),
        streams=await _streams(conn, now_ms),
        last_run=await _last_run(conn),
        issues=await _issues(conn),
    )


async def _sources(conn: AsyncConnection) -> list[SourceStatus]:
    c = sources.c
    rows = await conn.execute(
        select(
            c.id,
            c.name,
            c.kind,
            c.enabled,
            c.last_ok_ms,
            c.unreachable_since_ms,
            c.last_error.label("error"),
        )
        .order_by(c.id)
        .limit(MAX_SOURCES)
    )
    return [SourceStatus(**row._asdict()) for row in rows]


def events_last_hour(this_hour: int, last_hour: int, now_ms: int) -> int:
    # Counts are kept per clock hour, so the hour before is weighted by how much of it the last
    # sixty minutes still cover.
    covered = 1 - (now_ms % _HOUR_MS) / _HOUR_MS
    return this_hour + round(last_hour * covered)


def hour_events(now_ms: int) -> tuple[Any, Any]:
    """A stream's events in this clock hour and the one before, as columns of a query over
    `streams`, for `events_last_hour`."""
    hour = now_ms - now_ms % _HOUR_MS

    def events_in(start: int) -> Any:
        return func.coalesce(
            select(stream_hours.c.events)
            .where(stream_hours.c.stream_id == streams.c.id, stream_hours.c.hour_ms == start)
            .scalar_subquery(),
            0,
        )

    return events_in(hour).label("this_hour"), events_in(hour - _HOUR_MS).label("last_hour")


def no_logs_reason(*, ignored: bool, logs_available: bool, log_driver: str) -> str | None:
    """Why a stream is not read, or None when it is."""
    if ignored:
        return "ignored (labelled panoptes.ignore=true)"
    if not logs_available:
        return f"logs unavailable: the {log_driver} log driver cannot be read back"
    return None


async def _streams(conn: AsyncConnection, now_ms: int) -> list[StreamStatus]:
    c = streams.c
    rows = await conn.execute(
        select(
            sources.c.name.label("source"),
            c.key,
            c.name,
            c.status,
            c.health,
            c.gone,
            c.ignored,
            c.logs_available,
            c.log_driver,
            c.restart_count,
            c.last_event_ms,
            c.last_error,
            *hour_events(now_ms),
        )
        .join(sources, sources.c.id == c.source_id)
        .order_by(c.source_id, c.key)
        .limit(MAX_STREAMS)
    )
    found = []
    for row in rows:
        health = f" ({row.health})" if row.health else ""
        state = GONE if row.gone else f"{row.status}{health}"
        no_logs = no_logs_reason(
            ignored=row.ignored, logs_available=row.logs_available, log_driver=row.log_driver
        )
        found.append(
            StreamStatus(
                source=row.source,
                key=row.key,
                name=row.name,
                state=state,
                restart_count=row.restart_count,
                events_last_hour=events_last_hour(row.this_hour, row.last_hour, now_ms),
                last_event_ms=row.last_event_ms,
                last_event_age_s=(
                    None if row.last_event_ms is None else (now_ms - row.last_event_ms) // 1000
                ),
                no_logs=no_logs,
                error=row.last_error,
            )
        )
    return found


async def _last_run(conn: AsyncConnection) -> RunStatus | None:
    c = runs.c
    row = (
        await conn.execute(
            select(
                c.id,
                c.started_ms,
                c.finished_ms,
                c.events_read,
                c.candidates,
                c.patterns,
                c.known_or_ignored,
                c.new_issues,
                c.truncated_streams,
                c.error,
            )
            .order_by(c.id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    values = row._asdict()
    error = values.pop("error")
    return RunStatus(**values, errors=error.split("\n") if error else [])


async def _issues(conn: AsyncConnection) -> list[IssueStatus]:
    c = issues.c
    rows = await conn.execute(
        select(
            c.id,
            sources.c.name.label("source"),
            streams.c.key.label("stream"),
            c.kind,
            c.key,
            c.title,
            c.status,
            c.hard_rule,
            c.level,
            c.count,
            c.first_seen_ms,
            c.last_seen_ms,
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(c.status != Status.RESOLVED.value)
        .order_by(c.last_seen_ms.desc(), c.id.desc())
        .limit(MAX_ISSUES)
    )
    return [IssueStatus(**row._asdict()) for row in rows]
