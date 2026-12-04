"""Routines: jobs that log on a schedule, found from the bursts of a stream's lines and offered to
the owner, who decides whether each is watched.

Only a stream as a whole is searched: a stream that is idle between runs, such as a backup
container. A pattern that begins a job inside a busy stream is left for later. The model is not
involved, and nothing of a line leaves the hub.
"""

import bisect
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from statistics import median
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import bursts, ignore_rules, outages, routines, stream_read_hours, streams
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.pipeline.bursts import WHOLE, Burst
from panoptes.pipeline.routines import (
    ALL_DAYS,
    DAY_MINUTES,
    EITHER,
    UTC_FRAME,
    WEEK_MINUTES,
    WEEKDAYS,
    Schedule,
    ended,
    local_ms,
    schedule_of,
)
from panoptes.store import routines as routine_store
from panoptes.store.notify import get_notification_settings
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.suggestions import APPLIERS, NotApplicable, Proposed, Suggestion

KIND = "routine"
DAYS = 28
KEEP_DAYS = 30
SUB_DAY = (60, 120, 180, 240, 360, 480, 720)
# Over this the cadence says "at about".
EXACT_MINUTES = 5
HOURLY_DAYS = 3
HOURLY_SHARE = 0.9
DAILY_DAYS = 14
DAILY_HITS = 10
DAILY_SHARE = 0.8
WEEKDAY_DAYS = 21
WEEKLY_WEEKS = 4
OUTSIDE_SHARE = 0.1
# The most of its period a run usually takes.
MAX_RUN_SHARE = 0.5
# The closed runs the usual length is taken from each night.
RECENT_RUNS = 14

_HOUR_MS = 3_600_000
_MIN_MS = 60_000
_PLURALS = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")

SKIPPED = (
    "Routines needs four weeks of history. Keep runs, deliveries and model calls for at least 30 "
    "days on the Watching page."
)
GONE = "This stream is no longer there."
ALREADY = "This stream already has a routine."
UNDO_REMOVED = "This routine has already been forgotten."


@dataclass(frozen=True)
class Found:
    schedule: Schedule
    hits: int
    judged: int
    usual_minutes: int
    long_minutes: int

    @property
    def strength(self) -> float:
        return self.hits / self.judged if self.judged else 0.0


def _minute_of_day(ms: int, zone: tzinfo) -> int:
    local = datetime.fromtimestamp(ms / 1000, zone)
    return local.hour * 60 + local.minute


def _circular(a: int, b: int, modulus: int) -> int:
    d = abs(a - b) % modulus
    return min(d, modulus - d)


def circular_median(values: Sequence[int], modulus: int) -> int:
    """The value among them nearest all the others round the circle, the smallest on a tie."""
    counts = Counter(v % modulus for v in values)
    return min(
        sorted(counts),
        key=lambda c: sum(n * _circular(v, c, modulus) for v, n in counts.items()),
    )


def tolerance(distances: Sequence[int], period_minutes: int) -> int:
    low, high = (2, 10) if period_minutes < DAY_MINUTES else (5, 30)
    spread = 5 * math.ceil(3 * median(distances) / 5) if distances else 0
    return min(max(spread, low), high)


@dataclass(frozen=True)
class History:
    """What the search reads of one stream over the window."""

    runs: Sequence[Burst]
    # The hours the stream was read whole.
    read: frozenset[int]
    # Its host's periods out of reach, an open one ending at None.
    away: Sequence[tuple[int, int | None]]


@dataclass(frozen=True)
class Window:
    zone: tzinfo
    today: date

    @property
    def first(self) -> date:
        return self.today - timedelta(days=DAYS)

    @property
    def last(self) -> date:
        return self.today - timedelta(days=1)

    @property
    def lo_ms(self) -> int:
        return local_ms(self.first, 0, self.zone)

    @property
    def hi_ms(self) -> int:
        return local_ms(self.today, 0, self.zone)


def window(now_ms: int, zone: tzinfo) -> Window:
    return Window(zone, datetime.fromtimestamp(now_ms / 1000, zone).date())


def judged(slot_ms: int, tol_ms: int, history: History) -> bool:
    """Whether a slot can be judged: every clock hour it touches was read whole, and its host was
    never out of reach across it."""
    lo, hi = slot_ms - tol_ms, slot_ms + tol_ms
    first = lo - lo % _HOUR_MS
    if any(hour not in history.read for hour in range(first, hi + 1, _HOUR_MS)):
        return False
    return not any(start <= hi and (end is None or end >= lo) for start, end in history.away)


def _near(starts: Sequence[int], at: int, tol_ms: int) -> int | None:
    """The index of the start nearest `at` within the tolerance, if any."""
    i = bisect.bisect_left(starts, at - tol_ms)
    best = None
    while i < len(starts) and starts[i] <= at + tol_ms:
        if best is None or abs(starts[i] - at) < abs(starts[best] - at):
            best = i
        i += 1
    return best


def _candidates(runs: Sequence[Burst], zone: tzinfo) -> list[tuple[int, int]]:
    """(period, weekdays) in the order they are tried: from an hour up, then a day, weekdays and a
    week on the day most runs began."""
    tried = [(period, ALL_DAYS) for period in SUB_DAY]
    tried += [(DAY_MINUTES, ALL_DAYS), (DAY_MINUTES, WEEKDAYS)]
    if runs:
        days = Counter(datetime.fromtimestamp(r.start_ms / 1000, zone).weekday() for r in runs)
        busiest = min(days, key=lambda d: (-days[d], d))
        tried.append((WEEK_MINUTES, 1 << busiest))
    return tried


def _fit(history: History, w: Window, period: int, weekdays: int) -> Found | None:
    zone = w.zone
    runs = sorted(history.runs, key=lambda r: r.start_ms)
    on_days = [
        r for r in runs if weekdays >> datetime.fromtimestamp(r.start_ms / 1000, zone).weekday() & 1
    ]
    if not on_days:
        return None
    modulus = min(period, DAY_MINUTES)
    per_day = DAY_MINUTES // period if period < DAY_MINUTES else 1
    day_count = (w.last - w.first).days + 1
    expected = per_day * sum(
        weekdays >> (w.first + timedelta(days=d)).weekday() & 1 for d in range(day_count)
    )
    # Far more runs than slots is chatter, and not worth the median's work.
    if len(runs) > 2 * expected:
        return None
    minutes = [_minute_of_day(r.start_ms, zone) % modulus for r in on_days]
    phase = circular_median(minutes, modulus)
    tol = tolerance([_circular(m, phase, modulus) for m in minutes], period)
    tol_ms = tol * _MIN_MS
    schedule = Schedule(period, weekdays, phase, tol)
    starts = [r.start_ms for r in runs]
    slots = schedule.slots(w.first, w.last, zone)
    hit_runs: set[int] = set()
    outcome: list[tuple[int, bool, bool]] = []
    for slot in slots:
        found = _near(starts, slot, tol_ms)
        if found is not None:
            hit_runs.add(found)
        outcome.append((slot, judged(slot, tol_ms, history), found is not None))
    # A schedule, not chatter: few runs outside the slots, and few lines outside those runs.
    if (len(runs) - len(hit_runs)) > OUTSIDE_SHARE * len(runs):
        return None
    lines = sum(r.lines for r in runs)
    stray = sum(r.lines for i, r in enumerate(runs) if i not in hit_runs)
    if lines and stray > OUTSIDE_SHARE * lines:
        return None
    held = _enough(outcome, runs, w, schedule)
    if held is None:
        return None
    lengths = sorted((runs[i].end_ms - runs[i].start_ms) / _MIN_MS for i in hit_runs)
    usual = max(1, round(median(lengths)))
    # A stream that logs most of the time and stops for a while each night bursts on the schedule
    # of its gaps; a job is idle for longer than it runs.
    if usual > period * MAX_RUN_SHARE:
        return None
    long = max(usual, round(lengths[min(len(lengths) - 1, int(0.9 * len(lengths)))]))
    return Found(schedule, *held, usual, long)


def _enough(
    outcome: Sequence[tuple[int, bool, bool]], runs: Sequence[Burst], w: Window, s: Schedule
) -> tuple[int, int] | None:
    """The hits and judged slots the schedule is held to, when they are enough to offer it."""

    def since(days: int) -> list[tuple[int, bool, bool]]:
        lo = local_ms(w.today - timedelta(days=days), 0, w.zone)
        return [o for o in outcome if o[0] >= lo and o[1]]

    if s.period_minutes < DAY_MINUTES:
        # Counted from the job's first run, so that a job begun a week ago is not judged by the
        # weeks before it.
        first_run = runs[0].start_ms
        counted = [o for o in outcome if o[1] and o[0] >= first_run - s.tolerance_minutes * _MIN_MS]
        hits = sum(o[2] for o in counted)
        per_day = DAY_MINUTES // s.period_minutes
        if len(counted) >= HOURLY_DAYS * per_day and hits >= HOURLY_SHARE * len(counted):
            return hits, len(counted)
        return None
    if s.period_minutes == WEEK_MINUTES:
        last = since(7 * WEEKLY_WEEKS)
        if len(last) >= WEEKLY_WEEKS and all(o[2] for o in last):
            return len(last), len(last)
        return None
    counted = since(DAILY_DAYS if s.weekdays == ALL_DAYS else WEEKDAY_DAYS)
    hits = sum(o[2] for o in counted)
    if hits < DAILY_HITS or hits < DAILY_SHARE * len(counted):
        return None
    if s.weekdays == WEEKDAYS:
        lo = local_ms(w.today - timedelta(days=14), 0, w.zone)
        if any(
            r.start_ms >= lo and datetime.fromtimestamp(r.start_ms / 1000, w.zone).weekday() >= 5
            for r in runs
        ):
            return None
    return hits, len(counted)


def search(history: History, w: Window) -> Found | None:
    """The first schedule that fits the stream's runs, trying the shortest period first."""
    inside = [r for r in history.runs if w.lo_ms <= r.start_ms < w.hi_ms]
    if not inside:
        return None
    history = History(inside, history.read, history.away)
    for period, weekdays in _candidates(inside, w.zone):
        found = _fit(history, w, period, weekdays)
        if found is not None:
            return found
    return None


def _offsets(w: Window, now_ms: int) -> set[int]:
    """The digest zone's distances from UTC, in minutes, over the window and now."""
    times = [local_ms(w.first + timedelta(days=d), 0, w.zone) for d in range(DAYS + 1)]
    found = set()
    for ms in [*times, now_ms]:
        offset = datetime.fromtimestamp(ms / 1000, w.zone).utcoffset() or timedelta()
        found.add(round(offset.total_seconds() / 60))
    return found


def _keeps_one_distance(zone: tzinfo, now_ms: int) -> bool:
    """Whether the zone keeps the same distance from UTC all year, as UTC itself does, so that
    its clock and UTC's never part."""
    year = datetime.fromtimestamp(now_ms / 1000, zone).year
    winter, summer = (datetime(year, month, 1, tzinfo=zone).utcoffset() for month in (1, 7))
    return winter == summer


def search_frames(history: History, now_ms: int, zone: tzinfo) -> Found | None:
    """The schedule that fits better by the digest zone's clock or by UTC's, the zone's on a tie.
    A job's container keeps one or the other, and only a change of the clocks within the window
    tells which: with none, a daily or weekly fit is kept as `either`, so that judging can tell
    after the next change."""
    local = search(history, window(now_ms, zone))
    if _keeps_one_distance(zone, now_ms):
        return local
    by_utc = search(history, window(now_ms, UTC))
    if by_utc is not None:
        by_utc = replace(by_utc, schedule=replace(by_utc.schedule, frame=UTC_FRAME))
    if local is None or (
        by_utc is not None and (by_utc.strength, by_utc.hits) > (local.strength, local.hits)
    ):
        return by_utc
    offsets = _offsets(window(now_ms, zone), now_ms)
    if (
        by_utc is not None
        and (by_utc.strength, by_utc.hits) == (local.strength, local.hits)
        and local.schedule.period_minutes >= DAY_MINUTES
        and len(offsets) == 1
    ):
        schedule = replace(local.schedule, frame=EITHER, learned_offset_minutes=offsets.pop())
        return replace(local, schedule=schedule)
    return local


def clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def part_of_day(minute: int) -> str:
    if minute < 5 * 60 or minute >= 22 * 60:
        return "night"
    if minute < 12 * 60:
        return "morning"
    if minute < 17 * 60:
        return "afternoon"
    return "evening"


def cadence(schedule: Schedule) -> str:
    """The schedule in words, as the Hosts panel says it."""
    period = schedule.period_minutes
    if period < DAY_MINUTES:
        return "every hour" if period == 60 else f"every {period // 60} hours"
    about = "about " if schedule.tolerance_minutes > EXACT_MINUTES else ""
    utc = " UTC" if schedule.frame == UTC_FRAME else ""
    at = f"at {about}{clock(schedule.phase_minute)}{utc}"
    if period == WEEK_MINUTES:
        return f"{_PLURALS[schedule.weekdays.bit_length() - 1]} {at}"
    if schedule.weekdays == WEEKDAYS:
        return f"every weekday {at}"
    return f"every {part_of_day(schedule.phase_minute)} {at}"


def default_name(stream_name: str) -> str:
    return stream_name[:1].upper() + stream_name[1:]


def _proposed(stream_id: int, source_id: int, stream_name: str, found: Found) -> Proposed:
    name = default_name(stream_name)
    s = found.schedule
    words = cadence(s)
    if s.period_minutes < DAY_MINUTES:
        when = f"It ran in {found.hits} of the {found.judged} slots it could be judged in"
    else:
        span = (
            f"the last {WEEKLY_WEEKS} weeks"
            if s.period_minutes == WEEK_MINUTES
            else f"the {found.judged} {'days' if s.weekdays == ALL_DAYS else 'weekdays'} it "
            "could be judged in"
        )
        when = (
            f"It began within {s.tolerance_minutes} minutes of {clock(s.phase_minute)}"
            f"{' UTC' if s.frame == UTC_FRAME else ''} on "
            f"{found.hits} of {span}"
        )
    usual = found.usual_minutes
    why = (
        f"{when}, and logged little at other times. A run usually takes {usual} "
        f"{'minute' if usual == 1 else 'minutes'}. Once accepted, a run that does not come is told "
        "in the digest, and one that runs far longer than usual is looked at like any other issue."
    )
    return Proposed(
        dedupe_key=f"stream:{stream_id}",
        title=f"Learn {name} as a routine, {words}",
        why=why,
        proposal=s.as_dict(),
        evidence={
            "stream_id": stream_id,
            "name": name,
            "hits": found.hits,
            "judged": found.judged,
            "usual_minutes": found.usual_minutes,
            "long_minutes": found.long_minutes,
        },
        strength=found.strength,
        source_id=source_id,
        stream_id=stream_id,
    )


def _in_scope() -> Any:
    s, r, rule = streams.c, routines.c, ignore_rules.c
    return and_(
        s.gone.is_(False),
        s.ignored.is_(False),
        s.pin.is_distinct_from("ignore"),
        ~exists().where(rule.kind == "stream", rule.stream_id == s.id),
        ~exists().where(r.stream_id == s.id),
    )


async def read_history(
    conn: AsyncConnection, stream_ids: Sequence[int], lo_ms: int, hi_ms: int, now_ms: int
) -> dict[int, History]:
    """Each stream's runs, hours read whole and its host's periods out of reach, in one query
    each. A stream's latest run stays open on the stream until the next begins, so one that has
    ended is read from there: an idle job's last run would otherwise be missing for days."""
    if not stream_ids:
        return {}
    ids = list(stream_ids)
    b, h, s, o = bursts.c, stream_read_hours.c, streams.c, outages.c
    runs: dict[int, list[Burst]] = {i: [] for i in ids}
    for stream_id, start, end, lines in await conn.execute(
        select(b.stream_id, b.start_ms, b.end_ms, b.lines)
        .where(
            b.stream_id.in_(ids), b.fingerprint == WHOLE, b.start_ms >= lo_ms, b.start_ms < hi_ms
        )
        .order_by(b.start_ms)
    ):
        runs[stream_id].append(Burst(start, end, lines))
    for stream_id, start, end, lines in await conn.execute(
        select(s.id, s.burst_start_ms, s.last_event_ms, s.burst_lines).where(
            s.id.in_(ids),
            s.burst_start_ms >= lo_ms,
            s.burst_start_ms < hi_ms,
            s.last_event_ms.is_not(None),
        )
    ):
        open_run = Burst(start, end, lines or 0)
        if ended(open_run, now_ms):
            runs[stream_id].append(open_run)
    read: dict[int, set[int]] = {i: set() for i in ids}
    for stream_id, hour in await conn.execute(
        select(h.stream_id, h.hour_ms).where(
            h.stream_id.in_(ids), h.hour_ms >= lo_ms - _HOUR_MS, h.hour_ms < hi_ms + _HOUR_MS
        )
    ):
        read[stream_id].add(hour)
    source_of = dict((await conn.execute(select(s.id, s.source_id).where(s.id.in_(ids)))).all())
    away: dict[int, list[tuple[int, int | None]]] = {}
    for source_id, start, end in await conn.execute(
        select(o.source_id, o.start_ms, o.end_ms).where(
            o.source_id.in_(set(source_of.values())),
            o.start_ms < hi_ms,
            (o.end_ms.is_(None)) | (o.end_ms >= lo_ms),
        )
    ):
        away.setdefault(source_id, []).append((start, end))
    return {
        i: History(runs[i], frozenset(read[i]), away.get(source_of.get(i, -1), [])) for i in ids
    }


async def _zone(conn: AsyncConnection) -> tzinfo:
    return digest_zone_or_utc(await get_notification_settings(conn))


class Routines:
    name = "routines"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.connect() as conn:
            if (await get_pipeline_settings(conn)).keep_runs_days < KEEP_DAYS:
                return Produced(skipped=SKIPPED)
            zone = await _zone(conn)
            w = window(now_ms, zone)
            by_utc = window(now_ms, UTC)
            lo_ms, hi_ms = min(w.lo_ms, by_utc.lo_ms), max(w.hi_ms, by_utc.hi_ms)
            s, b = streams.c, bursts.c
            rows = (
                await conn.execute(
                    select(s.id, s.source_id, s.name)
                    .where(
                        _in_scope(),
                        or_(
                            exists().where(
                                b.stream_id == s.id, b.fingerprint == WHOLE, b.start_ms >= lo_ms
                            ),
                            s.burst_start_ms >= lo_ms,
                        ),
                    )
                    .order_by(s.id)
                )
            ).all()
            history = await read_history(conn, [r.id for r in rows], lo_ms, hi_ms, now_ms)
        proposed = []
        for stream_id, source_id, name in rows:
            found = search_frames(history[stream_id], now_ms, zone)
            if found is not None:
                proposed.append(_proposed(stream_id, source_id, name, found))
        async with engine.begin() as conn:
            await routine_store.refresh_lengths(conn, RECENT_RUNS)
        return Produced(proposed=proposed)


ROUTINES = Routines()


class AcceptRoutine:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        stream_id = int(suggestion.evidence["stream_id"])
        s = streams.c
        found = (
            await conn.execute(select(s.source_id, s.name, s.gone).where(s.id == stream_id))
        ).one_or_none()
        if found is None or found.gone:
            raise NotApplicable(GONE)
        if await routine_store.for_stream(conn, stream_id) is not None:
            raise NotApplicable(ALREADY)
        p, e = suggestion.proposal, suggestion.evidence
        made = await routine_store.create(
            conn,
            source_id=found.source_id,
            stream_id=stream_id,
            name=default_name(found.name),
            schedule=schedule_of(p),
            usual_minutes=int(e["usual_minutes"]),
            long_minutes=int(e["long_minutes"]),
            origin="suggestion",
            suggestion_id=suggestion.id,
            now_ms=now_ms,
        )
        return {"routine_id": made}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        if not await routine_store.delete_routine(conn, int(applied["routine_id"])):
            raise NotApplicable(UNDO_REMOVED)


APPLIERS[KIND] = AcceptRoutine()
