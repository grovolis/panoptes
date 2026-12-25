"""The reads only an assistant asks for, through the MCP server: issues narrowed and ordered as a
program wants them, the streams, stories and digests by id, the streams holding most of what is
open, and the hub's figures over a few days.

The web app's pages read through `views.py`, whose list is built for a page and its folds; these
read only the columns a result carries. Each pages by the values it orders by, the id last, so a
cursor resumes after the last row sent whatever was written meanwhile.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    digests,
    issue_events,
    issue_hours,
    issues,
    model_calls,
    sources,
    stories,
    stream_hours,
    streams,
)
from panoptes.pipeline.lifecycle import Status
from panoptes.store.stories import in_story

_RESOLVED = str(Status.RESOLVED)
# Below each, the severities a `min_severity` leaves out.
_BELOW = {"digest": ("ignore",), "alert": ("ignore", "digest")}

IssueSort = Literal["newest", "last_seen", "count"]


@dataclass(frozen=True)
class IssueFilter:
    status: str = "open"
    source_id: int | None = None
    stream_id: int | None = None
    kind: str | None = None
    severity: str | None = None
    min_severity: str | None = None
    topic: str | None = None
    story_id: int | None = None
    q: str | None = None
    seen_since: int | None = None


@dataclass(frozen=True)
class ListedIssue:
    id: int
    source_id: int
    source_name: str
    stream_id: int | None
    stream_name: str | None
    kind: str
    status: str
    severity: str | None
    title: str
    topic: str | None
    first_seen_ms: int
    last_seen_ms: int
    count: int


def _like(text: str) -> str:
    # The program's text is matched as typed, so its wildcards are escaped.
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _issue_filters(wanted: IssueFilter) -> list[Any]:
    c = issues.c
    found: list[Any] = []
    if wanted.status == "open":
        found.append(c.status != _RESOLVED)
    elif wanted.status == "resolved":
        found.append(c.status == _RESOLVED)
    for column, value in (
        (c.source_id, wanted.source_id),
        (c.stream_id, wanted.stream_id),
        (c.kind, wanted.kind),
        (c.severity, wanted.severity),
    ):
        if value is not None:
            found.append(column == value)
    if wanted.min_severity is not None:
        # An issue not yet judged is kept: nothing says it matters less.
        found.append(or_(c.severity.is_(None), c.severity.not_in(_BELOW[wanted.min_severity])))
    if wanted.topic is not None:
        found.append(func.lower(c.topic) == func.lower(wanted.topic))
    if wanted.story_id is not None:
        found.append(in_story(wanted.story_id))
    if wanted.q is not None:
        pattern = _like(wanted.q)
        found.append(or_(c.title.ilike(pattern, escape="\\"), c.topic.ilike(pattern, escape="\\")))
    if wanted.seen_since is not None:
        found.append(c.last_seen_ms >= wanted.seen_since)
    return found


def _sort_column(sort: IssueSort) -> Any:
    return {"newest": None, "last_seen": issues.c.last_seen_ms, "count": issues.c.count}[sort]


def _after(sort: IssueSort, cursor: tuple[int, ...]) -> Any:
    """The rows after the cursor in the order of `sort`, the greatest first."""
    c = issues.c
    column = _sort_column(sort)
    if column is None:
        return c.id < cursor[-1]
    value, last_id = cursor
    return or_(column < value, and_(column == value, c.id < last_id))


async def began_ms(conn: AsyncConnection, issue_id: int) -> int | None:
    """When an issue last began, or None when there is no such issue."""
    found = await conn.scalar(select(issues.c.episode_started_ms).where(issues.c.id == issue_id))
    return None if found is None else int(found)


async def issue_page(
    conn: AsyncConnection,
    wanted: IssueFilter,
    *,
    sort: IssueSort,
    cursor: tuple[int, ...] | None,
    limit: int,
) -> tuple[list[ListedIssue], int]:
    """A page of the issues `wanted` asks for in the order of `sort`, after `cursor` (the id, or
    the value sorted by and the id), and how many match after it, this page's included."""
    c = issues.c
    filters = _issue_filters(wanted)
    if cursor is not None:
        filters.append(_after(sort, cursor))
    column = _sort_column(sort)
    order = [c.id.desc()] if column is None else [column.desc(), c.id.desc()]
    rows = await conn.execute(
        select(
            c.id,
            c.source_id,
            sources.c.name.label("source_name"),
            c.stream_id,
            streams.c.name.label("stream_name"),
            c.kind,
            c.status,
            c.severity,
            c.title,
            c.topic,
            c.first_seen_ms,
            c.last_seen_ms,
            c.count,
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(*filters)
        .order_by(*order)
        .limit(limit)
    )
    page = [ListedIssue(**row._mapping) for row in rows]
    matched = await conn.scalar(select(func.count()).select_from(issues).where(*filters))
    return page, int(matched or 0)


# --- the streams -------------------------------------------------------------------------------


@dataclass(frozen=True)
class ListedStream:
    id: int
    source_id: int
    source_name: str
    name: str
    open: int
    gone: bool
    logs: bool
    ignored: bool
    last_event_ms: int | None


def _open_of_stream() -> Any:
    return (
        select(func.count())
        .where(issues.c.stream_id == streams.c.id, issues.c.status != _RESOLVED)
        .scalar_subquery()
    )


async def stream_page(
    conn: AsyncConnection,
    *,
    source_id: int | None,
    cursor: tuple[int, int] | None,
    limit: int,
) -> tuple[list[ListedStream], int]:
    """A page of the streams, by host and then by id, after `cursor` (a host's id and a
    stream's), and how many there are from it on."""
    s = streams.c
    filters: list[Any] = []
    if source_id is not None:
        filters.append(s.source_id == source_id)
    if cursor is not None:
        host, last = cursor
        filters.append(or_(s.source_id > host, and_(s.source_id == host, s.id > last)))
    rows = await conn.execute(
        select(
            s.id,
            s.source_id,
            sources.c.name.label("source_name"),
            s.name,
            _open_of_stream().label("open"),
            s.gone,
            s.logs_available.label("logs"),
            s.ignored,
            s.last_event_ms,
        )
        .join(sources, sources.c.id == s.source_id)
        .where(*filters)
        .order_by(s.source_id, s.id)
        .limit(limit)
    )
    page = [ListedStream(**row._mapping) for row in rows]
    total = await conn.scalar(select(func.count()).select_from(streams).where(*filters))
    return page, int(total or 0)


# --- stories and digests -----------------------------------------------------------------------


async def story_ids(
    conn: AsyncConnection, *, before_id: int | None, limit: int
) -> tuple[list[int], int]:
    """The ids of a page of stories, the newest first, before `before_id`, and how many there are
    from it on."""
    filters = [] if before_id is None else [stories.c.id < before_id]
    ids = list(
        await conn.scalars(
            select(stories.c.id).where(*filters).order_by(stories.c.id.desc()).limit(limit)
        )
    )
    total = await conn.scalar(select(func.count()).select_from(stories).where(*filters))
    return ids, int(total or 0)


async def digest_items(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, int]:
    """How many items each digest holds."""
    if not ids:
        return {}
    rows = await conn.execute(
        select(digests.c.id, func.json_array_length(digests.c["items"])).where(
            digests.c.id.in_(list(ids))
        )
    )
    return {row[0]: int(row[1] or 0) for row in rows}


async def digests_from(conn: AsyncConnection, before_id: int | None) -> int:
    filters = [] if before_id is None else [digests.c.id < before_id]
    return int(await conn.scalar(select(func.count()).select_from(digests).where(*filters)) or 0)


# --- the streams holding most of what is open --------------------------------------------------


@dataclass(frozen=True)
class Noisy:
    source_id: int
    source_name: str
    stream_id: int | None
    stream_name: str | None
    open: int
    ignore: int
    # The open issue seen most often there, and its title.
    issue_id: int
    title: str


async def noisy_streams(conn: AsyncConnection, *, source_id: int | None, limit: int) -> list[Noisy]:
    """The streams (or a host as a whole, for issues of no stream) holding the most open issues,
    the most first."""
    c = issues.c
    filters: list[Any] = [c.status != _RESOLVED]
    if source_id is not None:
        filters.append(c.source_id == source_id)
    grouped = (
        await conn.execute(
            select(
                c.source_id,
                c.stream_id,
                func.count().label("open"),
                func.sum(case((c.severity == "ignore", 1), else_=0)).label("ignore"),
            )
            .where(*filters)
            .group_by(c.source_id, c.stream_id)
            .order_by(func.count().desc(), c.source_id, c.stream_id)
            .limit(limit)
        )
    ).all()
    found: list[Noisy] = []
    for row in grouped:
        own = c.stream_id == row.stream_id if row.stream_id is not None else c.stream_id.is_(None)
        top = (
            await conn.execute(
                select(c.id, c.title, sources.c.name, streams.c.name)
                .join(sources, sources.c.id == c.source_id)
                .outerjoin(streams, streams.c.id == c.stream_id)
                .where(*filters, c.source_id == row.source_id, own)
                .order_by(c.count.desc(), c.id.desc())
                .limit(1)
            )
        ).one()
        found.append(
            Noisy(
                source_id=row.source_id,
                source_name=top[2],
                stream_id=row.stream_id,
                stream_name=top[3],
                open=row.open,
                ignore=int(row.ignore or 0),
                issue_id=top[0],
                title=top[1],
            )
        )
    return found


# --- the hub's figures over days ---------------------------------------------------------------


@dataclass
class StreamFigures:
    source_id: int
    source_name: str
    stream_id: int | None
    stream_name: str | None
    issues: list[int]
    lines: list[int]


@dataclass(frozen=True)
class Template:
    issue_id: int
    source_id: int
    source_name: str
    stream_id: int | None
    stream_name: str | None
    severity: str | None
    status: str
    title: str
    seen: int


@dataclass(frozen=True)
class Figures:
    issues: list[int]
    verdicts: dict[str, int]
    calls: int
    failed: int
    input_tokens: int
    output_tokens: int
    cost_micro: int
    templates: list[Template]
    streams: list[StreamFigures]


def _day_of(column: Any, starts: Sequence[int]) -> Any:
    """Which day of `starts` (each day's first ms, and the end last) a time falls in, the days
    being the hub's own, of whatever length its zone gives them."""
    return case(
        *((column < end, index) for index, end in enumerate(starts[1:])),
        else_=None,
    )


async def figures(
    conn: AsyncConnection,
    *,
    starts: Sequence[int],
    source_id: int | None,
    templates: int,
    stream_limit: int,
) -> Figures:
    """The hub's figures from `starts[0]` to `starts[-1]`, for one host when `source_id` is set:
    new issues each day, on the hub and on each stream; lines read each day on each stream; the
    verdicts by severity; the requests to a model; and the templates seen most."""
    days = len(starts) - 1
    begin, end = starts[0], starts[-1]
    c = issues.c
    on_host = [] if source_id is None else [c.source_id == source_id]
    new_day = _day_of(c.first_seen_ms, starts)
    per_stream: dict[tuple[int, int | None], StreamFigures] = {}
    hub = [0] * days
    names = (
        select(c.source_id, sources.c.name, c.stream_id, streams.c.name)
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
    )
    rows = await conn.execute(
        names.add_columns(new_day.label("day"), func.count())
        .where(c.first_seen_ms >= begin, c.first_seen_ms < end, *on_host)
        .group_by(c.source_id, c.stream_id, "day")
    )
    for host, host_name, stream, stream_name, day, count in rows:
        if day is None:
            continue
        key = (host, stream)
        if key not in per_stream:
            per_stream[key] = StreamFigures(
                host, host_name, stream, stream_name, [0] * days, [0] * days
            )
        per_stream[key].issues[day] += count
        hub[day] += count
    h = stream_hours.c
    lines = await conn.execute(
        select(
            streams.c.source_id,
            sources.c.name,
            h.stream_id,
            streams.c.name,
            _day_of(h.hour_ms, starts).label("day"),
            func.sum(h.events),
        )
        .join(streams, streams.c.id == h.stream_id)
        .join(sources, sources.c.id == streams.c.source_id)
        .where(
            h.hour_ms >= begin,
            h.hour_ms < end,
            *([] if source_id is None else [streams.c.source_id == source_id]),
        )
        .group_by(h.stream_id, "day")
    )
    for host, host_name, stream, stream_name, day, count in lines:
        if day is None:
            continue
        key = (host, stream)
        if key not in per_stream:
            per_stream[key] = StreamFigures(
                host, host_name, stream, stream_name, [0] * days, [0] * days
            )
        per_stream[key].lines[day] += int(count or 0)
    ranked = sorted(
        per_stream.values(),
        key=lambda f: (-sum(f.issues), -sum(f.lines), f.source_id, f.stream_id or 0),
    )
    e = issue_events.c
    severity = func.json_extract(e.detail, "$.severity")
    verdicts: dict[str, int] = defaultdict(int)
    for found, count in await conn.execute(
        select(severity, func.count())
        .join(issues, issues.c.id == e.issue_id)
        .where(e.type == "verdict", e.at_ms >= begin, e.at_ms < end, *on_host)
        .group_by(severity)
    ):
        if isinstance(found, str):
            verdicts[found] += count
    m = model_calls.c
    own_calls = (
        []
        if source_id is None
        else [m.stream_id.in_(select(streams.c.id).where(streams.c.source_id == source_id))]
    )
    use = (
        await conn.execute(
            select(
                func.count(),
                func.coalesce(func.sum(case((m.outcome != "ok", 1), else_=0)), 0),
                func.coalesce(func.sum(m.input_tokens), 0),
                func.coalesce(func.sum(m.output_tokens), 0),
                func.coalesce(func.sum(m.cost_micro), 0),
            ).where(m.at_ms >= begin, m.at_ms < end, *own_calls)
        )
    ).one()
    hours = issue_hours.c
    seen = func.sum(hours.count).label("seen")
    top = await conn.execute(
        names.add_columns(c.id, c.severity, c.status, c.title, seen)
        .join(issue_hours, hours.issue_id == c.id)
        .where(hours.hour_ms >= begin, hours.hour_ms < end, *on_host)
        .group_by(c.id)
        .order_by(seen.desc(), c.id.desc())
        .limit(templates)
    )
    return Figures(
        issues=hub,
        verdicts=dict(verdicts),
        calls=int(use[0]),
        failed=int(use[1]),
        input_tokens=int(use[2]),
        output_tokens=int(use[3]),
        cost_micro=int(use[4]),
        templates=[
            Template(
                issue_id=row[4],
                source_id=row[0],
                source_name=row[1],
                stream_id=row[2],
                stream_name=row[3],
                severity=row[5],
                status=row[6],
                title=row[7],
                seen=int(row[8] or 0),
            )
            for row in top
        ],
        streams=ranked[:stream_limit],
    )
