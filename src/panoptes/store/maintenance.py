from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, and_, case, exists, false, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.elements import ColumnElement

from panoptes.db.schema import alert_queue, issues, maintenance_events, maintenance_windows, sources
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.maintenance import (
    GRACE_MS,
    HOST_WIDE,
    ONE_CONTAINER,
    FoundEvent,
    Span,
    clean_fact,
    event_words,
    fit,
)

# The most events a request tells the model of, newest kept: a Docker upgrade that restarts
# fifty containers is one event, but a flapping host could record many, and the request is
# bounded.
MAX_RECENT_EVENTS = 10
# How far back a window may have ended and still be told to the model.
MAINTENANCE_LOOKBACK_MS = 3_600_000


@dataclass(frozen=True)
class EventRef:
    kind: str
    at_ms: int
    source_id: int
    # The source's own name, which is what the owner typed and what Strict hides.
    host: str
    detail: Mapping[str, str]


# The most windows a listing reads, newest kept, so that a flapping host cannot grow a response.
MAX_WINDOWS = 50
# The most events a window lists, the rest counted, so that a flapping host cannot grow it.
MAX_VIEW_EVENTS = 10


@dataclass(frozen=True)
class EventView:
    kind: str
    words: str
    source_id: int
    host: str
    at_ms: int


@dataclass(frozen=True)
class WindowView:
    id: int
    start_ms: int
    end_ms: int
    # Until this it holds alerts back, if nothing settles it first.
    holds_until_ms: int
    settled: bool
    events: Sequence[EventView]
    more_events: int
    began: int
    stopped: int
    still: int
    # The lead event's words, which are the line Today shows for the window.
    words: str


@dataclass(frozen=True)
class SettledWindow:
    id: int
    events: Sequence[EventRef]
    # The issues it links: all of them, those resolved since, those open, and on how many sources.
    began: int
    stopped: int
    still: int
    hosts: int
    # Those whose alert it held back, which is what makes it worth a message.
    would_alert: int
    # Past this and the grace it holds nothing back any more.
    limit_ms: int


def unsettled_windows(now_ms: int) -> Select[tuple[int]]:
    # Bounded by time as well, so that a window nothing ever settles cannot hold alerts and hide
    # issues for good: past its limit and the grace, what it linked is ordinary again.
    return select(maintenance_windows.c.id).where(
        maintenance_windows.c.settled_ms.is_(None),
        now_ms < maintenance_windows.c.limit_ms + GRACE_MS,
    )


def _event_reaches(source_column: Any) -> ColumnElement[bool]:
    # A host-wide event reaches every source; one container's reaches only its own, so that a
    # routine updater cannot hold back alerts on other hosts.
    return or_(
        maintenance_events.c.kind.in_(HOST_WIDE),
        and_(
            maintenance_events.c.kind.in_(ONE_CONTAINER),
            maintenance_events.c.source_id == source_column,
        ),
    )


def _reaches(source_column: Any, window_column: Any) -> ColumnElement[bool]:
    return exists().where(
        maintenance_events.c.window_id == window_column, _event_reaches(source_column)
    )


def _cleaned(facts: Mapping[str, object]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for key, value in facts.items():
        text = clean_fact(value)
        # A value that cleans to nothing is dropped, so that a fact is never stored as empty.
        if text is not None:
            cleaned[key] = text
    return cleaned


async def read_facts(conn: AsyncConnection, source_id: int) -> dict[str, str] | None:
    stored = (await conn.execute(select(sources.c.facts).where(sources.c.id == source_id))).scalar()
    if not isinstance(stored, dict):
        return None
    return {k: v for k, v in stored.items() if isinstance(k, str) and isinstance(v, str)}


async def write_facts(conn: AsyncConnection, source_id: int, facts: Mapping[str, str]) -> None:
    merged = (await read_facts(conn, source_id)) or {}
    merged.update(_cleaned(facts))
    await conn.execute(update(sources).where(sources.c.id == source_id).values(facts=merged))


async def window_ends(conn: AsyncConnection, ids: Collection[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = await conn.execute(
        select(maintenance_windows.c.id, maintenance_windows.c.end_ms).where(
            maintenance_windows.c.id.in_(ids)
        )
    )
    return {r.id: r.end_ms for r in rows}


async def open_spans(conn: AsyncConnection) -> list[Span]:
    rows = await conn.execute(
        select(
            maintenance_windows.c.id,
            maintenance_windows.c.start_ms,
            maintenance_windows.c.end_ms,
            maintenance_windows.c.limit_ms,
        )
        .where(maintenance_windows.c.settled_ms.is_(None))
        .order_by(maintenance_windows.c.id)
    )
    return [Span(r.id, r.start_ms, r.end_ms, r.limit_ms) for r in rows]


async def record_events(
    conn: AsyncConnection,
    source_id: int,
    found: Sequence[FoundEvent],
    *,
    detected_ms: int,
) -> set[int]:
    touched: set[int] = set()
    for event in found:
        # Read again for each event, since the one before may have opened or moved a window.
        span = fit(await open_spans(conn), at_ms=event.at_ms, detected_ms=detected_ms)
        if span.id is None:
            window_id = (
                await conn.execute(
                    insert(maintenance_windows)
                    .values(start_ms=span.start_ms, end_ms=span.end_ms, limit_ms=span.limit_ms)
                    .returning(maintenance_windows.c.id)
                )
            ).scalar_one()
        else:
            window_id = span.id
            await conn.execute(
                update(maintenance_windows)
                .where(maintenance_windows.c.id == window_id)
                .values(start_ms=span.start_ms, end_ms=span.end_ms)
            )
        await conn.execute(
            insert(maintenance_events).values(
                window_id=window_id,
                source_id=source_id,
                stream_id=event.stream_id,
                kind=event.kind,
                at_ms=event.at_ms,
                detected_ms=detected_ms,
                detail=_cleaned(event.detail),
            )
        )
        touched.add(window_id)
    return touched


def _queued() -> ColumnElement[bool]:
    # The flag belongs to the window the issue is linked to, so a new link starts it afresh from
    # whether an alert is waiting now, never from what an earlier window held.
    return issues.c.id.in_(select(alert_queue.c.issue_id))


def explains_first() -> ColumnElement[bool]:
    """Whether a window explains when the issue in hand first began, by the rule `link_window`
    links by. An issue's own link tells only of its latest beginning."""
    i, w = issues.c, maintenance_windows.c
    return and_(
        i.hard_rule == false(),
        # One subquery and not `_reaches` inside another, which would read every issue of the
        # table and not the one in hand: a subquery is tied only to the query right around it.
        exists().where(
            w.start_ms <= i.first_seen_ms,
            w.end_ms >= i.first_seen_ms,
            maintenance_events.c.window_id == w.id,
            _event_reaches(i.source_id),
        ),
    )


async def link_window(conn: AsyncConnection, window_id: int) -> int:
    window = (
        await conn.execute(
            select(maintenance_windows.c.start_ms, maintenance_windows.c.end_ms).where(
                maintenance_windows.c.id == window_id
            )
        )
    ).one_or_none()
    if window is None:
        return 0
    # An issue is judged by its latest beginning, so that a window found late cannot take an
    # issue back from the later one it began again in.
    began = func.max(
        issues.c.first_seen_ms,
        issues.c.episode_started_ms,
        func.coalesce(issues.c.escalated_ms, 0),
    )
    linked = await conn.execute(
        update(issues)
        .where(
            issues.c.hard_rule == false(),
            began >= window.start_ms,
            began <= window.end_ms,
            or_(issues.c.maintenance_id.is_(None), issues.c.maintenance_id != window_id),
            _reaches(issues.c.source_id, window_id),
        )
        # A window explains what it links better than quiet hours do, and tells it once it
        # settles, so the hours hold it no longer.
        .values(
            maintenance_id=window_id,
            maintenance_alert=_queued(),
            quiet_hours_id=None,
            quiet_until_ms=None,
        )
    )
    await conn.execute(
        update(issues)
        .where(
            issues.c.maintenance_id == window_id,
            issues.c.id.in_(select(alert_queue.c.issue_id)),
        )
        .values(maintenance_alert=True)
    )
    return int(linked.rowcount)


async def link_issue(
    conn: AsyncConnection, issue_id: int, source_id: int, at_ms: int, *, hard_rule: bool
) -> int | None:
    if hard_rule:
        return None
    window_id = (
        await conn.execute(
            select(maintenance_windows.c.id)
            .where(
                maintenance_windows.c.settled_ms.is_(None),
                maintenance_windows.c.start_ms <= at_ms,
                maintenance_windows.c.end_ms >= at_ms,
                _reaches(source_id, maintenance_windows.c.id),
            )
            .order_by(maintenance_windows.c.start_ms.desc(), maintenance_windows.c.id.desc())
            .limit(1)
        )
    ).scalar()
    if window_id is None:
        # A beginning outside every window is nobody's fallout, so an earlier link must not go on
        # shortening its wait or labelling its resolve.
        await conn.execute(
            update(issues)
            .where(issues.c.id == issue_id)
            .values(maintenance_id=None, maintenance_alert=False)
        )
        return None
    await conn.execute(
        update(issues)
        .where(
            issues.c.id == issue_id,
            or_(issues.c.maintenance_id.is_(None), issues.c.maintenance_id != window_id),
        )
        .values(maintenance_id=window_id, maintenance_alert=_queued())
    )
    return int(window_id)


async def mark_alert_held(conn: AsyncConnection, issue_id: int, now_ms: int) -> None:
    await conn.execute(
        update(issues)
        .where(issues.c.id == issue_id, issues.c.maintenance_id.in_(unsettled_windows(now_ms)))
        .values(maintenance_alert=True)
    )


async def recent_events(conn: AsyncConnection, *, since_ms: int) -> list[EventRef]:
    rows = await conn.execute(
        select(
            maintenance_events.c.kind,
            maintenance_events.c.at_ms,
            maintenance_events.c.source_id,
            maintenance_events.c.detail,
            sources.c.name.label("source_name"),
        )
        .join(maintenance_windows, maintenance_windows.c.id == maintenance_events.c.window_id)
        .join(sources, sources.c.id == maintenance_events.c.source_id)
        .where(maintenance_windows.c.end_ms >= since_ms)
        .order_by(maintenance_events.c.at_ms.desc(), maintenance_events.c.id.desc())
        .limit(MAX_RECENT_EVENTS)
    )
    found = [
        EventRef(
            r.kind,
            r.at_ms,
            r.source_id,
            r.source_name,
            {k: v for k, v in (r.detail or {}).items() if isinstance(v, str)},
        )
        for r in rows
    ]
    found.reverse()
    return found


async def due_windows(conn: AsyncConnection, now_ms: int) -> list[int]:
    # Past its limit and grace a window no longer holds anything, but it is still settled, so
    # that its counts are told and it ages off like any other.
    rows = await conn.execute(
        select(maintenance_windows.c.id)
        .where(
            maintenance_windows.c.settled_ms.is_(None),
            maintenance_windows.c.end_ms + GRACE_MS <= now_ms,
        )
        .order_by(maintenance_windows.c.id)
    )
    return [r.id for r in rows]


async def _events_of(
    conn: AsyncConnection, window_ids: Collection[int]
) -> dict[int, list[EventRef]]:
    rows = await conn.execute(
        select(
            maintenance_events.c.window_id,
            maintenance_events.c.kind,
            maintenance_events.c.at_ms,
            maintenance_events.c.source_id,
            maintenance_events.c.detail,
            sources.c.name.label("source_name"),
        )
        .join(sources, sources.c.id == maintenance_events.c.source_id)
        .where(maintenance_events.c.window_id.in_(window_ids))
        .order_by(maintenance_events.c.at_ms, maintenance_events.c.id)
    )
    found: dict[int, list[EventRef]] = {}
    for r in rows:
        found.setdefault(r.window_id, []).append(
            EventRef(
                r.kind,
                r.at_ms,
                r.source_id,
                r.source_name,
                {k: v for k, v in (r.detail or {}).items() if isinstance(v, str)},
            )
        )
    return found


def _count_columns() -> tuple[Any, ...]:
    # The one counting rule, which the settled message and the listing both use, so that the two
    # never tell different sums.
    resolved = issues.c.status == Status.RESOLVED
    return (
        func.count(),
        func.coalesce(func.sum(case((resolved, 1), else_=0)), 0),
        func.count(func.distinct(issues.c.source_id)),
        func.coalesce(func.sum(case((issues.c.maintenance_alert, 1), else_=0)), 0),
    )


async def settle_counts(conn: AsyncConnection, window_id: int) -> SettledWindow:
    limit_ms = (
        await conn.execute(
            select(maintenance_windows.c.limit_ms).where(maintenance_windows.c.id == window_id)
        )
    ).scalar_one()
    counts = (
        await conn.execute(select(*_count_columns()).where(issues.c.maintenance_id == window_id))
    ).one()
    began, stopped, hosts, would_alert = (int(value) for value in counts)
    return SettledWindow(
        id=window_id,
        events=tuple((await _events_of(conn, [window_id])).get(window_id, [])),
        began=began,
        stopped=stopped,
        still=began - stopped,
        hosts=hosts,
        would_alert=would_alert,
        limit_ms=int(limit_ms),
    )


async def mark_settled(
    conn: AsyncConnection, window_id: int, now_ms: int, notification_id: int | None
) -> None:
    await conn.execute(
        update(maintenance_windows)
        .where(maintenance_windows.c.id == window_id)
        .values(settled_ms=now_ms, notification_id=notification_id)
    )
    # A settled window holds nothing back any more, so its flags must not count again later.
    await conn.execute(
        update(issues).where(issues.c.maintenance_id == window_id).values(maintenance_alert=False)
    )


def _lead(events: Sequence[EventRef]) -> EventRef:
    # A host-wide event explains the window better than one container's restart.
    return next((e for e in events if e.kind in HOST_WIDE), events[0])


async def window_words(conn: AsyncConnection, window_ids: Collection[int]) -> dict[int, str]:
    """Each window's lead event in words, as its line says it; a window whose sources are gone
    has none."""
    return {
        window_id: event_words(lead.kind, lead.detail, lead.host)
        for window_id, events in (await _events_of(conn, window_ids)).items()
        for lead in (_lead(events),)
    }


async def read_windows(conn: AsyncConnection, *, now_ms: int, hours: int) -> list[WindowView]:
    w = maintenance_windows.c
    rows = (
        await conn.execute(
            select(w.id, w.start_ms, w.end_ms, w.settled_ms)
            .where(
                w.end_ms >= now_ms - hours * 3_600_000,
                w.start_ms <= now_ms,
                # A window that linked no issue explains nothing, so it is no line of its own; the
                # lanes still mark its hour from its events.
                exists().where(issues.c.maintenance_id == w.id),
            )
            .order_by(w.start_ms.desc(), w.id.desc())
            .limit(MAX_WINDOWS)
        )
    ).all()
    return await window_views(conn, rows)


async def window_views(conn: AsyncConnection, rows: Sequence[Any]) -> list[WindowView]:
    """Each of the windows `rows` name (`id`, `start_ms`, `end_ms`, `settled_ms`) as it is shown,
    in their order; a window whose sources are gone explains nothing and is left out."""
    ids = [row.id for row in rows]
    # Three queries whatever the number of windows: Today reads this on every poll.
    counted = {
        r.maintenance_id: tuple(int(v) for v in r[1:3])
        for r in await conn.execute(
            select(issues.c.maintenance_id, *_count_columns())
            .where(issues.c.maintenance_id.in_(ids))
            .group_by(issues.c.maintenance_id)
        )
    }
    events_by_window = await _events_of(conn, ids)
    found: list[WindowView] = []
    for row in rows:
        all_events = events_by_window.get(row.id, [])
        # A window whose sources are gone explains nothing.
        if not all_events:
            continue
        began, stopped = counted.get(row.id, (0, 0))
        lead = _lead(all_events)
        shown = all_events[:MAX_VIEW_EVENTS]
        found.append(
            WindowView(
                id=row.id,
                start_ms=row.start_ms,
                end_ms=row.end_ms,
                holds_until_ms=row.end_ms + GRACE_MS,
                settled=row.settled_ms is not None,
                events=[
                    EventView(
                        e.kind, event_words(e.kind, e.detail, e.host), e.source_id, e.host, e.at_ms
                    )
                    for e in shown
                ],
                more_events=len(all_events) - len(shown),
                began=began,
                stopped=stopped,
                still=began - stopped,
                words=event_words(lead.kind, lead.detail, lead.host),
            )
        )
    return found
