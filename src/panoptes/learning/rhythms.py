import json
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from sqlalchemy import ColumnElement, Text, and_, cast, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import (
    ignore_rules,
    issue_hours,
    issues,
    quiet_hours,
    settings,
    stream_hours,
    stream_read_hours,
    streams,
)
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.store import quiet_hours as hours_store
from panoptes.store.notify import get_notification_settings
from panoptes.store.quiet_hours import ALL_DAYS
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import APPLIERS, NotApplicable, Proposed, Suggestion

KIND = "quiet_hours"
DAYS = 28
KEEP_DAYS = 30
BURST = 3
MAX_SLOT_HOURS = 4
DAILY_MIN = 5
WEEKLY_MIN = 3
QUIET_SHARE = 0.1
READ_SHARE = 0.8
MARGIN_MINUTES = 30
# When retention was last found to be at least KEEP_DAYS, on a night it had not been.
SINCE = "learning.rhythms_since_ms"

_DAILY_DAYS = 7
_WEEKS = DAYS // 7
_HOUR_MS = 3_600_000
_DAY_HOURS = 24
_WEEK_HOURS = 7 * _DAY_HOURS
_PLURALS = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")

HELD = (
    "Its alerts in those hours would wait until they end, and a problem not seen in their last "
    "quarter of an hour would be resolved without one if its logs can be read then. Crashes, "
    "running out of memory, failing health checks and losing contact would still alert at once."
)
SKIPPED = (
    "Rhythms needs four weeks of history. Keep runs, deliveries and model calls for at least 30 "
    "days on the Watching page."
)
WAITING = "Rhythms starts once it has kept four weeks of history."
GONE = "This stream is no longer there."
ALREADY = "It already has quiet hours."
STALE = "What this was based on has changed since it was suggested, so no quiet hours were set."
UNDO_REMOVED = "These quiet hours have already been removed."


@dataclass(frozen=True)
class _Rhythm:
    weekly: bool
    # The slot's first local hour: of the day, or of the week from Monday 00:00 when weekly.
    start: int
    # The minutes past the local hour at which the slot's UTC hours begin, as in a zone offset by
    # half an hour or 45 minutes.
    minute: int
    hours: int
    # Days of the last seven, or weeks of the last four, with a burst in the slot.
    count: int
    outside_share: float

    @property
    def weekday(self) -> int:
        return self.start // _DAY_HOURS

    @property
    def slot_minute(self) -> int:
        return self.start % _DAY_HOURS * 60 + self.minute

    @property
    def proposal(self) -> dict[str, int]:
        minute = self.slot_minute - MARGIN_MINUTES
        weekday = self.weekday
        if minute < 0:
            minute += _DAY_HOURS * 60
            weekday = (weekday - 1) % 7
        return {
            "weekdays": 1 << weekday if self.weekly else ALL_DAYS,
            "start_minute": minute,
            "minutes": self.hours * 60 + 2 * MARGIN_MINUTES,
        }


@dataclass(frozen=True)
class _Window:
    zone: tzinfo
    today: date
    lo_ms: int
    hi_ms: int

    @property
    def first(self) -> date:
        return self.today - timedelta(days=DAYS)

    def place(self, hour_ms: int) -> tuple[int, int]:
        """The local hour in which the UTC hour begins, as hours since day one, and its date's
        ordinal."""
        local = datetime.fromtimestamp(hour_ms / 1000, self.zone)
        day = local.date().toordinal()
        return day * _DAY_HOURS + local.hour, day

    def minute(self, hour_ms: int) -> int:
        return datetime.fromtimestamp(hour_ms / 1000, self.zone).minute


def _midnight(day: date, zone: tzinfo) -> int:
    return round(datetime.combine(day, time(), tzinfo=zone).timestamp() * 1000)


def _window(now_ms: int, zone: tzinfo) -> _Window:
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    return _Window(
        zone, today, _midnight(today - timedelta(days=DAYS), zone), _midnight(today, zone)
    )


@asynccontextmanager
async def _write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    # The marker is read and then written, and a night run alongside the owner changing the
    # retention must not interleave the two.
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


async def _zone(conn: AsyncConnection) -> tzinfo:
    return digest_zone_or_utc(await get_notification_settings(conn))


async def _retained(conn: AsyncConnection) -> bool:
    # Shorter retention deletes the hours, burst and read alike, at the start of the window.
    return (await get_pipeline_settings(conn)).keep_runs_days >= KEEP_DAYS


async def _since(conn: AsyncConnection) -> int | None:
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    return held if isinstance(held, int) and not isinstance(held, bool) else None


async def _kept_since(conn: AsyncConnection, now_ms: int, zone: tzinfo) -> str | None:
    """Mark when the hub began keeping enough history; why rhythms cannot run yet."""
    if not await _retained(conn):
        await conn.execute(delete(settings).where(settings.c.key == SINCE))
        return SKIPPED
    since = await _since(conn)
    if since is None:
        await set_setting(conn, SINCE, now_ms)
        since = now_ms
    # Hours before the mark may have been deleted by a shorter retention, and a hub upgraded from
    # a version that did not record the hours read whole has none before it, so the window counts
    # only once it begins at or after the mark.
    if since > _window(now_ms, zone).lo_ms:
        return WAITING
    return None


async def _ready(conn: AsyncConnection, now_ms: int, zone: tzinfo) -> bool:
    since = await _since(conn)
    return await _retained(conn) and since is not None and since <= _window(now_ms, zone).lo_ms


def _search(busy: set[int], bases: list[list[int]], minimum: int) -> list[tuple[int, int, int]]:
    """Every run of local hours with a burst in at least `minimum` of its occurrences, as
    (start, hours, occurrences), shortest first, then the most occurrences, then the earliest
    start. `bases[start]` holds the first local hour of each occurrence of a run beginning at
    `start`."""
    found = []
    for length in range(1, MAX_SLOT_HOURS + 1):
        for start, firsts in enumerate(bases):
            count = sum(any(f + k in busy for k in range(length)) for f in firsts)
            if count >= minimum:
                found.append((start, length, count))
    return sorted(found, key=lambda run: (run[1], -run[2], run[0]))


def _daily_bases(window: _Window) -> tuple[list[list[int]], int]:
    first = window.today.toordinal() - _DAILY_DAYS
    days = range(first, window.today.toordinal())
    return [[d * _DAY_HOURS + s for d in days] for s in range(_DAY_HOURS)], first


def _weekly_bases(window: _Window) -> tuple[list[list[int]], int]:
    first = window.first.toordinal()
    first_weekday = window.first.weekday()
    bases = []
    for p in range(_WEEK_HOURS):
        day = first + (p // _DAY_HOURS - first_weekday) % 7
        bases.append([(day + 7 * w) * _DAY_HOURS + p % _DAY_HOURS for w in range(_WEEKS)])
    return bases, first


@dataclass
class _Stream:
    candidates: dict[int, int]
    read: set[int]
    problems: list[int]


def _busy(held: _Stream, hour: int) -> bool:
    return held.candidates.get(hour, 0) >= BURST and hour in held.read


def _judge_one(
    window: _Window, held: _Stream, places: dict[int, tuple[int, int]]
) -> _Rhythm | None:
    busy = {places[hour][0] for hour in held.candidates if _busy(held, hour) and hour in places}
    for weekly, (bases, first_day), minimum in (
        (False, _daily_bases(window), DAILY_MIN),
        (True, _weekly_bases(window), WEEKLY_MIN),
    ):
        for start, length, count in _search(busy, bases, minimum):
            found = _fits(window, held, places, weekly, bases, first_day, start, length, count)
            if found is not None:
                return found
    return None


def _fits(
    window: _Window,
    held: _Stream,
    places: dict[int, tuple[int, int]],
    weekly: bool,
    bases: list[list[int]],
    first_day: int,
    start: int,
    length: int,
    count: int,
) -> _Rhythm | None:
    span = _WEEK_HOURS if weekly else _DAY_HOURS
    # The occurrence before the period's first can spill into it, past midnight or the week's end.
    firsts = [bases[start][0] - span, *bases[start]]
    inside = {f + k for f in firsts for k in range(length)}
    period = [h for h, (_, day) in places.items() if day >= first_day]
    outside = [h for h in period if places[h][0] not in inside]
    if not outside or sum(h in held.read for h in outside) / len(outside) < READ_SHARE:
        return None
    total = sum(held.candidates.get(h, 0) for h in period if h in held.read)
    noise = sum(held.candidates.get(h, 0) for h in outside if h in held.read)
    share = noise / total if total else 0.0
    if share > QUIET_SHARE:
        return None
    # Quiet hours over bursts that raised no issue would hold nothing, and an issue seen only in
    # an hour not read whole, or outside a counted burst, ties no burst to a problem.
    if not any(
        _busy(held, h) and places[h][0] in inside and places[h][1] >= first_day
        for h in held.problems
        if h in places
    ):
        return None
    occurrences = set(bases[start])
    minute = next((window.minute(h) for h, (at, _) in places.items() if at in occurrences), 0)
    return _Rhythm(weekly, start, minute, length, count, round(share, 3))


def _places(window: _Window) -> dict[int, tuple[int, int]]:
    first = -(-window.lo_ms // _HOUR_MS) * _HOUR_MS
    return {hour: window.place(hour) for hour in range(first, window.hi_ms, _HOUR_MS)}


async def _judge(
    conn: AsyncConnection, now_ms: int, zone: tzinfo, *, stream_ids: Collection[int] | None = None
) -> dict[int, _Rhythm]:
    window = _window(now_ms, zone)
    h, r = stream_hours.c, stream_read_hours.c
    in_window = and_(h.hour_ms >= window.lo_ms, h.hour_ms < window.hi_ms)
    query = (
        select(h.stream_id)
        .distinct()
        .join(stream_read_hours, and_(r.stream_id == h.stream_id, r.hour_ms == h.hour_ms))
        .where(in_window, h.candidates >= BURST)
    )
    if stream_ids is not None:
        query = query.where(h.stream_id.in_(list(stream_ids)))
    ids = list((await conn.execute(query)).scalars())
    if not ids:
        return {}
    held = {stream_id: _Stream({}, set(), []) for stream_id in ids}
    for stream_id, hour, count in await conn.execute(
        select(h.stream_id, h.hour_ms, h.candidates).where(
            h.stream_id.in_(ids), in_window, h.candidates > 0
        )
    ):
        held[stream_id].candidates[hour] = count
    for stream_id, hour in await conn.execute(
        select(r.stream_id, r.hour_ms).where(
            r.stream_id.in_(ids), r.hour_ms >= window.lo_ms, r.hour_ms < window.hi_ms
        )
    ):
        held[stream_id].read.add(hour)
    i, ih = issues.c, issue_hours.c
    for stream_id, hour in await conn.execute(
        select(i.stream_id, ih.hour_ms)
        .join(issues, i.id == ih.issue_id)
        .where(
            i.stream_id.in_(ids),
            i.kind == "log",
            # Quiet hours never hold a hard rule, so its bursts are no reason for them.
            i.hard_rule.is_(False),
            ih.count > 0,
            ih.hour_ms >= window.lo_ms,
            ih.hour_ms < window.hi_ms,
        )
    ):
        held[stream_id].problems.append(hour)
    places = _places(window)
    judged = {}
    for stream_id, one in held.items():
        found = _judge_one(window, one, places)
        if found is not None:
            judged[stream_id] = found
    return judged


def _clock(minute: int) -> str:
    minute %= _DAY_HOURS * 60
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _proposed(stream_id: int, source_id: int, stream_name: str, rhythm: _Rhythm) -> Proposed:
    name = _cut(stream_name)
    proposal = rhythm.proposal
    start = _clock(proposal["start_minute"])
    end = _clock(proposal["start_minute"] + proposal["minutes"])
    a = _clock(rhythm.slot_minute)
    b = _clock(rhythm.slot_minute + rhythm.hours * 60)
    n = rhythm.count
    evidence: dict[str, Any] = {
        "stream_id": stream_id,
        "rhythm": "weekly" if rhythm.weekly else "daily",
        "slot_start_minute": rhythm.slot_minute,
        "slot_hours": rhythm.hours,
    }
    if rhythm.weekly:
        # The title names the day the proposed hours start on, which the margin can move to the
        # day before the slot's.
        title_days = _PLURALS[proposal["weekdays"].bit_length() - 1]
        days = _PLURALS[rhythm.weekday]
        title = f"Quiet hours for {name}, {title_days} {start}–{end}"
        why = (
            f"Problems in bursts on {days} between {a} and {b} in {n} of the last 4 weeks, and "
            f"little at other times. {HELD}"
        )
        evidence |= {"weekday": rhythm.weekday, "weeks": n}
        strength = n / WEEKLY_MIN
    else:
        title = f"Quiet hours for {name}, every day {start}–{end}"
        why = (
            f"Problems in bursts between {a} and {b} on {n} of the last 7 days, and little at "
            f"other times. {HELD}"
        )
        evidence["days"] = n
        strength = n / DAILY_MIN
    evidence["outside_share"] = rhythm.outside_share
    return Proposed(
        dedupe_key=f"stream:{stream_id}",
        title=title,
        why=why,
        proposal=proposal,
        evidence=evidence,
        strength=strength,
        source_id=source_id,
        stream_id=stream_id,
    )


def _in_scope() -> ColumnElement[bool]:
    """The streams the producer suggests quiet hours for, which Accept asks about again."""
    s, q, rule = streams.c, quiet_hours.c, ignore_rules.c
    return and_(
        s.gone.is_(False),
        s.ignored.is_(False),
        s.pin.is_distinct_from("ignore"),
        # The owner's whole-stream rule leaves the hours already counted, but no issue to hold.
        ~exists().where(rule.kind == "stream", rule.stream_id == s.id),
        # Hours the owner or an earlier suggestion set are never added to.
        ~exists().where(or_(q.stream_id == s.id, q.source_id == s.source_id)),
    )


class Rhythms:
    name = "rhythms"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with _write_locked(engine) as conn:
            zone = await _zone(conn)
            waiting = await _kept_since(conn, now_ms, zone)
        if waiting is not None:
            return Produced(skipped=waiting)
        async with engine.connect() as conn:
            judged = await _judge(conn, now_ms, zone)
            if not judged:
                return Produced()
            s = streams.c
            rows = await conn.execute(
                select(s.id, s.source_id, s.name)
                .where(s.id.in_(list(judged)), _in_scope())
                .order_by(s.id)
            )
            found = [(stream_id, source_id, name) for stream_id, source_id, name in rows]
        return Produced(
            proposed=[
                _proposed(stream_id, source_id, name, judged[stream_id])
                for stream_id, source_id, name in found
            ]
        )


RHYTHMS = Rhythms()


class SetQuietHours:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        stream_id = int(suggestion.evidence["stream_id"])
        s = streams.c
        found = (
            await conn.execute(select(s.source_id, s.gone).where(s.id == stream_id))
        ).one_or_none()
        if found is None or found.gone:
            raise NotApplicable(GONE)
        if await hours_store.for_scope(conn, found.source_id, stream_id):
            raise NotApplicable(ALREADY)
        # Ignored, pinned to ignore or ignored whole by a rule since the night it was suggested.
        if (await conn.execute(select(s.id).where(s.id == stream_id, _in_scope()))).first() is None:
            raise NotApplicable(STALE)
        # The producer's own question, asked again now: the stream's rhythm, the digest's zone or
        # the retention may have changed since the night it was asked, and a skipped producer
        # leaves its suggestions open. Accept only reads the nightly mark of kept history.
        zone = await _zone(conn)
        if not await _ready(conn, now_ms, zone):
            raise NotApplicable(STALE)
        judged = (await _judge(conn, now_ms, zone, stream_ids=[stream_id])).get(stream_id)
        if judged is None or judged.proposal != suggestion.proposal:
            raise NotApplicable(STALE)
        proposal = judged.proposal
        made = await hours_store.add(
            conn,
            stream_id=stream_id,
            weekdays=proposal["weekdays"],
            start_minute=proposal["start_minute"],
            minutes=proposal["minutes"],
            now_ms=now_ms,
            origin="suggestion",
        )
        return {"quiet_hours_id": made}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        if not await hours_store.remove(conn, int(applied["quiet_hours_id"])):
            raise NotApplicable(UNDO_REMOVED)


APPLIERS[KIND] = SetQuietHours()
