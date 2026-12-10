"""The Issues table's read, one row for each problem: the issues of one source that share a topic
and are shown under the same tab are one problem, and an issue with no topic is a problem of its
own. Grouped, sorted, counted and paged in SQL over every issue that matches, so that a sort, a
page and a tab's count are true of them all."""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Subquery, and_, case, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_hours, issues, sources, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.activity import HOURS, first_hour, hour_series
from panoptes.store.buckets import bucket_case
from panoptes.store.needs import _NEW_RANK, UNREACHABLE_KEY, rank
from panoptes.store.views import (
    MAX_LIST,
    IssueRow,
    _issue_row,
    _list_filters,
    _row_query,
    _type_of,
    _with_activity,
)

# The tabs of the Issues page, by what there is to do, each with the groups of the old list it
# holds; a resolved issue, which has no group, is under the last.
TABS = ("needs", "ongoing", "quiet", "aside", "resolved")
_TAB_OF = {"needs": "needs", "live": "ongoing", "wait": "ongoing", "stopped": "quiet"}
PROBLEM_SORTS = ("issue", "host", "svc", "state", "began", "last", "seen")
# The patterns a row lists, the most seen first; `members` counts them all.
MAX_PATTERNS = 20
# The ids a row carries for an action on the whole problem, as many as one action reads.
MAX_PROBLEM_IDS = 1_000

_RESOLVED = str(Status.RESOLVED)
# With nothing of a topic group open, what was resolved in the last day is its time just ended.
DAY_MS = 86_400_000
# After every rank a need has, for an issue that is not one.
_NO_RANK = 99
_TODO_ORDER = {"needs": 0, "live": 1, "wait": 2, "stopped": 3, "aside": 4}


@dataclass(frozen=True)
class Pattern:
    id: int
    title: str
    count: int
    level: int | None


@dataclass(frozen=True)
class Problem:
    # The most urgent of its issues, as the needs are ranked, then the last seen.
    lead: IssueRow
    # Its issues, the lead first and then as urgent, at most `MAX_PROBLEM_IDS`.
    ids: list[int]
    members: int
    patterns: list[Pattern]
    # Summed over its issues: sightings, the last 24 clock hours and the usual rate, which is
    # None where none of them has one.
    count: int
    last_day: list[int]
    baseline_per_hour: float | None
    first_seen_ms: int
    last_seen_ms: int
    # How many of its host's issues of its topic, under any tab, were resolved since the earliest
    # open one began: what the owner has done of the group so far.
    resolved: int = 0


@dataclass(frozen=True)
class ProblemPage:
    problems: list[Problem]
    # How many problems the tab holds under the filters, over every page.
    total: int
    # The same for each tab.
    tabs: dict[str, int]


def _members(filters: list[Any], now_ms: int) -> Subquery:
    """Every issue under `filters` with its tab, what its problem is keyed by (`source_id` with
    `topic_key`, or with `alone`, its own id, when it has no topic) and how urgent it is."""
    c = issues.c
    need_rank = rank()
    # A host that is down leads, as it does on the dashboard.
    down = and_(
        c.kind == "observation",
        c.key == UNREACHABLE_KEY,
        c.stream_id.is_(None),
        sources.c.unreachable_since_ms.is_not(None),
    )
    named = and_(c.topic.is_not(None), c.topic != "")
    own = (
        select(
            c.id,
            c.source_id,
            c.title,
            c.topic,
            c.level,
            c.count.label("occurrences"),
            c.first_seen_ms,
            c.last_seen_ms,
            c.baseline_per_hour,
            case((c.status == _RESOLVED, None), else_=bucket_case(now_ms)).label("bucket"),
            case((down, 0), else_=func.coalesce(need_rank, _NO_RANK)).label("need_rank"),
            case((need_rank == _NEW_RANK, func.coalesce(c.level, -1)), else_=0).label(
                "level_first"
            ),
            # SQLite's lower, as the topic's filter and the old list's folds compare it.
            case((named, func.lower(c.topic)), else_=None).label("topic_key"),
            case((named, 0), else_=c.id).label("alone"),
            sources.c.name.label("source_name"),
            streams.c.name.label("stream_name"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(*filters)
        .subquery("own")
    )
    tab = case(
        (own.c.bucket.is_(None), "resolved"),
        *((own.c.bucket == bucket, name) for bucket, name in _TAB_OF.items()),
        else_="aside",
    )
    return select(own, tab.label("tab")).subquery("members")


def _urgency(m: Subquery) -> list[Any]:
    """The order of a problem's issues, its lead first."""
    return [m.c.need_rank, m.c.level_first.desc(), m.c.last_seen_ms.desc(), m.c.id.desc()]


def _problems(m: Subquery) -> Subquery:
    """One row for each problem: its lead's, with what is summed over its issues."""
    over: dict[str, Any] = {
        "partition_by": [m.c.tab, m.c.source_id, m.c.topic_key, m.c.alone],
        "order_by": _urgency(m),
        # The whole problem for every row, so that one window serves each column.
        "rows": (None, None),
    }
    ranked = select(
        m,
        func.first_value(m.c.id).over(**over).label("lead_id"),
        func.count().over(**over).label("members"),
        func.sum(m.c.occurrences).over(**over).label("seen"),
        func.min(m.c.first_seen_ms).over(**over).label("began"),
        func.max(m.c.last_seen_ms).over(**over).label("last"),
        func.sum(m.c.baseline_per_hour).over(**over).label("usual"),
    ).subquery("ranked")
    return select(ranked).where(ranked.c.id == ranked.c.lead_id).subquery("problems")


def _order(p: Subquery, sort: str, descending: bool) -> list[Any]:
    todo = case(_TODO_ORDER, value=p.c.bucket, else_=len(_TODO_ORDER))
    named = case((p.c.topic_key.is_not(None), p.c.topic), else_=p.c.title)
    # Each column's keys, with whether each runs upward when the column is sorted upward.
    columns: dict[str, list[tuple[Any, bool]]] = {
        # What to do first, as the needs are ranked, and within it the newest first.
        "state": [
            (todo, True),
            (p.c.need_rank, True),
            (p.c.level_first, False),
            (p.c.began, False),
        ],
        "issue": [(func.lower(named), True)],
        "host": [(func.lower(p.c.source_name), True)],
        "svc": [(func.lower(func.coalesce(p.c.stream_name, "")), True)],
        "began": [(p.c.began, True)],
        "last": [(p.c.last, True)],
        "seen": [(p.c.seen, True)],
    }
    keys = [*columns[sort], (p.c.id, True)]
    return [k if up != descending else k.desc() for k, up in keys]


async def _tab_counts(conn: AsyncConnection, m: Subquery) -> dict[str, int]:
    # A problem is one key under one tab, so its issues need not be ranked to be counted.
    keys = select(m.c.tab).group_by(m.c.tab, m.c.source_id, m.c.topic_key, m.c.alone).subquery()
    counted = dict.fromkeys(TABS, 0)
    for tab, n in await conn.execute(select(keys.c.tab, func.count()).group_by(keys.c.tab)):
        counted[tab] = n
    return counted


async def _shared(
    conn: AsyncConnection, m: Subquery, tab: str, found: list[Any], now_ms: int
) -> tuple[dict[int, list[Any]], dict[int, list[int]]]:
    """For each problem of the page with more than one issue, by its lead: its issues, the most
    urgent first, and their sightings summed over the last 24 clock hours."""
    lead_of = {(row.source_id, row.topic_key): row.id for row in found if row.members > 1}
    if not lead_of:
        return {}, {}
    among = [m.c.tab == tab, tuple_(m.c.source_id, m.c.topic_key).in_(list(lead_of))]
    issues_of: dict[int, list[Any]] = defaultdict(list)
    for row in await conn.execute(
        select(m.c.source_id, m.c.topic_key, m.c.id, m.c.title, m.c.occurrences, m.c.level)
        .where(*among)
        .order_by(*_urgency(m))
    ):
        issues_of[lead_of[row.source_id, row.topic_key]].append(row)
    first = first_hour(now_ms)
    h = issue_hours.c
    hours_of: dict[int, dict[int, int]] = defaultdict(dict)
    for source_id, topic_key, hour_ms, n in await conn.execute(
        select(m.c.source_id, m.c.topic_key, h.hour_ms, func.sum(h.count))
        .select_from(m.join(issue_hours, h.issue_id == m.c.id))
        .where(*among, h.hour_ms >= first)
        .group_by(m.c.source_id, m.c.topic_key, h.hour_ms)
    ):
        hours_of[lead_of[source_id, topic_key]][hour_ms] = int(n)
    return issues_of, {lead: hour_series(first, counts) for lead, counts in hours_of.items()}


def _patterns(rows: list[Any]) -> list[Pattern]:
    most_seen = sorted(rows, key=lambda row: (-row.occurrences, row.id))
    return [Pattern(r.id, r.title, r.occurrences, r.level) for r in most_seen[:MAX_PATTERNS]]


async def problem_page(
    conn: AsyncConnection,
    *,
    now_ms: int,
    tab: str = "needs",
    source_id: int | None = None,
    stream_id: int | None = None,
    q: str | None = None,
    min_level: int | None = None,
    kind: str | None = None,
    severity: str | None = None,
    topic: str | None = None,
    title: str | None = None,
    type_: str | None = None,
    maintenance: int | None = None,
    sort: str = "state",
    descending: bool = False,
    offset: int = 0,
    limit: int = 50,
) -> ProblemPage:
    """A page of the problems under one tab. The filters are the table's, and narrow the issues
    before they are grouped, so that a problem holds, counts and sums only those that match."""
    filters = [
        *_list_filters(
            status="all",
            source_id=source_id,
            stream_id=stream_id,
            q=q,
            min_level=min_level,
            kind=kind,
            severity=severity,
            topic=topic,
            title=title,
            maintenance=maintenance,
        ),
        *([] if type_ is None else [_type_of() == type_]),
    ]
    m = _members(filters, now_ms)
    tabs = await _tab_counts(conn, m)
    p = _problems(m)
    found = list(
        await conn.execute(
            select(p)
            .where(p.c.tab == tab)
            .order_by(*_order(p, sort, descending))
            .offset(offset)
            .limit(max(1, min(limit, MAX_LIST)))
        )
    )
    if not found:
        return ProblemPage([], tabs[tab], tabs)
    lead_ids = [row.id for row in found]
    rows = {
        row.id: _issue_row(row, now_ms)
        for row in await conn.execute(_row_query(now_ms).where(issues.c.id.in_(lead_ids)))
    }
    leads = {
        row.id: row
        for row in await _with_activity(conn, [rows[i] for i in lead_ids], now_ms, HOURS)
    }
    issues_of, hours_of = await _shared(conn, m, tab, found, now_ms)
    done = await resolved_counts(
        conn,
        {(row.source_id, row.topic_key) for row in found if row.topic_key is not None},
        now_ms=now_ms,
    )
    problems = []
    for row in found:
        lead = leads[row.id]
        among = issues_of.get(row.id)
        problems.append(
            Problem(
                lead=lead,
                ids=[row.id] if among is None else [r.id for r in among[:MAX_PROBLEM_IDS]],
                members=row.members,
                patterns=_patterns([row] if among is None else among),
                count=int(row.seen),
                last_day=lead.last_day if among is None else hours_of.get(row.id, [0] * HOURS),
                baseline_per_hour=row.usual,
                first_seen_ms=row.began,
                last_seen_ms=row.last,
                resolved=0
                if row.topic_key is None
                else done.get((row.source_id, row.topic_key), 0),
            )
        )
    return ProblemPage(problems, tabs[tab], tabs)


async def resolved_counts(
    conn: AsyncConnection, keys: Collection[tuple[int, str]], *, now_ms: int
) -> dict[tuple[int, str], int]:
    """For each (source, topic in lower case), how many of its issues were resolved this time of
    the group, as `groups.topic_group` counts them."""
    if not keys:
        return {}
    c = issues.c
    topic_key = func.lower(c.topic)
    wanted = tuple_(c.source_id, topic_key).in_(list(keys))
    began = (
        select(
            c.source_id,
            topic_key.label("topic_key"),
            func.min(c.episode_started_ms).label("began"),
        )
        .where(wanted, c.status != _RESOLVED)
        .group_by(c.source_id, topic_key)
        .subquery()
    )
    since = func.coalesce(began.c.began, now_ms - DAY_MS)
    rows = await conn.execute(
        select(c.source_id, topic_key.label("topic_key"), func.count().label("n"))
        .select_from(issues)
        .outerjoin(began, and_(began.c.source_id == c.source_id, began.c.topic_key == topic_key))
        .where(wanted, c.status == _RESOLVED, c.resolved_ms >= since)
        .group_by(c.source_id, topic_key)
    )
    return {(row.source_id, row.topic_key): int(row.n) for row in rows}
