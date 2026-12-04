"""The routines the owner accepted, their judged runs, and the ones offered on the Learning page."""

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, routine_runs, routines, sources, streams, suggestions
from panoptes.pipeline.bursts import WHOLE
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.routines import Schedule
from panoptes.store.needs import needs_filter, rank

ON_MISS = ("digest", "alert")
_MIN_MS = 60_000


@dataclass(frozen=True)
class Routine:
    id: int
    source_id: int
    stream_id: int
    fingerprint: str
    name: str
    schedule: Schedule
    usual_minutes: int
    long_minutes: int
    on_miss: str
    origin: str
    suggestion_id: int | None
    created_ms: int
    judged_ms: int | None


@dataclass(frozen=True)
class Run:
    slot_ms: int
    start_ms: int | None
    end_ms: int | None
    state: str


def _routine(row: Any) -> Routine:
    return Routine(
        id=row.id,
        source_id=row.source_id,
        stream_id=row.stream_id,
        fingerprint=row.fingerprint,
        name=row.name,
        schedule=Schedule(
            row.period_minutes, row.weekdays, row.phase_minute, row.tolerance_minutes
        ),
        usual_minutes=row.usual_minutes,
        long_minutes=row.long_minutes,
        on_miss=row.on_miss,
        origin=row.origin,
        suggestion_id=row.suggestion_id,
        created_ms=row.created_ms,
        judged_ms=row.judged_ms,
    )


async def create(
    conn: AsyncConnection,
    *,
    source_id: int,
    stream_id: int,
    name: str,
    schedule: Schedule,
    usual_minutes: int,
    long_minutes: int,
    origin: str,
    now_ms: int,
    suggestion_id: int | None = None,
    on_miss: str = "digest",
    fingerprint: str = WHOLE,
) -> int:
    result = await conn.execute(
        insert(routines)
        .values(
            source_id=source_id,
            stream_id=stream_id,
            fingerprint=fingerprint,
            members=[],
            name=name,
            usual_minutes=usual_minutes,
            long_minutes=long_minutes,
            on_miss=on_miss,
            origin=origin,
            suggestion_id=suggestion_id,
            # Judged from now on, never over the slots before it was accepted.
            judged_ms=now_ms,
            created_ms=now_ms,
            **schedule.as_dict(),
        )
        .returning(routines.c.id)
    )
    return int(result.scalar_one())


async def get(conn: AsyncConnection, routine_id: int) -> Routine | None:
    row = (await conn.execute(select(routines).where(routines.c.id == routine_id))).one_or_none()
    return None if row is None else _routine(row)


async def for_stream(conn: AsyncConnection, stream_id: int) -> Routine | None:
    row = (
        await conn.execute(
            select(routines).where(
                routines.c.stream_id == stream_id, routines.c.fingerprint == WHOLE
            )
        )
    ).one_or_none()
    return None if row is None else _routine(row)


async def for_source(conn: AsyncConnection, source_id: int) -> list[Routine]:
    rows = await conn.execute(
        select(routines).where(routines.c.source_id == source_id).order_by(routines.c.id)
    )
    return [_routine(row) for row in rows]


async def every(conn: AsyncConnection) -> list[Routine]:
    rows = await conn.execute(select(routines).order_by(routines.c.id))
    return [_routine(row) for row in rows]


async def delete_routine(conn: AsyncConnection, routine_id: int) -> bool:
    result = await conn.execute(delete(routines).where(routines.c.id == routine_id))
    return result.rowcount == 1


async def forget(conn: AsyncConnection, routine_id: int, now_ms: int) -> bool:
    """Delete a routine and its runs. The suggestion it was accepted from counts as dismissed from
    now, so that the same routine is not offered again for as long as a dismissed one is not."""
    found = await get(conn, routine_id)
    if found is None:
        return False
    if found.suggestion_id is not None:
        await conn.execute(
            update(suggestions)
            .where(suggestions.c.id == found.suggestion_id, suggestions.c.status == "accepted")
            .values(
                status="dismissed",
                decided_ms=now_ms,
                applied=None,
                revision=suggestions.c.revision + 1,
            )
        )
    return await delete_routine(conn, routine_id)


async def rename(conn: AsyncConnection, routine_id: int, name: str) -> bool:
    result = await conn.execute(
        update(routines).where(routines.c.id == routine_id).values(name=name)
    )
    return result.rowcount == 1


async def set_on_miss(conn: AsyncConnection, routine_id: int, on_miss: str) -> bool:
    result = await conn.execute(
        update(routines).where(routines.c.id == routine_id).values(on_miss=on_miss)
    )
    return result.rowcount == 1


async def runs_since(
    conn: AsyncConnection, routine_ids: Sequence[int], from_ms: int
) -> dict[int, list[Run]]:
    found: dict[int, list[Run]] = {i: [] for i in routine_ids}
    if not routine_ids:
        return found
    r = routine_runs.c
    for routine_id, slot, start, end, state in await conn.execute(
        select(r.routine_id, r.slot_ms, r.start_ms, r.end_ms, r.state)
        .where(r.routine_id.in_(list(routine_ids)), r.slot_ms >= from_ms)
        .order_by(r.routine_id, r.slot_ms)
    ):
        found[routine_id].append(Run(slot, start, end, state))
    return found


async def last_runs(conn: AsyncConnection, routine_ids: Sequence[int]) -> dict[int, Run]:
    """Each routine's latest run that began, however long ago."""
    if not routine_ids:
        return {}
    r = routine_runs.c
    latest = (
        select(r.routine_id, func.max(r.slot_ms).label("slot_ms"))
        .where(r.routine_id.in_(list(routine_ids)), r.start_ms.is_not(None))
        .group_by(r.routine_id)
        .subquery()
    )
    rows = await conn.execute(
        select(r.routine_id, r.slot_ms, r.start_ms, r.end_ms, r.state).join(
            latest, (latest.c.routine_id == r.routine_id) & (latest.c.slot_ms == r.slot_ms)
        )
    )
    return {row.routine_id: Run(row.slot_ms, row.start_ms, row.end_ms, row.state) for row in rows}


@dataclass(frozen=True)
class Offered:
    suggestion_id: int
    stream_id: int
    stream_name: str
    name: str
    schedule: Schedule


async def offered(conn: AsyncConnection, source_id: int) -> list[Offered]:
    """The routines of the host waiting on the Learning page."""
    g, s = suggestions.c, streams.c
    rows = await conn.execute(
        select(g.id, g.proposal, g.evidence, s.id.label("stream_id"), s.name)
        .join(streams, s.id == g.stream_id)
        .where(g.kind == "routine", g.status == "open", g.source_id == source_id)
        .order_by(g.id)
    )
    found = []
    for row in rows:
        try:
            p = row.proposal
            schedule = Schedule(
                int(p["period_minutes"]),
                int(p["weekdays"]),
                int(p["phase_minute"]),
                int(p["tolerance_minutes"]),
            )
            name = str(row.evidence["name"])
        except KeyError, TypeError, ValueError:
            continue
        found.append(Offered(row.id, row.stream_id, row.name, name, schedule))
    return found


async def refresh_lengths(conn: AsyncConnection, recent: int) -> None:
    """Take each routine's usual length again from its latest closed runs. It is a figure, not a
    rule, and changes nothing the owner chose."""
    r = routine_runs.c
    for routine in await every(conn):
        rows = (
            await conn.execute(
                select(r.start_ms, r.end_ms)
                .where(
                    r.routine_id == routine.id,
                    r.state.in_(("ok", "late")),
                    r.start_ms.is_not(None),
                    r.end_ms.is_not(None),
                )
                .order_by(r.slot_ms.desc())
                .limit(recent)
            )
        ).all()
        if not rows:
            continue
        lengths = sorted((end - start) / _MIN_MS for start, end in rows)
        usual = max(1, round(median(lengths)))
        long = max(usual, round(lengths[min(len(lengths) - 1, int(0.9 * len(lengths)))]))
        if (usual, long) != (routine.usual_minutes, routine.long_minutes):
            await conn.execute(
                update(routines)
                .where(routines.c.id == routine.id)
                .values(usual_minutes=usual, long_minutes=long)
            )


# The keys of a routine's two observations. A routine has one issue at a time, since a run that
# overruns has begun and a miss ends when one begins.
MISSED = "routine_missed"
OVERRAN = "routine_overran"


def observation_keys(routine_id: int) -> tuple[str, str]:
    return f"{MISSED}:{routine_id}", f"{OVERRAN}:{routine_id}"


async def stream_names(conn: AsyncConnection, stream_ids: Sequence[int]) -> dict[int, str]:
    if not stream_ids:
        return {}
    s = streams.c
    rows = await conn.execute(select(s.id, s.name).where(s.id.in_(list(stream_ids))))
    return {stream_id: name for stream_id, name in rows}


async def open_issues(
    conn: AsyncConnection, routine_ids: Sequence[int], now_ms: int
) -> dict[int, dict[str, Any]]:
    """Each routine's unresolved issue, and whether it needs the owner as the Issues page says."""
    if not routine_ids:
        return {}
    by_key = {f"obs:{key}": i for i in routine_ids for key in observation_keys(i)}
    i = issues.c
    needs = and_(rank().is_not(None), *needs_filter(now_ms))
    rows = await conn.execute(
        select(i.id, i.key, needs.label("needs"))
        .select_from(
            issues.join(sources, sources.c.id == i.source_id).outerjoin(
                streams, streams.c.id == i.stream_id
            )
        )
        .where(
            i.kind == "observation",
            i.key.in_(list(by_key)),
            i.status != str(Status.RESOLVED),
        )
    )
    return {by_key[row.key]: {"id": row.id, "needs_you": bool(row.needs)} for row in rows}
