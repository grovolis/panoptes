"""Read-only queries over the hours the hub keeps, for the views longer than a day: the hours an
issue was seen in, where the trouble was over a month, each stream's lines by the hour and what
each hour sent to the model. Nothing here reads a source or asks the model, and "now" is always
the caller's."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_hours, issues, runs, sources, stream_hours, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.activity import first_hour, row_presence
from panoptes.store.buckets import bucket_case
from panoptes.store.lanes import HOUR_MS
from panoptes.store.maintenance import window_words
from panoptes.store.needs import _WORSE_RANK, rank
from panoptes.store.views import Ref

# A month of hours, the longest view. A view of whole days counts its hours from the page's
# midnight, so it may hold one more: the day the clocks go back has 25, and in a zone half an hour
# off UTC's hours the first clock hour begins before midnight.
MONTH_HOURS = 30 * 24
MAX_HOURS = MONTH_HOURS + 1
# The same for a week, the longest view of the overview and of a host.
MAX_WEEK_HOURS = 7 * 24 + 1
# The most issues one read of their hours names, which is a group of the Issues page.
MAX_IDS = 200
# The most issues where it hurts holds, the latest seen kept and the rest counted, so that a hub
# with thousands of issues in a month still answers in one read.
MAX_TROUBLE = 1000

_RESOLVED = str(Status.RESOLVED)


def _offsets(series: Sequence[object]) -> list[int]:
    return [i for i, held in enumerate(series) if held]


async def issue_seen(
    conn: AsyncConnection, ids: Sequence[int], *, now_ms: int, hours: int
) -> dict[int, list[int]]:
    """For each of the issues that exists, in the order asked, the hours it was seen in as offsets
    from the first of the `hours` clock hours up to the current one: a log pattern's hours with a
    sighting, an observation's with its condition held."""
    found = await issue_counts(conn, ids, now_ms=now_ms, hours=hours)
    return {issue_id: list(counted) for issue_id, counted in found.items()}


async def issue_counts(
    conn: AsyncConnection, ids: Sequence[int], *, now_ms: int, hours: int
) -> dict[int, dict[int, int]]:
    """As `issue_seen`, each hour with how often the issue was seen in it, in the hours' order;
    an hour an observation's condition held in counts one."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    existing = set(
        (await conn.execute(select(issues.c.id).where(issues.c.id.in_(wanted)))).scalars()
    )
    counted = await _counted_offsets(conn, wanted, first_hour(now_ms, hours), hours)
    held = await row_presence(conn, wanted, now_ms, hours)
    return {
        issue_id: dict.fromkeys(_offsets(held[issue_id]), 1)
        if issue_id in held
        else counted.get(issue_id, {})
        for issue_id in wanted
        if issue_id in existing
    }


async def _counted_offsets(
    conn: AsyncConnection, ids: Sequence[int], first: int, hours: int
) -> dict[int, dict[int, int]]:
    """Each issue's hours with a sighting, as offsets from `first`, with the sightings: one row
    for each issue rather than one for each hour, since a month of a thousand issues is hundreds
    of thousands of hours."""
    h = issue_hours.c
    rows = await conn.execute(
        select(
            h.issue_id,
            func.group_concat(func.printf("%d:%d", (h.hour_ms - first) // HOUR_MS, h.count)),
        )
        .where(
            h.issue_id.in_(list(ids)),
            h.hour_ms >= first,
            h.hour_ms <= first + (hours - 1) * HOUR_MS,
            h.count > 0,
        )
        .group_by(h.issue_id)
    )
    found = {}
    for issue_id, pairs in rows:
        counts = sorted(tuple(int(n) for n in pair.split(":")) for pair in pairs.split(","))
        found[issue_id] = {offset: count for offset, count in counts}
    return found


@dataclass(frozen=True)
class TroubleIssue:
    id: int
    title: str
    # The model's name for the problem, written by a model and so shown only as text.
    topic: str | None
    kind: str
    level: int | None
    status: str
    # Its group of the Issues page by its own state; None once resolved.
    bucket: str | None
    flapping: bool
    source: Ref
    stream: Ref | None
    seen: list[int]
    # How often it was seen in each of the hours of `seen`, in their order; an hour an
    # observation's condition held in counts one.
    counts: list[int]
    # How many sightings an hour it usually has, from learning; None where none was learned.
    baseline_per_hour: float | None
    # Since when it has needed the owner, while it does: its episode, or when it got worse.
    needs_from_ms: int | None


@dataclass(frozen=True)
class TroubleWindow:
    """A window of maintenance on one service: the hours its issues there were seen in."""

    id: int
    words: str
    source: Ref
    stream: Ref | None
    issues: int
    seen: list[int]


@dataclass(frozen=True)
class Trouble:
    first_hour_ms: int
    hours: int
    issues: list[TroubleIssue]
    # How many more were seen in the hours than are held.
    more: int
    maintenance: list[TroubleWindow]
    # Every service watched, so that the page can say how many had no trouble.
    services: int


def _span_hours(hours: int, began: int, ended: int) -> list[int]:
    # SQLite divides toward zero where Python floors, which differs only before the first hour,
    # and both are held to it.
    return list(range(max(0, began), min(hours - 1, ended) + 1))


async def read_trouble(conn: AsyncConnection, *, now_ms: int, hours: int) -> Trouble:
    """Every issue seen in the `hours` clock hours up to the current one, open or resolved, with
    the hours it was seen in, except what is set aside; what a window of maintenance explained is
    told by the window instead, once for each service its issues were on."""
    first = first_hour(now_ms, hours)
    c = issues.c
    own = case((c.status == _RESOLVED, None), else_=bucket_case(now_ms))
    # A resolved issue keeps no bucket, so what set it aside is asked of it directly.
    aside = or_(
        func.coalesce(c.severity, "") == "ignore",
        func.coalesce(c.pin, streams.c.pin, "") == "ignore",
        and_(c.status != _RESOLVED, own == "aside"),
    )
    seen_in = c.last_seen_ms >= first
    # As the needs list says since when: `views._need_since`.
    need_rank = rank()
    worse = or_(c.status == str(Status.WORSE), need_rank == _WORSE_RANK)
    needs_from = case(
        (and_(own == "needs", worse, c.escalated_ms.is_not(None)), c.escalated_ms),
        (own == "needs", c.episode_started_ms),
        else_=None,
    )
    base = (
        select(
            c.id,
            c.title,
            c.topic,
            c.kind,
            c.level,
            c.status,
            own.label("bucket"),
            c.flapping,
            c.source_id,
            sources.c.name.label("source_name"),
            c.stream_id,
            streams.c.name.label("stream_name"),
            c.first_seen_ms,
            c.last_seen_ms,
            c.maintenance_id,
            c.baseline_per_hour,
            needs_from.label("needs_from_ms"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(seen_in, sources.c.enabled)
    )
    own_trouble = and_(c.maintenance_id.is_(None), not_(aside))
    total = (
        await conn.execute(
            select(func.count())
            .select_from(issues)
            .join(sources, sources.c.id == c.source_id)
            .outerjoin(streams, streams.c.id == c.stream_id)
            .where(seen_in, sources.c.enabled, own_trouble)
        )
    ).scalar_one()
    rows = list(
        await conn.execute(
            base.where(own_trouble).order_by(c.last_seen_ms.desc(), c.id.desc()).limit(MAX_TROUBLE)
        )
    )
    seen = await issue_counts(conn, [r.id for r in rows], now_ms=now_ms, hours=hours)
    found = [
        TroubleIssue(
            id=r.id,
            title=r.title,
            topic=r.topic,
            kind=r.kind,
            level=r.level,
            status=r.status,
            bucket=r.bucket,
            flapping=r.flapping,
            source=Ref(r.source_id, r.source_name),
            stream=None if r.stream_id is None else Ref(r.stream_id, r.stream_name),
            seen=list(seen.get(r.id, {})),
            counts=list(seen.get(r.id, {}).values()),
            baseline_per_hour=r.baseline_per_hour,
            needs_from_ms=r.needs_from_ms,
        )
        for r in rows
    ]

    # Issues a window explained are many and brief, so each is taken from first to last sighting
    # rather than hour by hour.
    # They are counted in SQL by the hours each spans, so that a month of them is a few rows.
    began = (c.first_seen_ms - first) // HOUR_MS
    ended = (c.last_seen_ms - first) // HOUR_MS
    spans = (
        select(
            c.maintenance_id,
            c.stream_id,
            streams.c.name.label("stream_name"),
            c.source_id,
            sources.c.name.label("source_name"),
            began.label("began"),
            ended.label("ended"),
            func.count().label("issues"),
            func.min(c.id).label("lowest"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(seen_in, sources.c.enabled, c.maintenance_id.is_not(None))
        .group_by(c.maintenance_id, c.stream_id, c.source_id, began, ended)
        .order_by(c.maintenance_id, c.stream_id, func.min(c.id))
    )
    explained: dict[tuple[int, int | None], tuple[Ref, Ref | None, set[int], list[int]]] = {}
    for r in await conn.execute(spans):
        key = (r.maintenance_id, r.stream_id)
        if key not in explained:
            stream = None if r.stream_id is None else Ref(r.stream_id, r.stream_name)
            explained[key] = (Ref(r.source_id, r.source_name), stream, set(), [0])
        explained[key][2].update(_span_hours(hours, r.began, r.ended))
        explained[key][3][0] += r.issues
    words = await window_words(conn, {window_id for window_id, _ in explained})
    windows = [
        TroubleWindow(window_id, words[window_id], source, stream, n, sorted(hours_seen))
        for (window_id, _), (source, stream, hours_seen, (n,)) in explained.items()
        if window_id in words
    ]

    services = (
        await conn.execute(
            select(func.count())
            .select_from(streams)
            .join(sources, sources.c.id == streams.c.source_id)
            .where(sources.c.enabled, not_(streams.c.gone), not_(streams.c.ignored))
        )
    ).scalar_one()
    return Trouble(first, hours, found, int(total) - len(found), windows, int(services))


async def volume_by_source(
    conn: AsyncConnection, *, now_ms: int, hours: int
) -> dict[int, list[int]]:
    """Each enabled source's lines read in each of the `hours` clock hours up to the current one,
    summed over its streams."""
    first = first_hour(now_ms, hours)
    found = {
        source_id: [0] * hours
        for source_id in (
            await conn.execute(select(sources.c.id).where(sources.c.enabled).order_by(sources.c.id))
        ).scalars()
    }
    h = stream_hours.c
    for source_id, hour_ms, events in await conn.execute(
        select(streams.c.source_id, h.hour_ms, func.sum(h.events))
        .select_from(stream_hours.join(streams, streams.c.id == h.stream_id))
        .where(
            # By stream first, which the hours are keyed by, so that only the enabled sources'
            # hours are read rather than every stream's.
            h.stream_id.in_(
                select(streams.c.id)
                .join(sources, sources.c.id == streams.c.source_id)
                .where(sources.c.enabled)
            ),
            h.hour_ms >= first,
            h.hour_ms <= first + (hours - 1) * HOUR_MS,
        )
        .group_by(streams.c.source_id, h.hour_ms)
    ):
        if source_id in found:
            found[source_id][(hour_ms - first) // HOUR_MS] = int(events)
    return found


async def volume_by_stream(
    conn: AsyncConnection, source_id: int, *, now_ms: int, hours: int
) -> dict[int, list[int]] | None:
    """Each of a source's streams, in id order, with its lines read in each of the `hours` clock
    hours up to the current one; None for no such source."""
    if (await conn.execute(select(sources.c.id).where(sources.c.id == source_id))).first() is None:
        return None
    first = first_hour(now_ms, hours)
    found = {
        stream_id: [0] * hours
        for stream_id in (
            await conn.execute(
                select(streams.c.id).where(streams.c.source_id == source_id).order_by(streams.c.id)
            )
        ).scalars()
    }
    h = stream_hours.c
    for stream_id, hour_ms, events in await conn.execute(
        select(h.stream_id, h.hour_ms, h.events).where(
            h.stream_id.in_(list(found)),
            h.hour_ms >= first,
            h.hour_ms <= first + (hours - 1) * HOUR_MS,
        )
    ):
        found[stream_id][(hour_ms - first) // HOUR_MS] = int(events)
    return found


async def sent_by_hour(conn: AsyncConnection, *, now_ms: int, hours: int) -> list[int]:
    """What the passes that finished sent to the model, by the clock hour each began in, over the
    `hours` clock hours up to the current one."""
    first = first_hour(now_ms, hours)
    found = [0] * hours
    r = runs.c
    hour = r.started_ms - r.started_ms % HOUR_MS
    for hour_ms, sent in await conn.execute(
        select(hour, func.sum(r.triaged))
        .where(r.started_ms >= first, r.started_ms <= now_ms, r.finished_ms.is_not(None))
        .group_by(hour)
    ):
        index = (int(hour_ms) - first) // HOUR_MS
        if 0 <= index < hours:
            found[index] = int(sent)
    return found
