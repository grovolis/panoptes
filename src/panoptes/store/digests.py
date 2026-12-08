"""The digests made, one for each period, and how far each got to its channels."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import deliveries, digests, notifications

DigestKind = Literal["summary", "list", "all_clear"]
Delivered = Literal["sent", "failed", "pending", "logged", "none"]
PAGE = 30


@dataclass(frozen=True)
class DigestRow:
    id: int
    period_start_ms: int
    period_end_ms: int
    created_ms: int
    kind: str
    delivered: Delivered


@dataclass(frozen=True)
class DigestDetail:
    row: DigestRow
    # Why it was made without the model: a gate's reason, `provider:<kind>`, `capped`,
    # `invalid_answer`, and the like.
    reason: str | None
    summary: Mapping[str, str] | None
    items: Sequence[Mapping[str, Any]]
    counts: Mapping[str, Any]
    muted: int
    ignored: int
    # Log issues of a source still learning, which only a digest from before the first look
    # counted.
    learning: int


async def last_period_end(conn: AsyncConnection) -> int | None:
    value = (await conn.execute(select(func.max(digests.c.period_end_ms)))).scalar()
    return None if value is None else int(value)


async def insert_digest(
    conn: AsyncConnection,
    *,
    period: tuple[int, int],
    created_ms: int,
    kind: DigestKind,
    reason: str | None,
    summary: Mapping[str, str] | None,
    items: Sequence[Mapping[str, Any]],
    counts: Mapping[str, Any],
    muted: int,
    ignored: int,
) -> int | None:
    """The new digest's id, or None, writing nothing, when one already ends where this does."""
    statement = (
        sqlite_insert(digests)
        .values(
            period_start_ms=period[0],
            period_end_ms=period[1],
            created_ms=created_ms,
            kind=kind,
            reason=reason,
            summary=None if summary is None else dict(summary),
            items=[dict(item) for item in items],
            counts={
                "sources": dict(counts),
                "muted": muted,
                "ignored": ignored,
            },
        )
        .on_conflict_do_nothing()
        .returning(digests.c.id)
    )
    found = (await conn.execute(statement)).scalar()
    return None if found is None else int(found)


def _delivered(statuses: set[str]) -> Delivered:
    """One word for the deliveries of a digest's notification: still going, then a failure,
    then sent, then only logged by a dry run."""
    if not statuses:
        return "none"
    if statuses & {"pending", "sending"}:
        return "pending"
    if "failed" in statuses:
        return "failed"
    if "sent" in statuses:
        return "sent"
    return "logged"


async def _statuses(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, set[str]]:
    found: dict[int, set[str]] = {digest_id: set() for digest_id in ids}
    if not ids:
        return found
    rows = await conn.execute(
        select(notifications.c.digest_id, deliveries.c.status)
        .select_from(deliveries.join(notifications))
        .where(notifications.c.digest_id.in_(list(ids)))
        .distinct()
    )
    for digest_id, status in rows:
        found[digest_id].add(status)
    return found


_COLUMNS = (
    digests.c.id,
    digests.c.period_start_ms,
    digests.c.period_end_ms,
    digests.c.created_ms,
    digests.c.kind,
)


async def list_digests(conn: AsyncConnection, before_id: int | None = None) -> list[DigestRow]:
    """The newest digests, at most a page of them, before `before_id` when it is given."""
    query = select(*_COLUMNS).order_by(digests.c.id.desc()).limit(PAGE)
    if before_id is not None:
        query = query.where(digests.c.id < before_id)
    rows = list(await conn.execute(query))
    statuses = await _statuses(conn, [row.id for row in rows])
    return [DigestRow(*row, _delivered(statuses[row.id])) for row in rows]


def _count(value: object) -> int:
    return value if type(value) is int else 0


async def get_digest(conn: AsyncConnection, digest_id: int) -> DigestDetail | None:
    row = (
        await conn.execute(
            select(
                *_COLUMNS,
                digests.c.reason,
                digests.c.summary,
                # `items` is also the name of a method of the column collection.
                digests.c["items"],
                digests.c.counts,
            ).where(digests.c.id == digest_id)
        )
    ).first()
    if row is None:
        return None
    statuses = await _statuses(conn, [digest_id])
    counts = row.counts if isinstance(row.counts, dict) else {}
    sources = counts.get("sources")
    items = row[7]
    return DigestDetail(
        DigestRow(row[0], row[1], row[2], row[3], row[4], _delivered(statuses[digest_id])),
        row.reason,
        row.summary if isinstance(row.summary, dict) else None,
        items if isinstance(items, list) else [],
        sources if isinstance(sources, dict) else {},
        _count(counts.get("muted")),
        _count(counts.get("ignored")),
        _count(counts.get("learning")),
    )


@dataclass(frozen=True)
class Neighbour:
    id: int
    period_end_ms: int


async def neighbours(
    conn: AsyncConnection, digest_id: int
) -> tuple[Neighbour | None, Neighbour | None]:
    """The digest made before this one and the one made after it, each None where there is
    none: the nearest id on either side, since ids need not follow one another."""
    columns = (digests.c.id, digests.c.period_end_ms)
    older = (
        await conn.execute(
            select(*columns).where(digests.c.id < digest_id).order_by(digests.c.id.desc()).limit(1)
        )
    ).first()
    newer = (
        await conn.execute(
            select(*columns).where(digests.c.id > digest_id).order_by(digests.c.id).limit(1)
        )
    ).first()
    return (
        None if older is None else Neighbour(int(older[0]), int(older[1])),
        None if newer is None else Neighbour(int(newer[0]), int(newer[1])),
    )


async def latest_digest(conn: AsyncConnection) -> DigestDetail | None:
    found = (
        await conn.execute(select(digests.c.id).order_by(digests.c.id.desc()).limit(1))
    ).scalar()
    return None if found is None else await get_digest(conn, int(found))


def _midnight(day: date, zone: tzinfo) -> int:
    return int(datetime.combine(day, time(), tzinfo=zone).timestamp() * 1000)


async def digest_on(conn: AsyncConnection, day: date, zone: tzinfo) -> DigestDetail | None:
    """The digest whose period ended on `day` in `zone`, the hub's time zone for its digests,
    which is the day the digest is dated by; the latest when the time of day moved and two did."""
    try:
        start, end = _midnight(day, zone), _midnight(day + timedelta(days=1), zone)
    except OverflowError, ValueError:
        # A day at the edge of the calendar, which no digest ends on.
        return None
    found = (
        await conn.execute(
            select(digests.c.id)
            .where(digests.c.period_end_ms >= start, digests.c.period_end_ms < end)
            .order_by(digests.c.period_end_ms.desc(), digests.c.id.desc())
            .limit(1)
        )
    ).scalar()
    return None if found is None else await get_digest(conn, int(found))
