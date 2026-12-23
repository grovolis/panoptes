"""What the hub already knows that suggests an issue matters, read before the owner quietens it.

Facts and counts only, from what is stored: no source is read and no model is asked. Times are
compared and a cause is never claimed, and an issue with nothing here is not said to be harmless,
only that nothing was found."""

import time
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_events,
    issue_hours,
    issue_windows,
    issues,
    maintenance_events,
    maintenance_windows,
    outages,
    sources,
    story_members,
    streams,
)
from panoptes.pipeline import patterns
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.stories import TOGETHER_MS
from panoptes.store.matching import MAX_RULE_ISSUES, Look, matching
from panoptes.store.needs import UNREACHABLE_KEY
from panoptes.store.scorecard import by_owner

_MIN_MS = 60_000
_DAY_MS = 86_400_000
# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500

# The days an issue is counted on, and how far back a rule or a pin is judged by.
SEEN_DAYS = 14
COVERED_DAYS = 30
# The issues that matter named in one answer; the rest are counted.
MOST_NAMED = 5
# A pass tells of a beginning a while after its first line, which is the same beginning.
_SAME_MS = 15 * _MIN_MS
# How long after a story began an alert of one of its issues still belongs to it.
_ALERTED_MS = _DAY_MS

_monotonic = time.monotonic


@dataclass(frozen=True)
class Times:
    times: int
    latest_ms: int


@dataclass(frozen=True)
class Outages:
    """The beginnings that came within `TOGETHER_MS` of a host going out of reach."""

    times: int
    latest_ms: int
    # The host of the latest.
    host: str


@dataclass(frozen=True)
class Beside:
    """The times it began together with an issue that then alerted."""

    times: int
    latest_ms: int
    issue_id: int
    # A model's topic or a line's title: shown as text.
    name: str


@dataclass(frozen=True)
class Evidence:
    issue_id: int
    # A hard rule: a line or a state Panoptes alerts on whatever the model says.
    always_raised: bool = False
    outages: Outages | None = None
    beside: Beside | None = None
    alerts: Times | None = None
    alerts_30d: int = 0
    worse: Times | None = None
    # The owner once wrote what fixed it, or said they would fix it.
    fix_noted: bool = False
    will_fix: bool = False
    days_seen: int = 0
    returns: int = 0

    @property
    def matters(self) -> bool:
        return bool(
            self.always_raised
            or self.outages
            or self.beside
            or self.alerts
            or self.worse
            or self.fix_noted
            or self.will_fix
        )


@dataclass(frozen=True)
class Named:
    id: int
    # A model's topic or a line's title: shown as text.
    name: str
    # Its service and host, or its host alone.
    on: str


@dataclass(frozen=True)
class Covered:
    """What a rule or a service's pin would take of the issues seen in the last 30 days."""

    ids: list[int] = field(default_factory=list)
    issues: int = 0
    open: int = 0
    services: list[str] = field(default_factory=list)
    # The alerts sent about them in those days.
    alerts: int = 0
    # Those with something to them, the most alerted first, the first few.
    worth: list[tuple[Named, Evidence]] = field(default_factory=list)
    worth_total: int = 0
    cut_short: bool = False


def _beginnings(precise: Iterable[int], told: Iterable[int]) -> list[int]:
    """When an issue began each time, oldest first: by its lines where that is kept, else by the
    pass that told of it."""
    kept: list[int] = []
    for at in sorted({*precise, *told}):
        if not kept or at - kept[-1] > _SAME_MS:
            kept.append(at)
    return kept


async def _onsets(
    conn: AsyncConnection, ids: Sequence[int], rows: dict[int, Any]
) -> dict[int, list[int]]:
    e, w, m = issue_events.c, issue_windows.c, story_members.c
    precise: dict[int, set[int]] = {i: {row.onset_ms} for i, row in rows.items() if row.onset_ms}
    told: dict[int, set[int]] = {}
    for query in (
        select(w.issue_id, w.onset_ms).where(w.issue_id.in_(ids)),
        select(m.issue_id, m.onset_ms).where(m.issue_id.in_(ids)),
    ):
        for issue_id, at_ms in await conn.execute(query):
            precise.setdefault(issue_id, set()).add(at_ms)
    for issue_id, at_ms in await conn.execute(
        select(e.issue_id, e.at_ms).where(e.issue_id.in_(ids), e.type.in_(("created", "returned")))
    ):
        told.setdefault(issue_id, set()).add(at_ms)
    return {i: _beginnings(precise.get(i, ()), told.get(i, ())) for i in ids}


async def _unplanned(conn: AsyncConnection) -> list[tuple[int, str]]:
    """When a host went out of reach and its name, but for one in maintenance at the time: an
    upgrade's restart is no sign of trouble."""
    o, w, e = outages.c, maintenance_windows.c, maintenance_events.c
    planned = (
        select(w.id)
        .select_from(maintenance_windows.join(maintenance_events, e.window_id == w.id))
        .where(
            e.source_id == o.source_id,
            w.start_ms <= o.start_ms + TOGETHER_MS,
            w.end_ms >= o.start_ms,
        )
        .correlate(outages)
        .exists()
    )
    rows = await conn.execute(
        select(o.start_ms, sources.c.name)
        .join(sources, sources.c.id == o.source_id)
        .where(~planned)
        .order_by(o.start_ms)
    )
    return [(row.start_ms, row.name) for row in rows]


def _beside_outages(began: list[int], down: list[tuple[int, str]]) -> Outages | None:
    found: list[tuple[int, str]] = []
    for at in began:
        near = [one for one in down if abs(one[0] - at) <= TOGETHER_MS]
        if near:
            found.append((at, min(near, key=lambda one: abs(one[0] - at))[1]))
    return Outages(len(found), found[-1][0], found[-1][1]) if found else None


async def _beside(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, Beside]:
    mine, other = story_members.alias("mine"), story_members.alias("other")
    e, i = issue_events.c, issues.c
    rows = await conn.execute(
        select(
            mine.c.issue_id.label("of"),
            mine.c.story_id,
            mine.c.onset_ms,
            i.id,
            func.coalesce(func.nullif(i.topic, ""), i.title).label("name"),
        )
        .distinct()
        .select_from(
            mine.join(
                other,
                and_(other.c.story_id == mine.c.story_id, other.c.issue_id != mine.c.issue_id),
            )
            .join(issues, i.id == other.c.issue_id)
            .join(
                issue_events,
                and_(
                    e.issue_id == other.c.issue_id,
                    e.type == "alert_sent",
                    e.at_ms >= other.c.onset_ms,
                    e.at_ms <= other.c.onset_ms + _ALERTED_MS,
                ),
            )
        )
        .where(mine.c.issue_id.in_(ids))
        .order_by(mine.c.onset_ms, i.id.desc())
    )
    seen: dict[int, set[int]] = {}
    latest: dict[int, Any] = {}
    for row in rows:
        seen.setdefault(row.of, set()).add(row.story_id)
        latest[row.of] = row
    return {of: Beside(len(seen[of]), row.onset_ms, row.id, row.name) for of, row in latest.items()}


async def _did(conn: AsyncConnection, ids: Sequence[int], now_ms: int) -> dict[int, Any]:
    e = issue_events.c

    def of(kind: str, *more: Any) -> Any:
        return and_(e.type == kind, *more)

    saying = and_(by_owner(e.detail), func.json_extract(e.detail, "$.why") == "will_fix")
    recent = e.at_ms >= now_ms - COVERED_DAYS * _DAY_MS
    rows = await conn.execute(
        select(
            e.issue_id,
            func.count().filter(of("alert_sent")).label("alerts"),
            func.max(e.at_ms).filter(of("alert_sent")).label("alerted_ms"),
            func.count().filter(of("alert_sent", recent)).label("alerts_recent"),
            func.count().filter(of("escalated")).label("worse"),
            func.max(e.at_ms).filter(of("escalated")).label("worse_ms"),
            func.count().filter(of("returned")).label("returns"),
            func.count().filter(saying).label("will_fix"),
        )
        .where(e.issue_id.in_(ids))
        .group_by(e.issue_id)
    )
    return {row.issue_id: row for row in rows}


async def _days(conn: AsyncConnection, ids: Sequence[int], now_ms: int) -> dict[int, int]:
    h = issue_hours.c
    # Days counted back from now, so that no time zone is needed to say how many.
    back = (now_ms - h.hour_ms) / _DAY_MS
    rows = await conn.execute(
        select(h.issue_id, func.count(func.distinct(func.floor(back))))
        .where(h.issue_id.in_(ids), h.hour_ms > now_ms - SEEN_DAYS * _DAY_MS)
        .group_by(h.issue_id)
    )
    return {row[0]: int(row[1]) for row in rows}


async def read_evidence(
    conn: AsyncConnection,
    issue_ids: Collection[int],
    *,
    now_ms: int,
    noted: Collection[int] = (),
) -> dict[int, Evidence]:
    """The evidence of each of these issues; one that is gone is left out. `noted` are those the
    owner wrote a fix for, which only a route of theirs may read (`store/fixes.py`)."""
    wanted = list(dict.fromkeys(issue_ids))
    if not wanted:
        return {}
    down = await _unplanned(conn)
    found: dict[int, Evidence] = {}
    i = issues.c
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start : start + _CHUNK]
        rows = {
            row.id: row
            for row in await conn.execute(
                select(i.id, i.key, i.hard_rule, i.onset_ms).where(i.id.in_(chunk))
            )
        }
        ids = [issue_id for issue_id in chunk if issue_id in rows]
        began = await _onsets(conn, ids, rows)
        beside = await _beside(conn, ids)
        did = await _did(conn, ids, now_ms)
        days = await _days(conn, ids, now_ms)
        for issue_id in ids:
            row, past = rows[issue_id], did.get(issue_id)
            found[issue_id] = Evidence(
                issue_id=issue_id,
                always_raised=bool(row.hard_rule),
                # A host's own issue for being out of reach always begins as it goes.
                outages=None
                if row.key == UNREACHABLE_KEY
                else _beside_outages(began[issue_id], down),
                beside=beside.get(issue_id),
                alerts=Times(past.alerts, past.alerted_ms) if past and past.alerts else None,
                alerts_30d=past.alerts_recent if past else 0,
                worse=Times(past.worse, past.worse_ms) if past and past.worse else None,
                fix_noted=issue_id in noted,
                will_fix=bool(past and past.will_fix),
                days_seen=days.get(issue_id, 0),
                returns=past.returns if past else 0,
            )
    return found


def _by_weight(one: Evidence) -> tuple[bool, int, int]:
    return (not one.always_raised, -(one.alerts.times if one.alerts else 0), one.issue_id)


async def weigh(
    conn: AsyncConnection, issue_ids: Sequence[int], *, now_ms: int, noted: Collection[int] = ()
) -> Covered:
    """These issues together: how many, where, and those with something to them first."""
    i = issues.c
    found = await read_evidence(conn, issue_ids, now_ms=now_ms, noted=noted)
    ids = list(found)
    still_open = 0
    named: dict[int, Named] = {}
    for start in range(0, len(ids), _CHUNK):
        rows = await conn.execute(
            select(
                i.id,
                i.status,
                func.coalesce(func.nullif(i.topic, ""), i.title).label("name"),
                streams.c.name.label("stream"),
                sources.c.name.label("host"),
            )
            .join(sources, sources.c.id == i.source_id)
            .outerjoin(streams, streams.c.id == i.stream_id)
            .where(i.id.in_(ids[start : start + _CHUNK]))
        )
        for row in rows:
            still_open += row.status != str(Status.RESOLVED)
            on = row.host if row.stream is None else f"{row.stream} on {row.host}"
            named[row.id] = Named(row.id, row.name, on)
    worth = sorted((one for one in found.values() if one.matters), key=_by_weight)
    return Covered(
        ids=ids,
        issues=len(ids),
        open=still_open,
        services=sorted({one.on for one in named.values()}),
        alerts=sum(one.alerts_30d for one in found.values()),
        worth=[(named[one.issue_id], one) for one in worth[:MOST_NAMED]],
        worth_total=len(worth),
    )


async def covered(
    conn: AsyncConnection,
    *,
    now_ms: int,
    stream_id: int | None = None,
    pattern: str | None = None,
    rule: bool = True,
    noted: Collection[int] = (),
) -> Covered:
    """What an ignore rule (of a pattern, a stream or both) or, with `rule` off, a pin on a
    stream would take of what was seen in the last 30 days. Raises `patterns.PatternProblem` for a
    pattern that would be refused."""
    i = issues.c
    where = [
        or_(i.last_seen_ms >= now_ms - COVERED_DAYS * _DAY_MS, i.status != str(Status.RESOLVED)),
        i.stream_id.is_not(None),
    ]
    if stream_id is not None:
        where.append(i.stream_id == stream_id)
    # A rule takes only log lines; an issue's own pin wins over its service's.
    where.append(i.kind == "log" if rule else i.pin.is_(None))
    look = Look(_monotonic, _monotonic() + patterns.RULE_BUDGET_S)
    if pattern is None:
        rows = await conn.execute(
            select(i.id).where(*where).order_by(i.id).limit(MAX_RULE_ISSUES + 1)
        )
        ids = list(rows.scalars())
        look.cut_short = len(ids) > MAX_RULE_ISSUES
        ids = ids[:MAX_RULE_ISSUES]
    else:
        compiled = patterns.compile_user_pattern(pattern)
        ids = [one async for one in matching(conn, compiled, where, look)]
    found = await weigh(conn, ids, now_ms=now_ms, noted=noted)
    return replace(found, cut_short=look.cut_short)
