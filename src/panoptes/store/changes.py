"""What changed since a time, for Today's list since the owner last looked: what became of the
issues, of the services and of the hosts, newest first. Each row holds what the page words it
from, never a sentence. Nothing here reads a source, and "now" is the caller's."""

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, outages, sources, stream_changes, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.buckets import STOPPED_MS, bucket_case
from panoptes.store.needs import SILENT_KEY, UNREACHABLE_KEY, rank
from panoptes.store.views import Ref, _need_reason, _said

KINDS = (
    "issue_new",
    "issue_worse",
    "issue_returned",
    "issue_stopped",
    "issue_resolved",
    "service_new",
    "service_gone",
    "service_updated",
    "service_silent",
    "host_unreachable",
    "host_back",
)
# A page: the newest, with whether there were more.
MAX_CHANGES = 50
# How far back a read may ask, a day past the week the hub's longest views of a host cover.
MAX_BACK_MS = 8 * 86_400_000

_RESOLVED = str(Status.RESOLVED)
_ISSUE_KINDS = {
    "created": "issue_new",
    "escalated": "issue_worse",
    "returned": "issue_returned",
    "resolved": "issue_resolved",
}
# A container's new image, or another stream's new version; one made again as it was, a log
# read again and a pin are not changes to what runs.
_UPDATES = ("image_changed", "updated")


@dataclass(frozen=True)
class Change:
    kind: str
    at_ms: int
    source: Ref
    stream: Ref | None = None
    issue_id: int | None = None
    # An issue's title, from a log line, and the model's name for its problem: shown as text.
    title: str | None = None
    topic: str | None = None
    # The group of the Issues page the issue is in now, None once resolved, and why it needs the
    # owner while it does.
    bucket: str | None = None
    reason: str | None = None
    # A service's image, as its source names it, and the versions an update moved between.
    image: str | None = None
    from_: str | None = None
    to: str | None = None
    # For a host that is back, when it went out of reach.
    since_ms: int | None = None
    # The row it was read from, in its own table, which orders the changes of one millisecond.
    row_id: int = field(default=0, repr=False, compare=False)


@dataclass(frozen=True)
class Scope:
    """What a reader reads: the changes after `since_ms` up to `until_ms`, the newest `limit` of
    each kind it reads, of one host or service when asked. Today's list keeps the defaults; the
    timeline tells the owner's own resolves too and places a stop at the issue's last line."""

    since_ms: int
    until_ms: int
    limit: int = MAX_CHANGES + 1
    source_id: int | None = None
    stream_id: int | None = None
    kinds: Collection[str] = KINDS
    owner_resolves: bool = False
    stop_at_last_line: bool = False

    def reads(self, *kinds: str) -> bool:
        return any(kind in self.kinds for kind in kinds)


def _order_of(kind: Any) -> Any:
    """A kind's place in `KINDS`, so that a query that reads several orders them as the merge
    does."""
    return case({k: i for i, k in enumerate(KINDS)}, value=kind)


def _own_bucket(now_ms: int) -> Any:
    return case((issues.c.status == _RESOLVED, None), else_=bucket_case(now_ms))


def _told(now_ms: int) -> list[Any]:
    """The issues whose changes are told, over `issues` joined to `sources` and outer-joined to
    `streams`: not set aside and not explained by a window of maintenance, as Today leaves them
    out. A host's own issue for being out of
    reach is told by the host's row."""
    c = issues.c
    # A resolved issue keeps no group, so what set it aside is asked of it directly.
    aside = or_(
        func.coalesce(c.severity, "") == "ignore",
        func.coalesce(c.pin, streams.c.pin, "") == "ignore",
        and_(c.status != _RESOLVED, bucket_case(now_ms) == "aside"),
    )
    return [
        sources.c.enabled,
        not_(aside),
        c.maintenance_id.is_(None),
        not_(and_(c.kind == "observation", c.key == UNREACHABLE_KEY, c.stream_id.is_(None))),
    ]


def _issue_columns(now_ms: int) -> list[Any]:
    c = issues.c
    return [
        c.id,
        c.title,
        c.topic,
        c.status,
        _own_bucket(now_ms).label("bucket"),
        rank().label("rank"),
        c.source_id,
        sources.c.name.label("source_name"),
        c.stream_id,
        streams.c.name.label("stream_name"),
    ]


def _issue_change(kind: str, at_ms: int, row: Any, row_id: int) -> Change:
    needs = row.bucket == "needs" and row.rank is not None
    return Change(
        kind=kind,
        at_ms=at_ms,
        source=Ref(row.source_id, row.source_name),
        stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
        issue_id=row.id,
        title=row.title,
        topic=row.topic or None,
        bucket=row.bucket,
        reason=_need_reason(row) if needs else None,
        row_id=row_id,
    )


def _of(scope: Scope, source: Any, stream: Any) -> list[Any]:
    """The rows of the host or service the scope asks for."""
    return [
        *([] if scope.source_id is None else [source == scope.source_id]),
        *([] if scope.stream_id is None else [stream == scope.stream_id]),
    ]


async def _issue_events(conn: AsyncConnection, scope: Scope, now_ms: int) -> list[Change]:
    """An issue that began, got worse, came back or was resolved, from its history; what the
    owner resolved is theirs and no news to them, unless the scope asks for it. A service gone
    silent is an issue too, told as the service's."""
    if not scope.reads(*_ISSUE_KINDS.values(), "service_silent"):
        return []
    c, e = issues.c, issue_events.c
    silent = and_(c.kind == "observation", c.key == SILENT_KEY, e.type.in_(("created", "returned")))
    kind = case((silent, "service_silent"), else_=case(_ISSUE_KINDS, value=e.type))
    theirs = or_(
        e.type != "resolved",
        func.coalesce(func.json_extract(e.detail, "$.by"), "") != "owner",
    )
    rows = await conn.execute(
        select(e.id.label("event_id"), e.at_ms, kind.label("change"), *_issue_columns(now_ms))
        .select_from(issue_events)
        .join(issues, c.id == e.issue_id)
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(
            e.at_ms > scope.since_ms,
            e.at_ms <= scope.until_ms,
            e.type.in_(list(_ISSUE_KINDS)),
            kind.in_(list(scope.kinds)),
            *([] if scope.owner_resolves else [theirs]),
            *_told(now_ms),
            *_of(scope, c.source_id, c.stream_id),
        )
        .order_by(e.at_ms.desc(), _order_of(kind), e.id.desc())
        .limit(scope.limit)
    )
    return [_issue_change(row.change, row.at_ms, row, row.event_id) for row in rows]


async def _stopped(conn: AsyncConnection, scope: Scope, now_ms: int) -> list[Change]:
    """An open issue that went quiet since: nothing records it, so it is when it had not been
    seen for as long as Gone quiet takes, or for the timeline, which tells it only once it has,
    when it was last seen."""
    if not scope.reads("issue_stopped"):
        return []
    c = issues.c
    at_ms = c.last_seen_ms if scope.stop_at_last_line else c.last_seen_ms + STOPPED_MS
    rows = await conn.execute(
        select(at_ms.label("at_ms"), *_issue_columns(now_ms))
        .select_from(issues)
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(
            c.status != _RESOLVED,
            bucket_case(now_ms) == "stopped",
            at_ms > scope.since_ms,
            at_ms <= scope.until_ms,
            *_told(now_ms),
            *_of(scope, c.source_id, c.stream_id),
        )
        .order_by(at_ms.desc(), c.id.desc())
        .limit(scope.limit)
    )
    return [_issue_change("issue_stopped", row.at_ms, row, row.id) for row in rows]


def _service(kind: str, at_ms: int, row: Any, row_id: int | None = None, **more: Any) -> Change:
    return Change(
        kind=kind,
        at_ms=at_ms,
        source=Ref(row.source_id, row.source_name),
        stream=Ref(row.id, row.name),
        row_id=row.id if row_id is None else row_id,
        **({"image": row.image} | more),
    )


def _stream_query(*columns: Any) -> Any:
    s = streams.c
    return (
        select(s.id, s.name, s.image, s.source_id, sources.c.name.label("source_name"), *columns)
        .select_from(streams)
        .join(sources, sources.c.id == s.source_id)
        # A service the owner has opted out of watching is no news either way.
        .where(sources.c.enabled, not_(s.ignored))
    )


async def _services(conn: AsyncConnection, scope: Scope) -> list[Change]:
    s, ch = streams.c, stream_changes.c
    since_ms, until_ms = scope.since_ms, scope.until_ms
    mine = _of(scope, s.source_id, s.id)
    other = streams.alias("listed")
    # The services a host was first listed with are the host being added, not news of theirs.
    first_listing = (
        select(func.min(other.c.first_seen_ms))
        .where(other.c.source_id == s.source_id)
        .scalar_subquery()
    )
    found: list[Change] = []
    if scope.reads("service_new"):
        new = await conn.execute(
            _stream_query(s.first_seen_ms)
            .where(
                s.first_seen_ms > since_ms,
                s.first_seen_ms <= until_ms,
                s.first_seen_ms > first_listing,
                *mine,
            )
            .order_by(s.first_seen_ms.desc(), s.id.desc())
            .limit(scope.limit)
        )
        found += [_service("service_new", row.first_seen_ms, row) for row in new]
    # Gone at some time after it was last listed, which is the latest the hub knows it was there.
    if scope.reads("service_gone"):
        gone = await conn.execute(
            _stream_query(s.last_listed_ms)
            .where(s.gone, s.last_listed_ms > since_ms, s.last_listed_ms <= until_ms, *mine)
            .order_by(s.last_listed_ms.desc(), s.id.desc())
            .limit(scope.limit)
        )
        found += [_service("service_gone", row.last_listed_ms, row) for row in gone]
    if not scope.reads("service_updated"):
        return found
    updated = await conn.execute(
        _stream_query(ch.id.label("change_id"), ch.at_ms, ch.kind, ch.detail)
        .join(stream_changes, ch.stream_id == s.id)
        .where(ch.kind.in_(_UPDATES), ch.at_ms > since_ms, ch.at_ms <= until_ms, *mine)
        .order_by(ch.at_ms.desc(), ch.id.desc())
        .limit(scope.limit)
    )
    for row in updated:
        versions = row.kind == "updated"
        found.append(
            _service(
                "service_updated",
                row.at_ms,
                row,
                row.change_id,
                image=_said(row.detail, "image") or row.image,
                from_=_said(row.detail, "from") if versions else None,
                to=_said(row.detail, "to") if versions else None,
            )
        )
    return found


def _raised() -> Any:
    """The host's issue for being out of reach, for a query over `outages`; the timeline's
    lanes read outages with it too, so that the two never name different issues."""
    c = issues.c
    return (
        select(func.max(c.id))
        .where(
            c.source_id == outages.c.source_id,
            c.kind == "observation",
            c.key == UNREACHABLE_KEY,
            c.stream_id.is_(None),
        )
        .scalar_subquery()
    )


async def _hosts(conn: AsyncConnection, scope: Scope) -> list[Change]:
    """A host that went out of reach and one that came back, from the periods the passes keep,
    with the host's issue for it where one was raised. A service's own changes hold none."""
    if scope.stream_id is not None:
        return []
    o = outages.c
    raised = _raised()
    mine = [] if scope.source_id is None else [o.source_id == scope.source_id]
    found: list[Change] = []
    for kind, at in (("host_unreachable", o.start_ms), ("host_back", o.end_ms)):
        if not scope.reads(kind):
            continue
        rows = await conn.execute(
            select(
                o.id,
                o.source_id,
                sources.c.name,
                o.start_ms,
                at.label("at_ms"),
                raised.label("issue_id"),
            )
            .join(sources, sources.c.id == o.source_id)
            .where(sources.c.enabled, at > scope.since_ms, at <= scope.until_ms, *mine)
            .order_by(at.desc(), o.id.desc())
            .limit(scope.limit)
        )
        for row in rows:
            source = Ref(row.source_id, row.name)
            if kind == "host_unreachable":
                found.append(Change(kind, row.at_ms, source, issue_id=row.issue_id, row_id=row.id))
            else:
                found.append(Change(kind, row.at_ms, source, since_ms=row.start_ms, row_id=row.id))
    return found


async def read_scope(conn: AsyncConnection, scope: Scope, *, now_ms: int) -> list[Change]:
    """Every change of the scope's kinds, each kind's newest `scope.limit`, in no order."""
    return [
        *await _issue_events(conn, scope, now_ms),
        *await _stopped(conn, scope, now_ms),
        *await _services(conn, scope),
        *await _hosts(conn, scope),
    ]


async def read_changes(
    conn: AsyncConnection, *, since_ms: int, now_ms: int
) -> tuple[list[Change], bool]:
    """What changed after `since_ms`, up to `now_ms`, the newest first and at most `MAX_CHANGES`,
    and whether there was more."""
    found = await read_scope(conn, Scope(since_ms, now_ms), now_ms=now_ms)
    # Each kind was read newest first past a page, so the newest page of them all is among them.
    found.sort(
        key=lambda change: (
            -change.at_ms,
            KINDS.index(change.kind),
            change.source.id,
            0 if change.stream is None else change.stream.id,
            change.issue_id or 0,
        )
    )
    return found[:MAX_CHANGES], len(found) > MAX_CHANGES
