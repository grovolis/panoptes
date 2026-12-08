"""The routines the owner accepted, their judged runs, and the ones offered on the Tuning page."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from statistics import median
from typing import Any

from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    bursts,
    issues,
    outages,
    routine_runs,
    routines,
    sources,
    stream_read_hours,
    streams,
    suggestions,
)
from panoptes.pipeline.bursts import WHOLE, Burst
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.routines import (
    EITHER,
    LOCAL,
    UTC_FRAME,
    Outcome,
    Schedule,
    deadline_ms,
    hit,
    judge_slot,
    schedule_of,
    settle_running,
)
from panoptes.store.needs import needs_filter, rank

MAX_NAME = 60
NAME = f"Must be 1 to {MAX_NAME} printable characters."
NAME_LOOKS_PRIVATE = (
    "This looks like an address or a secret, so it was not saved. Enter a name for the routine."
)
CHOICE = "Must be digest or alert."


def name_problem(value: object) -> str | None:
    """What refuses a name the owner gives a routine, as a sentence that never repeats it."""
    if not isinstance(value, str):
        return NAME
    name = value.strip()
    if not (0 < len(name) <= MAX_NAME and name.isprintable()):
        return NAME
    # The name is stored unsealed and shown, so a token or an address pasted into it is refused.
    if Redactor().redact(name) != name:
        return NAME_LOOKS_PRIVATE
    return None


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
        schedule=schedule_of(row._mapping),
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
    """The routines of the host waiting on the Tuning page."""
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
            schedule = schedule_of(row.proposal)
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


_HOUR_MS = 3_600_000
_DAY_MS = 86_400_000
# How far back a pass judges slots it has not judged, as after the hub was down: the panel's week
# and a day more.
JUDGE_DAYS = 8


@dataclass(frozen=True)
class Judged:
    routine: Routine
    stream_name: str
    # Its run going now, if any.
    running: Outcome | None
    # Its latest judged slot, when that was missed and no run has begun since.
    missed: Outcome | None


async def judge_stream(
    conn: AsyncConnection, stream_id: int, now_ms: int, zone: tzinfo
) -> list[Judged]:
    """Judge each slot of the stream's routines whose deadline has passed since it was last
    judged, record the runs that ended, and say what is going on now. Called only once the
    stream has been read whole to now, so that a run found in a backlog counts."""
    found = [r for r in await for_stream_all(conn, stream_id) if r.fingerprint == WHOLE]
    if not found:
        return []
    s = streams.c
    row = (
        await conn.execute(
            select(s.name, s.source_id, s.last_event_ms, s.burst_start_ms, s.burst_lines).where(
                s.id == stream_id
            )
        )
    ).one()
    floor = now_ms - JUDGE_DAYS * _DAY_MS
    since = {r.id: max(r.judged_ms or r.created_ms, floor) for r in found}
    lo = min(since.values()) - _DAY_MS
    b = bursts.c
    runs = [
        Burst(start, end, lines)
        for start, end, lines in await conn.execute(
            select(b.start_ms, b.end_ms, b.lines)
            .where(b.stream_id == stream_id, b.fingerprint == WHOLE, b.start_ms >= lo)
            .order_by(b.start_ms)
        )
    ]
    if row.burst_start_ms is not None and row.last_event_ms is not None:
        runs.append(Burst(row.burst_start_ms, row.last_event_ms, row.burst_lines or 0))
    h = stream_read_hours.c
    read = set(
        (
            await conn.execute(
                select(h.hour_ms).where(h.stream_id == stream_id, h.hour_ms >= lo - _HOUR_MS)
            )
        ).scalars()
    )
    o = outages.c
    away = (
        await conn.execute(
            select(o.start_ms, o.end_ms).where(
                o.source_id == row.source_id, or_(o.end_ms.is_(None), o.end_ms >= lo)
            )
        )
    ).all()

    def readable(start: int, end: int) -> bool:
        first = start - start % _HOUR_MS
        if any(hour not in read for hour in range(first, end + 1, _HOUR_MS)):
            return False
        return not any(a <= end and (z is None or z >= start) for a, z in away)

    judged = []
    for routine in found:
        schedule = routine.schedule
        clock = schedule.zone(zone)
        today = datetime.fromtimestamp(now_ms / 1000, clock).date()
        first_day = datetime.fromtimestamp((since[routine.id] - _DAY_MS) / 1000, clock).date()
        tolerance = schedule.tolerance_minutes * _MIN_MS
        outcomes = []
        settled: str | None = None
        for slot in schedule.slots(first_day, today, clock):
            other = schedule.other_slot(slot, zone)
            due = max(deadline_ms(schedule, s) for s in (slot, other or slot))
            if due <= since[routine.id] or min(slot, other or slot) - tolerance > now_ms:
                continue
            outcome = judge_slot(schedule, routine.usual_minutes, slot, runs, now_ms, readable)
            if other is not None:
                # The clocks have changed since the schedule was learned, and the clock its run
                # keeps is the one whose slot it filled.
                by_utc = judge_slot(schedule, routine.usual_minutes, other, runs, now_ms, readable)
                if hit(by_utc) and not hit(outcome):
                    outcome, settled = by_utc, UTC_FRAME
                elif hit(outcome) and by_utc.state == "missed":
                    settled = LOCAL
            # A slot still open is recorded once its run has begun, so that a run going far
            # longer than usual is told before the slot would have been missed.
            if due <= now_ms or outcome.start_ms is not None:
                outcomes.append(outcome)
        await _record(conn, routine, outcomes, runs, now_ms)
        if settled is not None and schedule.frame == EITHER:
            routine = await _settle_frame(conn, routine, settled)
        judged.append(await _now(conn, routine, row.name, runs))
    return judged


async def _settle_frame(conn: AsyncConnection, routine: Routine, frame: str) -> Routine:
    schedule = routine.schedule
    kept = (
        schedule.in_utc()
        if frame == UTC_FRAME
        else Schedule(
            schedule.period_minutes,
            schedule.weekdays,
            schedule.phase_minute,
            schedule.tolerance_minutes,
        )
    )
    await conn.execute(update(routines).where(routines.c.id == routine.id).values(**kept.as_dict()))
    return replace(routine, schedule=kept)


async def _record(
    conn: AsyncConnection,
    routine: Routine,
    outcomes: Sequence[Outcome],
    runs: Sequence[Burst],
    now_ms: int,
) -> None:
    r = routine_runs.c
    if outcomes:
        statement = sqlite_insert(routine_runs).on_conflict_do_nothing()
        await conn.execute(
            statement,
            [
                {
                    "routine_id": routine.id,
                    "slot_ms": o.slot_ms,
                    "start_ms": o.start_ms,
                    "end_ms": o.end_ms,
                    "state": o.state,
                }
                for o in outcomes
            ],
        )
        await conn.execute(
            update(routines)
            .where(routines.c.id == routine.id)
            .values(judged_ms=max(deadline_ms(routine.schedule, o.slot_ms) for o in outcomes))
        )
    going = await conn.execute(
        select(r.slot_ms, r.start_ms).where(r.routine_id == routine.id, r.state == "running")
    )
    for slot, start in going.all():
        held = Outcome(slot, start, None, "running")
        done = settle_running(routine.schedule, routine.usual_minutes, held, runs, now_ms)
        if done is not None:
            await conn.execute(
                update(routine_runs)
                .where(r.routine_id == routine.id, r.slot_ms == slot)
                .values(end_ms=done.end_ms, state=done.state)
            )


async def _now(
    conn: AsyncConnection, routine: Routine, stream_name: str, runs: Sequence[Burst]
) -> Judged:
    r = routine_runs.c
    latest = (
        await conn.execute(
            select(r.slot_ms, r.start_ms, r.end_ms, r.state)
            .where(r.routine_id == routine.id, r.state != "unknown")
            .order_by(r.slot_ms.desc())
            .limit(1)
        )
    ).one_or_none()
    if latest is None:
        return Judged(routine, stream_name, None, None)
    last = Outcome(latest.slot_ms, latest.start_ms, latest.end_ms, latest.state)
    if last.state == "running":
        return Judged(routine, stream_name, last, None)
    if last.state == "missed":
        lo = last.slot_ms - routine.schedule.tolerance_minutes * _MIN_MS
        # A run that began since, late as it was, ends the miss.
        if not any(run.start_ms > lo for run in runs):
            return Judged(routine, stream_name, None, last)
    return Judged(routine, stream_name, None, None)


async def for_stream_all(conn: AsyncConnection, stream_id: int) -> list[Routine]:
    rows = await conn.execute(
        select(routines).where(routines.c.stream_id == stream_id).order_by(routines.c.id)
    )
    return [_routine(row) for row in rows]


async def longest_period(conn: AsyncConnection, stream_id: int) -> int | None:
    """The longest period of the stream's routines, in minutes, for the silence check."""
    found = await conn.scalar(
        select(func.max(routines.c.period_minutes)).where(
            routines.c.stream_id == stream_id, routines.c.fingerprint == WHOLE
        )
    )
    return None if found is None else int(found)


async def alerting_misses(conn: AsyncConnection, keys: Sequence[str]) -> set[str]:
    """Of the issue keys given, those of a missed run whose routine the owner asked to be told of
    at once."""
    wanted = {}
    for key in keys:
        if key.startswith(f"obs:{MISSED}:"):
            tail = key.removeprefix(f"obs:{MISSED}:")
            if tail.isdigit():
                wanted[int(tail)] = key
    if not wanted:
        return set()
    rows = await conn.execute(
        select(routines.c.id).where(routines.c.id.in_(list(wanted)), routines.c.on_miss == "alert")
    )
    return {wanted[routine_id] for routine_id in rows.scalars()}


def held(name: str, schedule: Schedule, usual_minutes: int, on_miss: str) -> dict[str, object]:
    """A routine as a restore holds it for a stream not yet listed."""
    return {"name": name, **schedule.as_dict(), "usual_minutes": usual_minutes, "on_miss": on_miss}


async def create_held(
    conn: AsyncConnection, row: Mapping[str, Any], source_id: int, stream_id: int, now_ms: int
) -> None:
    """Make a routine a restore held, as the owner's: what a file says is what the owner kept,
    whatever made the routine first."""
    if await for_stream(conn, stream_id) is not None:
        return
    usual = int(row["usual_minutes"])
    await create(
        conn,
        source_id=source_id,
        stream_id=stream_id,
        name=str(row["name"]),
        schedule=schedule_of(row),
        usual_minutes=usual,
        long_minutes=usual,
        origin="owner",
        on_miss=str(row["on_miss"]),
        now_ms=now_ms,
    )
