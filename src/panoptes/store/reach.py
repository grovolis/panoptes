"""The periods each host could not be read: written as the passes find a host out of reach and
back, and read for the hosts page's line of reach. Nothing here reads a source."""

from dataclasses import dataclass

from sqlalchemy import case, func, literal, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import maintenance_events, maintenance_windows, outages, sources


async def open_outage(conn: AsyncConnection, source_id: int, since_ms: int, now_ms: int) -> None:
    """Keep the period that began at `since_ms`, unless one is open already. The source keeps that
    start while it is turned off, so a period already closed after it begins again now."""
    o = outages.c
    closed_last = select(func.max(o.end_ms)).where(o.source_id == source_id).scalar_subquery()
    await conn.execute(
        insert(outages)
        .from_select(
            ["source_id", "start_ms"],
            select(
                literal(source_id),
                case((func.coalesce(closed_last, since_ms) > since_ms, now_ms), else_=since_ms),
            ),
        )
        .on_conflict_do_nothing()
    )


async def close_outage(conn: AsyncConnection, source_id: int, now_ms: int) -> None:
    o = outages.c
    await conn.execute(
        update(outages).where(o.source_id == source_id, o.end_ms.is_(None)).values(end_ms=now_ms)
    )


@dataclass(frozen=True)
class Stretch:
    start_ms: int
    # None while it lasts.
    end_ms: int | None


@dataclass(frozen=True)
class HostReach:
    source_id: int
    outages: list[Stretch]
    maintenance: list[Stretch]


async def read_reach(conn: AsyncConnection, *, from_ms: int, now_ms: int) -> list[HostReach]:
    """For each source, in id order, the periods it was out of reach and the windows of
    maintenance on it that overlap `from_ms` to `now_ms`, oldest first."""
    source_ids = list((await conn.execute(select(sources.c.id).order_by(sources.c.id))).scalars())
    o = outages.c
    rows = await conn.execute(
        select(o.source_id, o.start_ms, o.end_ms)
        .where(
            o.source_id.in_(source_ids),
            o.start_ms <= now_ms,
            (o.end_ms.is_(None)) | (o.end_ms >= from_ms),
        )
        .order_by(o.source_id, o.start_ms, o.id)
    )
    down: dict[int, list[Stretch]] = {}
    for source_id, start_ms, end_ms in rows:
        down.setdefault(source_id, []).append(Stretch(start_ms, end_ms))
    w, e = maintenance_windows.c, maintenance_events.c
    # A window is on the sources its events were seen on, as the lanes mark it.
    found = await conn.execute(
        select(e.source_id, w.start_ms, w.end_ms)
        .distinct()
        .select_from(maintenance_events.join(maintenance_windows, w.id == e.window_id))
        .where(e.source_id.in_(source_ids), w.start_ms <= now_ms, w.end_ms >= from_ms)
        .order_by(e.source_id, w.start_ms)
    )
    windows: dict[int, list[Stretch]] = {}
    for source_id, start_ms, end_ms in found:
        windows.setdefault(source_id, []).append(Stretch(start_ms, end_ms))
    return [
        HostReach(source_id, down.get(source_id, []), windows.get(source_id, []))
        for source_id in source_ids
    ]
