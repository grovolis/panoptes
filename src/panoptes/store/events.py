"""Everything that happened to what Panoptes watches, newest first, a page at a time: what the
timeline lists. Today's kinds of change, read by `store/changes.py` with the owner's own resolves
told and a stop placed at the issue's last line, and the alerts sent, the windows of maintenance
and the spikes. Each row holds what the page words it from, never a sentence. Nothing here reads a
source, and "now" is the caller's."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import exists, func, not_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    channels,
    deliveries,
    issue_events,
    issues,
    maintenance_events,
    maintenance_windows,
    notification_issues,
    notifications,
    sources,
    spikes,
    story_members,
    streams,
)
from panoptes.pipeline.maintenance import HOST_WIDE
from panoptes.store.changes import KINDS, Change, Scope, _issue_columns, read_scope
from panoptes.store.maintenance import window_views
from panoptes.store.views import Ref, _need_reason, _summary_line

EVENT_KINDS = (*KINDS, "alert_sent", "maintenance", "spike")
# What the timeline's choice of kind keeps: a silent service is told as the service's.
ISSUE_KINDS = ("issue_new", "issue_worse", "issue_returned", "issue_stopped", "issue_resolved")
GROUPS: dict[str, tuple[str, ...]] = {
    "issues": ISSUE_KINDS,
    "changes": tuple(k for k in EVENT_KINDS if k not in ISSUE_KINDS and k != "alert_sent"),
    "alerts": ("alert_sent",),
}
PAGE = 50
MAX_PAGE = 100
# The kinds whose row is an issue's, and which last until the issue is next resolved.
_OF_ISSUES = (*ISSUE_KINDS, "service_silent")
_LASTING = ("issue_new", "issue_returned", "service_silent")
# Who resolved an issue, where it was not the hub by itself.
_RESOLVERS = ("owner", "assistant")


@dataclass(frozen=True)
class IssueFacts:
    id: int
    # An issue's title, from a log line, the model's name for its problem and its summary: shown
    # as text.
    title: str
    topic: str | None
    # The Issues page's group it is in now, None once resolved, and why it needs the owner.
    bucket: str | None
    reason: str | None
    summary: str | None
    last_seen_ms: int
    resolved_ms: int | None
    # `owner` or `assistant` on a resolve one of them made; None for the hub's own.
    resolved_by: str | None
    count: int
    story_id: int | None


def _pending(issue_id: int) -> IssueFacts:
    """An issue's place in a row until the page's issues are read together."""
    return IssueFacts(issue_id, "", None, None, None, None, 0, None, None, 0, None)


@dataclass(frozen=True)
class ServiceFacts:
    image: str | None
    from_: str | None
    to: str | None


@dataclass(frozen=True)
class HostFacts:
    # The host's issue for being out of reach, and for one back, when it went.
    issue_id: int | None
    since_ms: int | None


@dataclass(frozen=True)
class WindowEvent:
    kind: str
    words: str
    host: Ref
    at_ms: int


@dataclass(frozen=True)
class WindowFacts:
    id: int
    words: str
    began: int
    stopped: int
    still: int
    events: Sequence[WindowEvent]
    more_events: int


@dataclass(frozen=True)
class AlertFacts:
    id: int
    # Its first delivery, None while none has gone, and the channels it went by.
    sent_ms: int | None
    channels: Sequence[str]
    # The other issues it concerned, besides the one it is listed by.
    more: int


@dataclass(frozen=True)
class SpikeFacts:
    lines: int
    usual: int
    times_usual: int


@dataclass(frozen=True)
class Event:
    kind: str
    at_ms: int
    # When what began here ended, where it lasted and has.
    until_ms: int | None
    source: Ref
    stream: Ref | None
    issue: IssueFacts | None = None
    service: ServiceFacts | None = None
    host: HostFacts | None = None
    window: WindowFacts | None = None
    alert: AlertFacts | None = None
    spike: SpikeFacts | None = None
    # The row it was read from, which orders the events of one millisecond as each reader does.
    row_id: int = field(default=0, repr=False, compare=False)


@dataclass(frozen=True)
class Cursor:
    """Where a page ended: its last row's time, and how many rows of that millisecond were
    given, since rows from several tables share no id to name the last by."""

    at_ms: int
    given: int


@dataclass(frozen=True)
class Page:
    events: list[Event]
    next: Cursor | None


@dataclass(frozen=True)
class _Read:
    """What every reader reads: the events of `kinds` after `since_ms` up to `until_ms`, the
    newest `limit` of each kind, of one host or service when asked."""

    since_ms: int
    until_ms: int
    limit: int
    source_id: int | None
    stream_id: int | None
    kinds: Collection[str]

    def mine(self, source: Any, stream: Any) -> list[Any]:
        return [
            *([] if self.source_id is None else [source == self.source_id]),
            *([] if self.stream_id is None else [stream == self.stream_id]),
        ]


def _key(event: Event | Change) -> tuple[int, int, int]:
    return (-event.at_ms, EVENT_KINDS.index(event.kind), -event.row_id)


async def _alerts(conn: AsyncConnection, read: _Read) -> list[Event]:
    """One row an alert, listed by the first issue it was sent for on a host still watched; an
    alert with none left there is no row."""
    if "alert_sent" not in read.kinds:
        return []
    n, ni, i = notifications.c, notification_issues.c, issues.c
    watched = (
        select(ni.issue_id)
        .join(issues, i.id == ni.issue_id)
        .join(sources, sources.c.id == i.source_id)
        .where(ni.notification_id == n.id, sources.c.enabled, *read.mine(i.source_id, i.stream_id))
        .exists()
    )
    rows = (
        await conn.execute(
            select(n.id, n.created_ms)
            .where(
                n.kind == "alert",
                n.created_ms > read.since_ms,
                n.created_ms <= read.until_ms,
                watched,
            )
            .order_by(n.created_ms.desc(), n.id.desc())
            .limit(read.limit)
        )
    ).all()
    ids = [row.id for row in rows]
    if not ids:
        return []
    concerned: dict[int, list[Any]] = {}
    for issue in await conn.execute(
        select(
            ni.notification_id,
            i.id,
            i.source_id,
            sources.c.name.label("source_name"),
            i.stream_id,
            streams.c.name.label("stream_name"),
        )
        .select_from(
            notification_issues.join(issues, i.id == ni.issue_id)
            .join(sources, sources.c.id == i.source_id)
            .outerjoin(streams, streams.c.id == i.stream_id)
        )
        .where(ni.notification_id.in_(ids), sources.c.enabled)
        # What the alert was sent for first, then what it covered.
        .order_by(ni.notification_id, ni.role.desc(), i.id)
    ):
        concerned.setdefault(issue.notification_id, []).append(issue)
    d = deliveries.c
    sent = {
        r.notification_id: r.sent_ms
        for r in await conn.execute(
            select(d.notification_id, func.min(d.sent_ms).label("sent_ms"))
            .where(d.notification_id.in_(ids), d.status == "sent")
            .group_by(d.notification_id)
        )
    }
    by: dict[int, list[str]] = {}
    for r in await conn.execute(
        select(d.notification_id, channels.c.name)
        .distinct()
        .join(channels, channels.c.id == d.channel_id)
        .where(d.notification_id.in_(ids), d.status == "sent")
        .order_by(d.notification_id, channels.c.name)
    ):
        by.setdefault(r.notification_id, []).append(r.name)
    found = []
    for row in rows:
        theirs = concerned.get(row.id, [])
        lead = next(
            (
                r
                for r in theirs
                if read.source_id in (None, r.source_id) and read.stream_id in (None, r.stream_id)
            ),
            None,
        )
        if lead is None:
            continue
        found.append(
            Event(
                kind="alert_sent",
                at_ms=row.created_ms,
                until_ms=None,
                source=Ref(lead.source_id, lead.source_name),
                stream=None if lead.stream_id is None else Ref(lead.stream_id, lead.stream_name),
                issue=_pending(lead.id),
                alert=AlertFacts(row.id, sent.get(row.id), by.get(row.id, []), len(theirs) - 1),
                row_id=row.id,
            )
        )
    return found


async def _windows(conn: AsyncConnection, read: _Read, now_ms: int) -> list[Event]:
    """One row a window of maintenance that explained an issue, at its start: the issues it
    explained are told by its counts, not row by row."""
    if "maintenance" not in read.kinds:
        return []
    w, me = maintenance_windows.c, maintenance_events.c
    rows = (
        await conn.execute(
            select(w.id, w.start_ms, w.end_ms, w.settled_ms)
            .where(
                w.start_ms > read.since_ms,
                w.start_ms <= read.until_ms,
                exists().where(issues.c.maintenance_id == w.id),
                select(me.id)
                .join(sources, sources.c.id == me.source_id)
                .where(me.window_id == w.id, *read.mine(me.source_id, me.stream_id))
                .exists(),
            )
            .order_by(w.start_ms.desc(), w.id.desc())
            .limit(read.limit)
        )
    ).all()
    ends = {row.id: row for row in rows}
    found = []
    for view in await window_views(conn, rows):
        # The event that explains the window best, as its words are, and of the host asked for.
        theirs = [e for e in view.events if read.source_id in (None, e.source_id)] or view.events
        lead = next((e for e in theirs if e.kind in HOST_WIDE), theirs[0])
        row = ends[view.id]
        ended = row.settled_ms is not None or row.end_ms <= now_ms
        found.append(
            Event(
                kind="maintenance",
                at_ms=view.start_ms,
                until_ms=view.end_ms if ended else None,
                source=Ref(lead.source_id, lead.host),
                stream=None,
                window=WindowFacts(
                    id=view.id,
                    words=view.words,
                    began=view.began,
                    stopped=view.stopped,
                    still=view.still,
                    events=[
                        WindowEvent(e.kind, e.words, Ref(e.source_id, e.host), e.at_ms)
                        for e in view.events
                    ],
                    more_events=view.more_events,
                ),
                row_id=view.id,
            )
        )
    return found


async def _spikes(conn: AsyncConnection, read: _Read) -> list[Event]:
    """A stream logging far more than usual, at the hour it was first found in; its numbers only,
    since its examples are lines from a log."""
    if "spike" not in read.kinds:
        return []
    sp, st = spikes.c, streams.c
    rows = await conn.execute(
        select(
            sp.id,
            sp.start_ms,
            sp.end_ms,
            sp.lines,
            sp.usual,
            sp.times_usual,
            st.id.label("stream_id"),
            st.name.label("stream_name"),
            sources.c.id.label("source_id"),
            sources.c.name.label("source_name"),
        )
        .join(streams, st.id == sp.stream_id)
        .join(sources, sources.c.id == st.source_id)
        .where(
            sources.c.enabled,
            not_(st.ignored),
            sp.start_ms > read.since_ms,
            sp.start_ms <= read.until_ms,
            *read.mine(st.source_id, st.id),
        )
        .order_by(sp.start_ms.desc(), sp.id.desc())
        .limit(read.limit)
    )
    return [
        Event(
            kind="spike",
            at_ms=row.start_ms,
            until_ms=row.end_ms,
            source=Ref(row.source_id, row.source_name),
            stream=Ref(row.stream_id, row.stream_name),
            spike=SpikeFacts(row.lines, row.usual, row.times_usual),
            row_id=row.id,
        )
        for row in rows
    ]


async def _issue_facts(
    conn: AsyncConnection, issue_ids: Collection[int], now_ms: int
) -> tuple[dict[int, IssueFacts], dict[int, list[tuple[int, str | None]]]]:
    """What the page says of each issue, and each one's resolves in order, with who made them."""
    if not issue_ids:
        return {}, {}
    c, m = issues.c, story_members.c
    story = (
        select(func.max(m.story_id))
        .where(m.issue_id == c.id, m.onset_ms == c.onset_ms)
        .scalar_subquery()
    )
    rows = await conn.execute(
        select(
            *_issue_columns(now_ms),
            c.last_seen_ms,
            c.resolved_ms,
            c.count.label("seen"),
            func.json_extract(c.verdict, "$.summary").label("summary"),
            story.label("story_id"),
        )
        .select_from(issues)
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(c.id.in_(list(issue_ids)))
    )
    e = issue_events.c
    resolves: dict[int, list[tuple[int, str | None]]] = {}
    for r in await conn.execute(
        select(e.issue_id, e.at_ms, func.json_extract(e.detail, "$.by").label("by"))
        .where(e.issue_id.in_(list(issue_ids)), e.type == "resolved")
        .order_by(e.issue_id, e.at_ms, e.id)
    ):
        resolves.setdefault(r.issue_id, []).append((r.at_ms, r.by if r.by in _RESOLVERS else None))
    facts = {}
    for row in rows:
        needs = row.bucket == "needs" and row.rank is not None
        facts[row.id] = IssueFacts(
            id=row.id,
            title=row.title,
            topic=row.topic or None,
            bucket=row.bucket,
            reason=_need_reason(row) if needs else None,
            summary=_summary_line(row.summary),
            last_seen_ms=row.last_seen_ms,
            resolved_ms=row.resolved_ms,
            resolved_by=None,
            count=row.seen,
            story_id=row.story_id,
        )
    return facts, resolves


def _from_change(change: Change) -> Event:
    # A silent service is told by its issue.
    service = change.kind in ("service_new", "service_gone", "service_updated")
    host = change.kind.startswith("host_")
    return Event(
        kind=change.kind,
        at_ms=change.at_ms,
        until_ms=None,
        source=change.source,
        stream=change.stream,
        service=ServiceFacts(change.image, change.from_, change.to) if service else None,
        host=HostFacts(change.issue_id, change.since_ms) if host else None,
        issue=(
            _pending(change.issue_id)
            if change.kind in _OF_ISSUES and change.issue_id is not None
            else None
        ),
        row_id=change.row_id,
    )


def _told(
    event: Event,
    facts: dict[int, IssueFacts],
    resolves: dict[int, list[tuple[int, str | None]]],
) -> Event | None:
    """The event with its issue's facts, or None for an issue gone since the page was read."""
    if event.issue is None:
        return event
    found = facts.get(event.issue.id)
    if found is None:
        return None
    theirs = resolves.get(found.id, [])
    until = event.until_ms
    if event.kind in _LASTING:
        until = next((at for at, _ in theirs if at > event.at_ms), None)
    if event.kind == "issue_resolved":
        by = next((who for at, who in theirs if at == event.at_ms), None)
        found = replace(found, resolved_by=by)
    return replace(event, issue=found, until_ms=until)


async def read_events(
    conn: AsyncConnection,
    *,
    since_ms: int,
    now_ms: int,
    cursor: Cursor | None = None,
    limit: int = PAGE,
    source_id: int | None = None,
    stream_id: int | None = None,
    kinds: Collection[str] = EVENT_KINDS,
) -> Page:
    """A page of what happened after `since_ms`, newest first: `limit` rows from `cursor` on, or
    from now, and where the next page starts while there is one."""
    until_ms = now_ms if cursor is None else min(cursor.at_ms, now_ms)
    given = 0 if cursor is None else cursor.given
    # Each reader reads, in the order the merge sorts in, as many of its own as the page could
    # take after those already given, and one more to tell that there is more.
    read = _Read(since_ms, until_ms, given + limit + 1, source_id, stream_id, kinds)
    scope = Scope(
        since_ms,
        until_ms,
        read.limit,
        source_id,
        stream_id,
        kinds=[k for k in kinds if k in KINDS],
        owner_resolves=True,
        stop_at_last_line=True,
    )
    found: list[Event] = [_from_change(c) for c in await read_scope(conn, scope, now_ms=now_ms)]
    found += await _alerts(conn, read)
    found += await _windows(conn, read, now_ms)
    found += await _spikes(conn, read)
    found.sort(key=_key)
    page = found[given : given + limit]
    after = None
    if len(found) > given + limit and page:
        last = page[-1].at_ms
        same = sum(1 for e in page if e.at_ms == last)
        after = Cursor(last, same + (given if last == until_ms else 0))
    facts, resolves = await _issue_facts(
        conn, {e.issue.id for e in page if e.issue is not None}, now_ms
    )
    told = [t for e in page if (t := _told(e, facts, resolves)) is not None]
    return Page(told, after)


def kinds_of(group: str | None) -> tuple[str, ...]:
    return EVENT_KINDS if group is None else GROUPS[group]
