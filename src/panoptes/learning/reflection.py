"""The weekly reflection: once a week, a model compares the last whole week's verdicts with what
the owner did with them, and proposes a few changes to the streams' pins and to the facts, offered
to the owner one by one.

What the week holds is read here without a model. A pin is only ever one the week's own tally
would give, so the model can choose among the pins the owner's actions already support, never
invent one."""

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, Literal

from sqlalchemy import Text, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_events,
    issue_hours,
    issues,
    settings,
    sources,
    stream_read_hours,
    streams,
    suggestions,
)
from panoptes.digest.schedule import _MONTHS, instant
from panoptes.learning import calibration
from panoptes.learning.calibration import _by_owner, _counted, _tally
from panoptes.learning.calls import int_or_none, open_removals
from panoptes.learning.decisions import _stream_open
from panoptes.store.facts import Fact, all_facts
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import CAPS, DAY_MS, DISMISS_MEMORY_MS, Status

KIND = "reflection"
# The `to_ms` of the last week decided.
SINCE = "learning.reflection_week"
MAX_IDEAS = 5
KEEP_DAYS = 14
READ_SHARE = 0.8
MIN_ACTED = 2
MIN_QUIETED = 2
QUIET_SHARE = 0.5
MIN_PINNED = 1
# Less than a week, so that a week's end moved by a change of zone is still the week decided.
WEEK_GAP_MS = 6 * DAY_MS

CAPS[KIND] = MAX_IDEAS

Pin = Literal["digest", "alert"]

_HOUR_MS = 3_600_000
_MIDNIGHT = time(0, 0)
_ACTIONS = ("muted", "ignored", "resolved", "pinned")
_PINS = ("alert", "digest", "ignore")


@dataclass(frozen=True)
class Week:
    from_ms: int
    to_ms: int
    first: date
    last: date


@dataclass(frozen=True)
class WeekIssue:
    issue_id: int
    title: str
    topic: str | None
    severity: str | None
    alerted: bool
    did: tuple[str, ...]


@dataclass(frozen=True)
class Floor:
    alerts: int
    quieted: int
    pinned: int


@dataclass(frozen=True)
class WeekStream:
    stream_id: int
    source_id: int
    host: str
    name: str
    image: str
    pin: str | None
    pin_origin: str | None
    floor: Floor
    may_pin: Pin | None
    issues: tuple[WeekIssue, ...]
    acted: int


@dataclass(frozen=True)
class Gathered:
    week: Week
    streams: tuple[WeekStream, ...]
    facts: tuple[Fact, ...]
    unlabelled: frozenset[int]


def week_before(now_ms: int, zone: tzinfo) -> Week:
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    monday = today - timedelta(days=today.weekday())
    # A midnight the clocks show twice is taken at its second showing, which can be after now.
    if instant(monday, _MIDNIGHT, zone) > now_ms:
        monday -= timedelta(days=7)
    first = monday - timedelta(days=7)
    return Week(
        from_ms=instant(first, _MIDNIGHT, zone),
        to_ms=instant(monday, _MIDNIGHT, zone),
        first=first,
        last=monday - timedelta(days=1),
    )


def week_words(week: Week) -> str:
    first, last = week.first, week.last
    return f"{first.day} {_MONTHS[first.month - 1]} to {last.day} {_MONTHS[last.month - 1]}"


async def read_marker(conn: AsyncConnection) -> int | None:
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    return int_or_none(held)


def due(held: int | None, week: Week) -> bool:
    return held is None or week.to_ms - held >= WEEK_GAP_MS


async def advance(conn: AsyncConnection, week: Week) -> None:
    await set_setting(conn, SINCE, week.to_ms)


async def retained(conn: AsyncConnection) -> bool:
    # A retry on the week's last night reads the hours of runs and the events of issues 14 days
    # back, which a shorter retention deletes.
    kept = await get_pipeline_settings(conn)
    return kept.keep_runs_days >= KEEP_DAYS and kept.keep_resolved_days >= KEEP_DAYS


def _in_week(column: Any, week: Week) -> Any:
    return and_(column >= week.from_ms, column < week.to_ms)


async def _week_streams(conn: AsyncConnection, week: Week) -> list[Any]:
    """The open streams read whole for most of the week: time a stream could not be read says
    nothing about what the owner would have done with what it logged."""
    r, s = stream_read_hours.c, streams.c
    read = (
        select(r.stream_id, func.count().label("hours"))
        .where(_in_week(r.hour_ms, week))
        .group_by(r.stream_id)
        .subquery()
    )
    hours = (week.to_ms - week.from_ms) / _HOUR_MS
    rows = await conn.execute(
        select(
            s.id,
            s.source_id,
            sources.c.name.label("host"),
            s.name,
            s.image,
            s.pin,
            s.pin_origin,
        )
        .join(sources, sources.c.id == s.source_id)
        .join(read, read.c.stream_id == s.id)
        .where(_stream_open(), read.c.hours >= READ_SHARE * hours)
        .order_by(s.id)
    )
    return list(rows)


def _did(events: Sequence[Any]) -> tuple[str, ...]:
    placed: dict[str, int] = {}
    last_pin: tuple[int, str] | None = None
    for n, one in enumerate(events):
        if one.type != "pinned":
            placed.setdefault(one.type, n)
        elif one.pin is None:
            last_pin = (n, "unpinned")
        elif one.pin in _PINS:
            last_pin = (n, f"pinned {one.pin}")
    order = [(n, word) for word, n in placed.items()]
    if last_pin is not None:
        order.append(last_pin)
    return tuple(word for _, word in sorted(order))


def floor_of(held: calibration._Tally | None) -> Floor:
    if held is None:
        return Floor(0, 0, 0)
    return Floor(held.alerts, sum(held.acted.values()), held.pinned)


def wanted(floor: Floor) -> Pin | None:
    # Two quietened alerts are at least two alerts, so the share never divides by nothing.
    quiet = floor.quieted >= MIN_QUIETED and floor.quieted / floor.alerts >= QUIET_SHARE
    loud = floor.pinned >= MIN_PINNED
    # Both at once is the owner saying two things, and neither is the safer guess.
    if quiet == loud:
        return None
    return "digest" if quiet else "alert"


async def _floors(
    conn: AsyncConnection, stream_ids: Collection[int], week: Week
) -> dict[int, Floor]:
    tally = await _tally(conn, week.to_ms - 1, stream_ids=stream_ids, since_ms=week.from_ms)
    return {stream_id: floor_of(tally.get(stream_id)) for stream_id in stream_ids}


def _keyed_id(key: str) -> int | None:
    found = key.partition(":")[2]
    return int(found) if found.isdecimal() else None


async def _remembered(conn: AsyncConnection, now_ms: int) -> tuple[set[int], set[int]]:
    """The streams a pin for which, and the facts a removal of which, the owner dismissed or let
    lapse in the last 90 days: offering one again would be refused by `offer_counted`, after it
    had been paid for."""
    su = suggestions.c
    rows = await conn.execute(
        select(su.kind, su.dedupe_key).where(
            su.status.in_((Status.DISMISSED, Status.LAPSED)),
            su.decided_ms > now_ms - DISMISS_MEMORY_MS,
            or_(
                and_(su.kind == calibration.KIND, su.dedupe_key.startswith("stream:")),
                and_(
                    su.kind == KIND,
                    or_(su.dedupe_key.startswith("pin:"), su.dedupe_key.startswith("fact:")),
                ),
            ),
        )
    )
    pins: set[int] = set()
    removals: set[int] = set()
    for kind, key in rows:
        found = _keyed_id(key)
        if found is None:
            continue
        (removals if kind == KIND and key.startswith("fact:") else pins).add(found)
    return pins, removals


async def _calibrating(conn: AsyncConnection) -> set[int]:
    su = suggestions.c
    found = await conn.scalars(
        select(su.stream_id).where(
            su.kind == calibration.KIND, su.status == Status.OPEN, su.stream_id.is_not(None)
        )
    )
    return {stream_id for stream_id in found if stream_id is not None}


async def _wanting_alert(
    conn: AsyncConnection, stream_ids: Collection[int], week: Week, now_ms: int
) -> set[int]:
    """The streams of which the owner has pinned an issue to alert since the week began. The
    floor counts only an alert pin that still holds and ends with the week, but one cleared since,
    or made after the week, still says the digest is not what the owner wants."""
    e = issue_events.c
    found = await conn.scalars(
        select(issues.c.stream_id)
        .join(issue_events, e.issue_id == issues.c.id)
        .where(
            _counted(stream_ids),
            e.type == "pinned",
            func.json_extract(e.detail, "$.pin") == "alert",
            _by_owner(e.detail),
            e.at_ms >= week.from_ms,
            e.at_ms <= now_ms,
        )
        .distinct()
    )
    return {stream_id for stream_id in found if stream_id is not None}


def _may_pin(
    stream: Any, floor: Floor, blocked: Collection[int], wanting_alert: Collection[int]
) -> Pin | None:
    pin = wanted(floor)
    # A pin the owner chose is never second-guessed.
    if pin is None or stream.pin_origin == "owner" or stream.pin == pin or stream.id in blocked:
        return None
    if pin == "digest" and stream.id in wanting_alert:
        return None
    return pin


async def gather(conn: AsyncConnection, week: Week, now_ms: int) -> Gathered | None:
    found = await _week_streams(conn, week)
    if not found:
        return None
    ids = [stream.id for stream in found]
    i, e, ih = issues.c, issue_events.c, issue_hours.c
    counted = and_(_counted(ids), i.verdict.is_not(None))

    events = await conn.execute(
        select(
            e.issue_id,
            e.type,
            e.at_ms,
            func.json_extract(e.detail, "$.pin").label("pin"),
            _by_owner(e.detail).label("owner"),
        )
        .join(issues, i.id == e.issue_id)
        .where(counted, e.type.in_((*_ACTIONS, "alert_sent")), _in_week(e.at_ms, week))
        .order_by(e.at_ms, e.id)
    )
    alerted: set[int] = set()
    done: dict[int, list[Any]] = {}
    for one in events:
        if one.type == "alert_sent":
            alerted.add(one.issue_id)
        elif one.owner:
            done.setdefault(one.issue_id, []).append(one)

    seen = exists().where(ih.issue_id == i.id, _in_week(ih.hour_ms, week))
    acted_on = exists().where(
        e.issue_id == i.id,
        e.type.in_(_ACTIONS),
        _by_owner(e.detail),
        _in_week(e.at_ms, week),
    )
    held: dict[int, list[tuple[Any, WeekIssue]]] = {}
    for row in await conn.execute(
        select(
            i.id,
            i.stream_id,
            i.title,
            i.topic,
            i.last_seen_ms,
            func.json_extract(i.verdict, "$.base").label("base"),
        ).where(counted, or_(seen, acted_on))
    ):
        did = done.get(row.id, [])
        latest = did[-1].at_ms if did else 0
        key = (not did, -latest, row.id not in alerted, -row.last_seen_ms, row.id)
        issue = WeekIssue(
            issue_id=row.id,
            title=row.title,
            topic=row.topic,
            severity=row.base if isinstance(row.base, str) else None,
            alerted=row.id in alerted,
            did=_did(did),
        )
        held.setdefault(row.stream_id, []).append((key, issue))

    acted = {
        stream_id: sum(1 for _, issue in found_issues if issue.issue_id in done)
        for stream_id, found_issues in held.items()
    }
    # A stream the owner did nothing about has nothing to compare.
    sent = [stream for stream in found if acted.get(stream.id, 0) > 0]
    if sum(acted[stream.id] for stream in sent) < MIN_ACTED:
        return None

    floors = await _floors(conn, [stream.id for stream in sent], week)
    pins_dismissed, removals_dismissed = await _remembered(conn, now_ms)
    blocked = pins_dismissed | await _calibrating(conn)
    wanting_alert = await _wanting_alert(conn, [stream.id for stream in sent], week, now_ms)
    week_streams = sorted(
        (
            WeekStream(
                stream_id=stream.id,
                source_id=stream.source_id,
                host=stream.host,
                name=stream.name,
                image=stream.image,
                pin=stream.pin,
                pin_origin=stream.pin_origin,
                floor=floors[stream.id],
                may_pin=_may_pin(stream, floors[stream.id], blocked, wanting_alert),
                issues=tuple(issue for _, issue in sorted(held[stream.id], key=lambda p: p[0])),
                acted=acted[stream.id],
            )
            for stream in sent
        ),
        key=lambda one: (-one.acted, one.stream_id),
    )
    return Gathered(
        week=week,
        streams=tuple(week_streams),
        facts=tuple(await all_facts(conn)),
        unlabelled=frozenset(await open_removals(conn) | removals_dismissed),
    )


async def pin_stands(
    conn: AsyncConnection, stream_id: int, pin: str, week: Week, now_ms: int
) -> bool:
    floor = (await _floors(conn, [stream_id], week))[stream_id]
    if wanted(floor) != pin:
        return False
    return pin != "digest" or not await _wanting_alert(conn, [stream_id], week, now_ms)
