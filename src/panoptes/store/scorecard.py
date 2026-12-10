"""Every alert Panoptes delivered in a period and what became of it, counted from the issues'
events as they are stored, so that nothing is kept for it. Calibration proposes from the same
read, so that what the Learning tab shows and what the nightly step acts on never disagree."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    conversation_turns,
    conversations,
    issue_events,
    issues,
    sources,
    streams,
    suggestions,
)
from panoptes.store.actions import ACTING_ON_IT
from panoptes.store.suggestions import Status
from panoptes.store.views import Ref

PERIODS = (7, 30, 90)
MAX_WEEKS = 8
# A stream is too loud when the owner quietened at least this share of this many alerts.
MIN_ALERTS = 3
SHARE = 0.8

QUIETENED = "quietened"
CLEARED = "cleared"
NEEDED = "needed"

_DAY_MS = 86_400_000
_WEEK_MS = 7 * _DAY_MS
_LOWER = ("digest", "ignore")
_QUIETING = ("muted", "ignored")
# What tells whether a problem stopped by itself: the first of these after the alert.
_SETTLING = ("resolved", "unmuted", "reopened", "pinned")
_CALIBRATION = "calibration"


@dataclass(frozen=True)
class Alert:
    issue_id: int
    source_id: int
    stream_id: int | None
    at_ms: int
    # A log issue of a stream that is no hard rule, the only kind a learnt pin binds.
    tunable: bool
    outcome: str
    # What the owner did that quietened it: `muted`, `ignored` or `pinned`.
    by: str | None


@dataclass(frozen=True)
class Week:
    from_ms: int
    alerts: int
    quietened: int


@dataclass(frozen=True)
class Service:
    source: Ref
    # None for a problem of the host itself.
    stream: Ref | None
    alerts: int
    needed: int
    quietened: int
    cleared: int
    # Those of the alerts that learning never tunes: hard rules and health.
    fixed: int
    reading: str
    pin: str | None
    origin: str | None


@dataclass(frozen=True)
class Scorecard:
    days: int
    # How long a resolved issue's history is kept, which a longer period cannot see past.
    kept_days: int
    alerts: int
    needed: int
    quietened: int
    cleared: int
    # Of the alerts, those whose issue the owner asked the model about after it was sent.
    looked_into: int
    # The issues first seen in the period, alerted on or not.
    raised: int
    weeks: list[Week]
    services: list[Service]


def mostly_quietened(alerts: int, quietened: int) -> bool:
    return alerts >= MIN_ALERTS and quietened / alerts >= SHARE


def by_owner(detail: Any) -> Any:
    # An event written before events said who acted was always the owner's.
    return func.coalesce(func.json_extract(detail, "$.by"), "owner") == "owner"


def tunable(stream_ids: Collection[int] | None = None) -> Any:
    # Hard rules alert whatever the stream's suggested pin, so the owner quieting one says nothing
    # about the stream's log issues.
    counted = and_(
        issues.c.kind == "log", issues.c.hard_rule.is_(False), issues.c.stream_id.is_not(None)
    )
    if stream_ids is None:
        return counted
    return and_(counted, issues.c.stream_id.in_(list(stream_ids)))


def _dealing(ev: Any) -> bool:
    # A mute the owner marked so is no quietening: the alert was right, and they are dealing
    # with it.
    return bool(ev.owner) and ev.type == "muted" and ev.why in ACTING_ON_IT


def _outcome(alert_ms: int, after: list[Any]) -> tuple[str, str | None]:
    following = [ev for ev in after if ev.at_ms >= alert_ms]
    # Each alert is credited to the first thing the owner did to quieten the issue, whenever that
    # was: one mute answers every alert of the issue before it.
    for ev in following:
        if not ev.owner or _dealing(ev):
            continue
        if ev.type in _QUIETING or (ev.type == "pinned" and ev.pin in _LOWER):
            return QUIETENED, ev.type
    # A mute that says the owner is dealing with it is their touch, as a pin to alert is.
    first = next((ev for ev in following if ev.type in _SETTLING or _dealing(ev)), None)
    # The pipeline's own resolve says who made it only when a window or quiet hours did.
    if first is not None and first.type == "resolved" and first.by != "owner":
        return CLEARED, None
    return NEEDED, None


async def read_alerts(
    conn: AsyncConnection,
    since_ms: int,
    now_ms: int,
    *,
    stream_ids: Collection[int] | None = None,
    tunable_only: bool = False,
) -> list[Alert]:
    """The alerts delivered from `since_ms` to `now_ms`, oldest first, each with what became of
    it by `now_ms`. An alert is counted when a channel first delivered it, since one that was
    planned and never delivered asked nothing of the owner; the notifier writes one event for
    each issue it named."""
    e = issue_events.c
    # Under a name of its own, so that the read of what followed can ask for these issues.
    a = issue_events.alias("sent").c
    where = [a.type == "alert_sent", a.at_ms >= since_ms, a.at_ms <= now_ms]
    if tunable_only:
        where.append(tunable(stream_ids))
    elif stream_ids is not None:
        where.append(issues.c.stream_id.in_(list(stream_ids)))
    sent = list(
        await conn.execute(
            select(
                a.issue_id,
                a.at_ms,
                issues.c.source_id,
                issues.c.stream_id,
                tunable().label("tunable"),
            )
            .join(issues, issues.c.id == a.issue_id)
            .where(*where)
            .order_by(a.at_ms, a.id)
        )
    )
    if not sent:
        return []
    rows = await conn.execute(
        select(
            e.issue_id,
            e.type,
            e.at_ms,
            func.json_extract(e.detail, "$.pin").label("pin"),
            func.json_extract(e.detail, "$.by").label("by"),
            func.json_extract(e.detail, "$.why").label("why"),
            by_owner(e.detail).label("owner"),
        )
        .where(
            # By a query, not a list, since a noisy quarter's issues are more than SQLite takes
            # as values.
            e.issue_id.in_(
                select(a.issue_id).join(issues, issues.c.id == a.issue_id).where(*where)
            ),
            e.at_ms >= since_ms,
            e.at_ms <= now_ms,
            e.type.in_((*_QUIETING, *_SETTLING)),
        )
        .order_by(e.at_ms, e.id)
    )
    after: dict[int, list[Any]] = {}
    for ev in rows:
        after.setdefault(ev.issue_id, []).append(ev)
    found: list[Alert] = []
    for one in sent:
        outcome, by = _outcome(one.at_ms, after.get(one.issue_id, []))
        found.append(
            Alert(
                issue_id=one.issue_id,
                source_id=one.source_id,
                stream_id=one.stream_id,
                at_ms=one.at_ms,
                tunable=bool(one.tunable),
                outcome=outcome,
                by=by,
            )
        )
    return found


@dataclass
class _Row:
    alerts: int = 0
    needed: int = 0
    quietened: int = 0
    cleared: int = 0
    tunable: int = 0
    tunable_quietened: int = 0

    def add(self, alert: Alert) -> None:
        self.alerts += 1
        self.needed += alert.outcome == NEEDED
        self.quietened += alert.outcome == QUIETENED
        self.cleared += alert.outcome == CLEARED
        self.tunable += alert.tunable
        self.tunable_quietened += alert.tunable and alert.outcome == QUIETENED


def _reading(held: _Row, suggested: str | None, pin: str | None) -> str:
    """What Panoptes makes of a service's alerts, which speaks only of those learning may tune."""
    if held.tunable == 0:
        return "fixed"
    if suggested is not None:
        return f"suggested_{suggested}"
    if pin is not None:
        return "pinned"
    if mostly_quietened(held.tunable, held.tunable_quietened):
        return "loud"
    return "mixed" if held.tunable_quietened else "right"


def _weeks(found: list[Alert], now_ms: int, kept_days: int) -> list[Week]:
    # A week whose resolved issues have had their events deleted would count too few.
    shown = max(1, min(MAX_WEEKS, kept_days // 7))
    counts = [[0, 0] for _ in range(shown)]
    for alert in found:
        # A week takes its first millisecond and not its last, as a period does.
        back = max(0, now_ms - alert.at_ms - 1) // _WEEK_MS
        if back < shown:
            counts[back][0] += 1
            counts[back][1] += alert.outcome == QUIETENED
    return [
        Week(
            from_ms=now_ms - (back + 1) * _WEEK_MS,
            alerts=counts[back][0],
            quietened=counts[back][1],
        )
        for back in reversed(range(shown))
    ]


async def _suggested(conn: AsyncConnection, stream_ids: list[int]) -> dict[int, str]:
    s = suggestions.c
    rows = await conn.execute(
        select(s.stream_id, func.json_extract(s.proposal, "$.pin")).where(
            s.kind == _CALIBRATION, s.status == Status.OPEN, s.stream_id.in_(stream_ids)
        )
    )
    return {stream_id: pin for stream_id, pin in rows if pin in ("digest", "alert")}


async def _services(conn: AsyncConnection, found: list[Alert]) -> list[Service]:
    held: dict[tuple[int, int | None], _Row] = {}
    for alert in found:
        held.setdefault((alert.source_id, alert.stream_id), _Row()).add(alert)
    if not held:
        return []
    stream_ids = sorted({stream_id for _, stream_id in held if stream_id is not None})
    hosts = dict(
        (row.id, row.name)
        for row in await conn.execute(
            select(sources.c.id, sources.c.name).where(
                sources.c.id.in_(sorted({source_id for source_id, _ in held}))
            )
        )
    )
    s = streams.c
    named = {
        row.id: row
        for row in await conn.execute(
            select(s.id, s.name, s.pin, s.pin_origin).where(s.id.in_(stream_ids))
        )
    }
    suggested = await _suggested(conn, stream_ids)
    services: list[Service] = []
    for (source_id, stream_id), row in held.items():
        stream = None if stream_id is None else named[stream_id]
        pin = None if stream is None else stream.pin
        services.append(
            Service(
                source=Ref(source_id, hosts[source_id]),
                stream=None if stream is None else Ref(stream.id, stream.name),
                alerts=row.alerts,
                needed=row.needed,
                quietened=row.quietened,
                cleared=row.cleared,
                fixed=row.alerts - row.tunable,
                reading=_reading(row, None if stream_id is None else suggested.get(stream_id), pin),
                pin=pin,
                origin=None if stream is None or pin is None else stream.pin_origin,
            )
        )
    services.sort(
        key=lambda one: (
            -one.quietened,
            -one.alerts,
            one.source.name,
            "" if one.stream is None else one.stream.name,
            one.source.id,
            0 if one.stream is None else one.stream.id,
        )
    )
    return services


async def _looked_into(conn: AsyncConnection, found: list[Alert]) -> int:
    """How many of the alerts the owner asked the model about afterwards, in the issue's own
    thread: their touch, as acknowledging is, but it decides no alert's outcome."""
    if not found:
        return 0
    t, c = conversation_turns.c, conversations.c
    rows = await conn.execute(
        select(c.issue_id, func.max(t.at_ms).label("last_ms"))
        .join(conversations, c.id == t.conversation_id)
        .where(t.role == "owner", c.issue_id.in_({alert.issue_id for alert in found}))
        .group_by(c.issue_id)
    )
    asked = {row.issue_id: row.last_ms for row in rows}
    return sum(asked.get(alert.issue_id, -1) >= alert.at_ms for alert in found)


async def read_scorecard(
    conn: AsyncConnection, *, now_ms: int, days: int, keep_resolved_days: int
) -> Scorecard:
    since_ms = now_ms - days * _DAY_MS
    # One read serves the period and the weeks, whichever reaches further back.
    read = await read_alerts(conn, min(since_ms, now_ms - MAX_WEEKS * _WEEK_MS), now_ms)
    found = [alert for alert in read if alert.at_ms >= since_ms]
    raised = await conn.scalar(
        select(func.count())
        .select_from(issues)
        .where(issues.c.first_seen_ms >= since_ms, issues.c.first_seen_ms <= now_ms)
    )
    return Scorecard(
        days=days,
        kept_days=keep_resolved_days,
        alerts=len(found),
        needed=sum(alert.outcome == NEEDED for alert in found),
        quietened=sum(alert.outcome == QUIETENED for alert in found),
        cleared=sum(alert.outcome == CLEARED for alert in found),
        looked_into=await _looked_into(conn, found),
        raised=int(raised or 0),
        weeks=_weeks(read, now_ms, keep_resolved_days),
        services=await _services(conn, found),
    )
