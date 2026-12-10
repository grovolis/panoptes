"""The times a stream logged far more than it usually does: the hours a spike is judged against,
keeping one while it lasts and ending it, and reading them for an issue, a stream or a digest."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issues,
    patterns,
    sources,
    spikes,
    stream_hours,
    stream_read_hours,
    streams,
)
from panoptes.pipeline.spikes import TOP, USUAL_HOURS, Grew, Spiking

HOUR_MS = 3_600_000
# A spike ends once a pass finds its stream back under the bar this long after it was last over.
CALM_MS = HOUR_MS


@dataclass(frozen=True)
class Spike:
    id: int
    stream_id: int
    start_ms: int
    last_ms: int
    end_ms: int | None
    lines: int
    usual: int
    times_usual: int
    top: list[Grew]


@dataclass(frozen=True)
class NamedSpike:
    spike: Spike
    stream: str
    source: str


async def usual_hours(conn: AsyncConnection, stream_id: int, hour_ms: int) -> list[int]:
    """The events of each hour of the stream read whole in the week before `hour_ms`, an hour
    read with nothing in it as none."""
    r, h = stream_read_hours.c, stream_hours.c
    rows = await conn.execute(
        select(h.events)
        .select_from(
            stream_read_hours.outerjoin(
                stream_hours, and_(h.stream_id == r.stream_id, h.hour_ms == r.hour_ms)
            )
        )
        .where(
            r.stream_id == stream_id,
            r.hour_ms >= hour_ms - USUAL_HOURS * HOUR_MS,
            r.hour_ms < hour_ms,
        )
    )
    return [events or 0 for events in rows.scalars()]


async def hour_events(conn: AsyncConnection, stream_id: int, hour_ms: int) -> int:
    h = stream_hours.c
    found = await conn.execute(
        select(h.events).where(h.stream_id == stream_id, h.hour_ms == hour_ms)
    )
    return found.scalar() or 0


async def pattern_rates(
    conn: AsyncConnection, stream_id: int, counts: dict[str, int], now_ms: int
) -> dict[str, float]:
    """The usual hourly rate, before this batch, of the patterns most counted in it: what each
    had been counted, over the hours since it was first seen. A pattern first seen within the
    hour has none."""
    most = sorted(counts, key=lambda fp: (-counts[fp], fp))[:TOP]
    if not most:
        return {}
    p = patterns.c
    rows = await conn.execute(
        select(p.fingerprint, p.count.label("seen"), p.first_seen_ms).where(
            p.stream_id == stream_id, p.fingerprint.in_(most)
        )
    )
    rates: dict[str, float] = {}
    for row in rows:
        before = row.seen - counts.get(row.fingerprint, 0)
        hours = (now_ms - row.first_seen_ms) / HOUR_MS
        if before > 0 and hours >= 1:
            rates[row.fingerprint] = before / hours
    return rates


async def keep(
    conn: AsyncConnection,
    stream_id: int,
    spiking: Spiking,
    top: Sequence[Grew],
    *,
    hour_ms: int,
    now_ms: int,
) -> None:
    """Begin a spike, or carry on the one going, keeping the busiest hour's numbers."""
    open_ = await _open(conn, stream_id)
    stored = [_grew_json(g) for g in top]
    if open_ is None:
        await conn.execute(
            insert(spikes).values(
                stream_id=stream_id,
                start_ms=hour_ms,
                last_ms=now_ms,
                lines=spiking.lines,
                usual=spiking.usual,
                times_usual=spiking.times_usual,
                top=stored,
                created_ms=now_ms,
            )
        )
        return
    busier = spiking.lines >= open_.lines
    await conn.execute(
        update(spikes)
        .where(spikes.c.id == open_.id)
        .values(
            last_ms=now_ms,
            **(
                {
                    "lines": spiking.lines,
                    "usual": spiking.usual,
                    "times_usual": spiking.times_usual,
                    "top": stored,
                }
                if busier
                else {}
            ),
        )
    )


async def calm(conn: AsyncConnection, stream_id: int, now_ms: int) -> None:
    """End the stream's spike once it has been under the bar for `CALM_MS`."""
    c = spikes.c
    await conn.execute(
        update(spikes)
        .where(c.stream_id == stream_id, c.end_ms.is_(None), c.last_ms <= now_ms - CALM_MS)
        .values(end_ms=c.last_ms)
    )


async def during(conn: AsyncConnection, stream_id: int, at_ms: int) -> Spike | None:
    """The stream's spike that `at_ms` fell in, from the start of its first hour to its last
    pass, or to now while it lasts."""
    c = spikes.c
    row = (
        await conn.execute(
            select(spikes)
            .where(
                c.stream_id == stream_id,
                c.start_ms <= at_ms,
                or_(c.end_ms.is_(None), c.last_ms >= at_ms),
            )
            .order_by(c.start_ms.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else _spike(row)


async def for_issues(conn: AsyncConnection, issue_ids: Sequence[int]) -> dict[int, Spike]:
    """For each issue of a stream, the spike its stream was in when it last began, if any."""
    if not issue_ids:
        return {}
    i = issues.c
    rows = await conn.execute(
        select(i.id, i.stream_id, i.onset_ms).where(
            i.id.in_(list(issue_ids)), i.stream_id.is_not(None)
        )
    )
    found: dict[int, Spike] = {}
    for row in rows.all():
        spike = await during(conn, row.stream_id, row.onset_ms)
        if spike is not None:
            found[row.id] = spike
    return found


async def in_period(conn: AsyncConnection, since_ms: int, until_ms: int) -> list[NamedSpike]:
    """The spikes of any stream that were going at some time in the period, the busiest first."""
    c, st, so = spikes.c, streams.c, sources.c
    rows = await conn.execute(
        select(spikes, st.name.label("stream_name"), so.name.label("source_name"))
        .join(streams, st.id == c.stream_id)
        .join(sources, so.id == st.source_id)
        .where(c.start_ms < until_ms, c.last_ms >= since_ms)
        .order_by(c.times_usual.desc(), c.id)
    )
    return [NamedSpike(_spike(row), row.stream_name, row.source_name) for row in rows]


async def _open(conn: AsyncConnection, stream_id: int) -> Spike | None:
    c = spikes.c
    row = (
        await conn.execute(select(spikes).where(c.stream_id == stream_id, c.end_ms.is_(None)))
    ).first()
    return None if row is None else _spike(row)


def _grew_json(grew: Grew) -> dict[str, Any]:
    return {
        "fingerprint": grew.fingerprint,
        "count": grew.count,
        "times_usual": grew.times_usual,
        "example": grew.example,
    }


def _spike(row: Any) -> Spike:
    top = row.top if isinstance(row.top, list) else []
    return Spike(
        row.id,
        row.stream_id,
        row.start_ms,
        row.last_ms,
        row.end_ms,
        row.lines,
        row.usual,
        row.times_usual,
        [
            Grew(
                str(g.get("fingerprint", "")),
                int(g.get("count", 0)),
                None if g.get("times_usual") is None else int(g["times_usual"]),
                str(g.get("example", "")),
            )
            for g in top
            if isinstance(g, dict)
        ],
    )
