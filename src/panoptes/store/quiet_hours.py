from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo

from sqlalchemy import delete, exists, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, quiet_hours, sources, streams

ALL_DAYS = 0b1111111
DAY_MINUTES = 24 * 60
MINUTE_MS = 60_000
MIN_MINUTES = 15
# How long before the hours end a linked log issue must have gone unseen to count as stopped, so
# that what was still going in their last minutes is told rather than resolved.
QUIET_STOPPED_MS = 15 * 60_000


# In the order of the bits, Monday first, as `datetime.weekday()` counts.
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def weekdays_of(days: Iterable[str]) -> int:
    return sum(1 << DAY_NAMES.index(day) for day in set(days))


def day_names(weekdays: int) -> tuple[str, ...]:
    return tuple(name for bit, name in enumerate(DAY_NAMES) if weekdays >> bit & 1)


def start_minute_of(clock: str) -> int:
    hours, minutes = clock.split(":")
    return int(hours) * 60 + int(minutes)


def clock_of(start_minute: int) -> str:
    return f"{start_minute // 60:02d}:{start_minute % 60:02d}"


@dataclass(frozen=True)
class QuietHours:
    id: int
    source_id: int | None
    stream_id: int | None
    # Monday is bit 0, as `datetime.weekday()` counts, and the day is the one the hours start on.
    weekdays: int
    start_minute: int
    minutes: int
    created_ms: int
    # `owner`, `suggestion`, or `trial` for hours Panoptes set alone and has not yet kept.
    origin: str
    # The beginnings of issues the hours held an alert for, and those of them they resolved
    # early because the problem had stopped.
    held: int = 0
    stopped: int = 0


@dataclass(frozen=True)
class Named:
    hours: QuietHours
    # The stream's name, or the source's for hours on a whole source.
    name: str
    host_id: int
    host: str


@dataclass(frozen=True)
class Open:
    quiet_hours_id: int
    source_id: int | None
    stream_id: int | None
    until_ms: int
    origin: str = "owner"


def occurrence_at(hours: QuietHours, now_ms: int, zone: tzinfo) -> int | None:
    """When the occurrence open at `now_ms` ends, or None. It starts inclusive and ends exclusive.

    Only the occurrences that start on the local day of `now_ms` or the day before can be open,
    since they last at most a day. An occurrence lasts `minutes` of elapsed time from its start, so
    a night the clocks change is one hour longer or shorter on the wall clock, and a start time that
    comes twice (clocks going back) or never (going forward) is read as `datetime` reads it, the
    first time and the offset before the change.
    """
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    for day in (today, today - timedelta(days=1)):
        if not hours.weekdays >> day.weekday() & 1:
            continue
        clock = time(hours.start_minute // 60, hours.start_minute % 60)
        started_ms = round(datetime.combine(day, clock, tzinfo=zone).timestamp() * 1000)
        ends_ms = started_ms + hours.minutes * MINUTE_MS
        if started_ms <= now_ms < ends_ms:
            return ends_ms
    return None


NOT_ONE_SCOPE = "Quiet hours are for a source or for one stream, not both or neither."
NO_WEEKDAY = "Quiet hours need at least one weekday."
START_OUTSIDE_DAY = "Quiet hours start within a day."
LENGTH = f"Quiet hours last from {MIN_MINUTES} minutes to a day."


def check_quiet_hours(
    *,
    source_id: int | None,
    stream_id: int | None,
    weekdays: int,
    start_minute: int,
    minutes: int,
) -> str | None:
    """What is wrong with quiet hours as given, as a fixed sentence, or None. Every way hours are
    made goes through it: a suggestion accepted and an assistant's proposal alike."""
    if (source_id is None) == (stream_id is None):
        return NOT_ONE_SCOPE
    if not 1 <= weekdays <= ALL_DAYS:
        return NO_WEEKDAY
    if not 0 <= start_minute < DAY_MINUTES:
        return START_OUTSIDE_DAY
    if not MIN_MINUTES <= minutes <= DAY_MINUTES:
        return LENGTH
    return None


async def add(
    conn: AsyncConnection,
    *,
    source_id: int | None = None,
    stream_id: int | None = None,
    weekdays: int,
    start_minute: int,
    minutes: int,
    now_ms: int,
    origin: str,
) -> int:
    problem = check_quiet_hours(
        source_id=source_id,
        stream_id=stream_id,
        weekdays=weekdays,
        start_minute=start_minute,
        minutes=minutes,
    )
    if problem is not None:
        raise ValueError(problem)
    created = await conn.execute(
        insert(quiet_hours)
        .values(
            source_id=source_id,
            stream_id=stream_id,
            weekdays=weekdays,
            start_minute=start_minute,
            minutes=minutes,
            created_ms=now_ms,
            origin=origin,
        )
        .returning(quiet_hours.c.id)
    )
    return int(created.scalar_one())


async def remove(conn: AsyncConnection, quiet_hours_id: int) -> bool:
    # The row going would null the link by itself, but `quiet_until_ms` would stay on an issue
    # nothing holds.
    await conn.execute(
        update(issues)
        .where(issues.c.quiet_hours_id == quiet_hours_id)
        .values(quiet_hours_id=None, quiet_until_ms=None)
    )
    result = await conn.execute(delete(quiet_hours).where(quiet_hours.c.id == quiet_hours_id))
    return result.rowcount > 0


async def origin_of(conn: AsyncConnection, quiet_hours_id: int) -> str | None:
    """Who set the hours, or None when they are gone."""
    found: str | None = await conn.scalar(
        select(quiet_hours.c.origin).where(quiet_hours.c.id == quiet_hours_id)
    )
    return found


async def keep_trial(conn: AsyncConnection, quiet_hours_id: int) -> bool:
    """Make hours on trial a suggestion the owner accepted; whether there were such hours."""
    kept = await conn.execute(
        update(quiet_hours)
        .where(quiet_hours.c.id == quiet_hours_id, quiet_hours.c.origin == "trial")
        .values(origin="suggestion")
    )
    return kept.rowcount > 0


async def listing(conn: AsyncConnection) -> list[QuietHours]:
    rows = await conn.execute(select(quiet_hours).order_by(quiet_hours.c.id))
    return [QuietHours(**row._mapping) for row in rows]


async def named(conn: AsyncConnection) -> list[Named]:
    """Every row with what it is for, for showing to the owner."""
    # A stream's row reaches its source through the stream, so the join is on whichever it names.
    host_id = func.coalesce(quiet_hours.c.source_id, streams.c.source_id)
    rows = await conn.execute(
        select(
            quiet_hours,
            streams.c.name.label("stream_name"),
            sources.c.id.label("host_id"),
            sources.c.name.label("host"),
        )
        .select_from(
            quiet_hours.outerjoin(streams, streams.c.id == quiet_hours.c.stream_id).join(
                sources, sources.c.id == host_id
            )
        )
        .order_by(quiet_hours.c.id)
    )
    found = []
    for row in rows:
        values = dict(row._mapping)
        stream_name, host_id, host = (values.pop(k) for k in ("stream_name", "host_id", "host"))
        found.append(Named(QuietHours(**values), stream_name or host, host_id, host))
    return found


async def for_scope(
    conn: AsyncConnection, source_id: int, stream_id: int | None
) -> list[QuietHours]:
    """The hours of the stream, if there is one, and of its source."""
    scope = quiet_hours.c.source_id == source_id
    if stream_id is not None:
        scope = or_(scope, quiet_hours.c.stream_id == stream_id)
    rows = await conn.execute(select(quiet_hours).where(scope).order_by(quiet_hours.c.id))
    return [QuietHours(**row._mapping) for row in rows]


async def open_now(conn: AsyncConnection, now_ms: int, zone: tzinfo) -> list[Open]:
    found = []
    for hours in await listing(conn):
        until_ms = occurrence_at(hours, now_ms, zone)
        if until_ms is not None:
            found.append(Open(hours.id, hours.source_id, hours.stream_id, until_ms, hours.origin))
    return found


async def link_quiet(
    conn: AsyncConnection,
    issue_id: int,
    source_id: int,
    stream_id: int | None,
    opened: Sequence[Open],
    *,
    hard_rule: bool,
    escalated: bool = False,
) -> int | None:
    """Link the issue to the open quiet hours of its stream or source that end latest, or end its
    link when none are open, so that a beginning outside them is not held by hours long over.
    Hours on trial, which Panoptes set alone, never hold an issue that got worse."""
    if hard_rule:
        return None
    matching = sorted(
        (
            o
            for o in opened
            if (o.source_id == source_id or (stream_id is not None and o.stream_id == stream_id))
            and not (escalated and o.origin == "trial")
        ),
        key=lambda o: (-o.until_ms, o.quiet_hours_id),
    )
    for chosen in matching:
        # The hours were read at the pass's start, and the owner may have removed them since.
        linked = await conn.execute(
            update(issues)
            .where(
                issues.c.id == issue_id,
                exists().where(quiet_hours.c.id == chosen.quiet_hours_id),
            )
            .values(quiet_hours_id=chosen.quiet_hours_id, quiet_until_ms=chosen.until_ms)
        )
        if linked.rowcount:
            # Counted on the hours, as a rule's matches are on the rule, for the account of
            # what they have done.
            await conn.execute(
                update(quiet_hours)
                .where(quiet_hours.c.id == chosen.quiet_hours_id)
                .values(held=quiet_hours.c.held + 1)
            )
            return chosen.quiet_hours_id
    await unlink_quiet(conn, issue_id)
    return None


async def count_stopped(conn: AsyncConnection, quiet_hours_id: int) -> None:
    """Count an issue the hours resolved early because its problem had stopped."""
    await conn.execute(
        update(quiet_hours)
        .where(quiet_hours.c.id == quiet_hours_id)
        .values(stopped=quiet_hours.c.stopped + 1)
    )


async def unlink_quiet(conn: AsyncConnection, issue_id: int) -> None:
    await conn.execute(
        update(issues)
        .where(issues.c.id == issue_id)
        .values(quiet_hours_id=None, quiet_until_ms=None)
    )
