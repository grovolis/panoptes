"""The group each open issue is shown under on the Issues page: what needs the owner, what is
still happening, what can wait, what has stopped and what is set aside, worked out in SQL so that
every count and every page is the hub's."""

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
_ACTIVITY = ("live", "wait", "stopped")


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
    source_wide = and_(c.kind == "observation", c.stream_id.is_(None), c.key.startswith("obs:"))
    return case(
        (
            and_(c.topic.is_not(None), c.topic != "", not_(source_wide)),
            "topic:" + func.cast(c.source_id, type_=c.key.type) + ":" + func.lower(c.topic),
        ),
        else_=None,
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
            need_rank.label("need_rank"),
            case((need_rank == _NEW_RANK, func.coalesce(c.level, -1)), else_=0).label(
                "level_first"
            ),
            func.coalesce(_check_key(), _topic_key()).label("related_key"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(c.status != _RESOLVED, *filters)
        .subquery("own")
    )
    # A related set is formed among the activity groups only: a need stands alone and a
    # set-aside issue never rises into amber.
    in_activity = own.c.bucket.in_(_ACTIVITY)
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
            keyed.c.bucket.in_(_ACTIVITY),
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
