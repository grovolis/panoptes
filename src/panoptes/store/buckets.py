"""The group each open issue is shown under on the Issues page: what needs the owner, what is
still happening, what can wait, what has stopped and what is set aside, worked out in SQL so that
every count and every page is the hub's."""

import base64
import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Subquery, and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.elements import ColumnElement

from panoptes.db.schema import issues, sources, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.folds import FOLD_WORDS
from panoptes.store.needs import _NEW_RANK, UNREACHABLE_KEY, needs_filter, rank

LIVE_MS = 3_600_000
STOPPED_MS = 43_200_000
BUCKETS = ("needs", "live", "wait", "stopped", "aside")

_RESOLVED = str(Status.RESOLVED)
ACTIVITY = ("live", "wait", "stopped")
# Defined here rather than in `views.py`, which imports this module.
HOSTS_PREFIX = "hosts:"


def bucket_case(now_ms: int) -> ColumnElement[str]:
    """The rule table, first match wins, over `issues` joined to `sources` and outer-joined to
    `streams`."""
    c = issues.c
    return case(
        # Exactly the dashboard's needs, so that the two counts agree.
        (and_(*needs_filter(now_ms), rank().is_not(None)), "needs"),
        # The dashboard counts a host that is down by its source; the list shows it by the
        # observation that stands for it.
        (
            and_(
                c.kind == "observation",
                c.key == UNREACHABLE_KEY,
                c.stream_id.is_(None),
                sources.c.unreachable_since_ms.is_not(None),
                sources.c.enabled,
            ),
            "needs",
        ),
        (
            or_(
                c.severity == "ignore",
                func.coalesce(c.pin, streams.c.pin, "") == "ignore",
                c.muted_until_ms > now_ms,
                not_(sources.c.enabled),
            ),
            "aside",
        ),
        (c.last_seen_ms >= now_ms - LIVE_MS, "live"),
        (c.last_seen_ms < now_ms - STOPPED_MS, "stopped"),
        else_="wait",
    )


def _check_key() -> ColumnElement[str | None]:
    """The SQL twin of `folds.fold_key` for an open issue: `<source_id>:<check>:<status>`."""
    c = issues.c
    rest = func.substr(c.key, 5)
    check = func.substr(rest, 1, func.instr(rest, ":") - 1)
    return case(
        (
            and_(
                c.stream_id.is_(None),
                c.kind == "observation",
                c.key.startswith("obs:"),
                func.instr(rest, ":") > 0,
                check.in_(list(FOLD_WORDS)),
            ),
            func.cast(c.source_id, type_=c.key.type) + ":" + check + ":" + c.status,
        ),
        else_=None,
    )


def _topic_key() -> ColumnElement[str | None]:
    c = issues.c
    return case(
        (
            and_(c.topic.is_not(None), c.topic != "", not_(source_wide(c))),
            "topic:" + func.lower(c.topic),
        ),
        else_=None,
    )


def source_wide(c: Any) -> ColumnElement[bool]:
    """An observation of a source as a whole, which only a check's fold may hold."""
    return and_(c.kind == "observation", c.stream_id.is_(None), c.key.startswith("obs:"))


def shares_topic(table: Any) -> ColumnElement[bool]:
    """Whether `table`'s issue is in its topic's fold: it and another unresolved issue, on any
    source and neither of a source as a whole, have one topic in any case. Counted over the whole
    hub, whatever a list's filters, so that a row's key, its placement and the folds agree."""
    t = table.c
    other = issues.alias("same_topic").c
    # The topics two or more such issues have, read once for a statement: an issue that is one of
    # them itself has another. A search for each row walked every issue of its topic, the resolved
    # ones too, and SQLite repeats it wherever a query names the column.
    shared = (
        select(func.lower(other.topic))
        .where(
            other.topic.is_not(None),
            other.topic != "",
            other.status != _RESOLVED,
            not_(source_wide(other)),
        )
        .group_by(func.lower(other.topic))
        .having(func.count() >= 2)
    )
    return and_(
        t.topic.is_not(None),
        t.topic != "",
        t.status != _RESOLVED,
        not_(source_wide(t)),
        func.lower(t.topic).in_(shared),
    )


def placed_subquery(filters: list[Any], now_ms: int) -> Subquery:
    """Every open issue under `filters` with its own `bucket`, the `placed` bucket it is shown
    under, its `set_key`, `set_seen` (the newest sighting in its set) and the need order's
    columns (`need_rank`, `level_first`)."""
    c = issues.c
    bucket = bucket_case(now_ms)
    need_rank = rank()
    own = (
        select(
            c.id,
            c.last_seen_ms,
            bucket.label("bucket"),
            # A host that is down leads, as it does on the dashboard.
            case(
                (
                    and_(
                        c.kind == "observation",
                        c.key == UNREACHABLE_KEY,
                        c.stream_id.is_(None),
                        sources.c.unreachable_since_ms.is_not(None),
                    ),
                    0,
                ),
                else_=need_rank,
            ).label("need_rank"),
            case((need_rank == _NEW_RANK, func.coalesce(c.level, -1)), else_=0).label(
                "level_first"
            ),
            _check_key().label("check_key"),
            _topic_key().label("topic_key"),
            shares_topic(issues).label("shared_topic"),
            c.kind,
            c.source_id,
            c.title,
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(c.status != _RESOLVED, *filters)
        .subquery("own_keys")
    )
    # One issue is in one set, by this order: a check's; its topic when two or more share it; its
    # log pattern when that is on two or more hosts.
    by_title = case(
        (and_(own.c.kind == "log", not_(own.c.shared_topic)), own.c.title),
        else_=None,
    )
    # SQLite has no distinct count in a window, so two hosts show as a smallest and a largest id
    # that differ.
    on_hosts = and_(
        by_title.is_not(None),
        func.min(own.c.source_id).over(partition_by=by_title)
        != func.max(own.c.source_id).over(partition_by=by_title),
    )
    own = select(
        own.c.id,
        own.c.last_seen_ms,
        own.c.bucket,
        own.c.need_rank,
        own.c.level_first,
        func.coalesce(
            own.c.check_key,
            case((own.c.shared_topic, own.c.topic_key), else_=None),
            case((on_hosts, HOSTS_PREFIX + own.c.title), else_=None),
        ).label("related_key"),
    ).subquery("own")
    # A related set is formed among the activity groups only: a need stands alone and a
    # set-aside issue never rises into amber.
    in_activity = own.c.bucket.in_(ACTIVITY)
    set_key = case(
        (and_(in_activity, own.c.related_key.is_not(None)), own.c.related_key),
        else_="id:" + func.cast(own.c.id, type_=issues.c.key.type),
    )
    activity_rank = case((own.c.bucket == "live", 1), (own.c.bucket == "wait", 2), else_=3)
    keyed = select(own, set_key.label("set_key"), activity_rank.label("activity_rank")).subquery(
        "keyed"
    )
    best = func.min(keyed.c.activity_rank).over(partition_by=keyed.c.set_key)
    placed = case(
        (
            keyed.c.bucket.in_(ACTIVITY),
            case((best == 1, "live"), (best == 2, "wait"), else_="stopped"),
        ),
        else_=keyed.c.bucket,
    )
    return select(
        keyed.c.id,
        keyed.c.bucket,
        placed.label("placed"),
        keyed.c.set_key,
        func.max(keyed.c.last_seen_ms).over(partition_by=keyed.c.set_key).label("set_seen"),
        keyed.c.last_seen_ms,
        keyed.c.need_rank,
        keyed.c.level_first,
    ).subquery("placed")


async def bucket_counts(conn: AsyncConnection, filters: list[Any], now_ms: int) -> dict[str, int]:
    """Open issues under `filters` counted where they are shown, every bucket present."""
    q = placed_subquery(filters, now_ms)
    counted = dict.fromkeys(BUCKETS, 0)
    for name, n in await conn.execute(select(q.c.placed, func.count()).group_by(q.c.placed)):
        counted[name] = n
    return counted


def order_key(q: Subquery, bucket: str) -> list[ColumnElement[Any]]:
    """A bucket's order as ascending columns, so that a page continues strictly after a cursor:
    the needs as the dashboard ranks them (a host that is down first), the others by their set's
    newest sighting with each set kept together."""
    if bucket == "needs":
        return [
            func.coalesce(q.c.need_rank, 0),
            -q.c.level_first,
            -q.c.last_seen_ms,
            -q.c.id,
        ]
    return [-q.c.set_seen, q.c.set_key, -q.c.last_seen_ms, -q.c.id]


def encode_cursor(values: Sequence[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(values)).encode()).decode().rstrip("=")


def decode_cursor(text: str, bucket: str) -> list[Any]:
    """The order key a page ended at; ValueError for anything this list did not give."""
    try:
        values = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(text) from exc
    shapes = (int, int, int, int) if bucket == "needs" else (int, str, int, int)
    if (
        not isinstance(values, list)
        or len(values) != len(shapes)
        or not all(
            isinstance(v, t) and not isinstance(v, bool)
            for v, t in zip(values, shapes, strict=True)
        )
    ):
        raise ValueError(text)
    return values
