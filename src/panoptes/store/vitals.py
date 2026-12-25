"""The hub's own figures that `panoptes doctor` holds against their usual range: how many issues
began, what the verdicts were, how much the model was called, what waits for a verdict and how
many streams each host gained. Only reads, and each read is bounded by its period."""

import statistics
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, model_calls, runs, sources, streams
from panoptes.pipeline.lifecycle import AWAITING_VERDICT, Status
from panoptes.store.maintenance import explains_first
from panoptes.store.model import call_tokens

DAY_MS = 86_400_000
# The days before the last one that make the baseline of a daily figure.
BASELINE_DAYS = 7

# A pass sends at most `triage_max_groups` (25 by default) and runs every few minutes, so this
# many waiting, or one waiting this long, means triage is not keeping up or not running.
BACKLOG_COUNT = 100
BACKLOG_AGE_MS = 6 * 3_600_000
_PENDING = tuple(str(status) for status in AWAITING_VERDICT)


@dataclass(frozen=True)
class Daily:
    """A figure for the last 24 hours, and its median over the `BASELINE_DAYS` days before."""

    last: int
    median: float


@dataclass(frozen=True)
class Begun:
    daily: Daily
    # What began in the last 24 hours besides, with maintenance.
    with_maintenance: int


@dataclass(frozen=True)
class ModelUse:
    calls: Daily
    cost_micro: int
    tokens: int


@dataclass(frozen=True)
class Backlog:
    count: int
    # Since when the issue that has waited longest has waited; None when nothing waits.
    oldest_ms: int | None


@dataclass(frozen=True)
class Churn:
    source: str
    new: int
    older: int


async def history_ms(conn: AsyncConnection, now_ms: int) -> int:
    """How long passes have run on this hub, by its oldest run kept; 0 for none."""
    first = await conn.scalar(select(func.min(runs.c.started_ms)))
    return 0 if first is None else max(now_ms - int(first), 0)


async def _daily(
    conn: AsyncConnection, column: ColumnElement[Any], now_ms: int, *where: ColumnElement[bool]
) -> Daily:
    # Day 0 is the last 24 hours, day 1 the 24 before them, and so on. Floor division: `/` is
    # true division, which would make each row a day of its own.
    day = (now_ms - column) // DAY_MS
    rows = await conn.execute(
        select(day, func.count())
        .where(column > now_ms - (BASELINE_DAYS + 1) * DAY_MS, column <= now_ms, *where)
        .group_by(day)
    )
    counts = {int(row[0]): int(row[1]) for row in rows}
    before = [counts.get(n, 0) for n in range(1, BASELINE_DAYS + 1)]
    return Daily(counts.get(0, 0), statistics.median(before))


async def issues_begun(conn: AsyncConnection, now_ms: int) -> Begun:
    """Issues first seen each day that no maintenance explains. What a source's first read found
    was there before Panoptes watched, and a new host is no rise in what goes wrong, so it is left
    out; and a day of updates is none either, so what began with them is counted apart."""
    i = issues.c
    seen = i.baseline.is_(False)
    explained = explains_first()
    daily = await _daily(conn, i.first_seen_ms, now_ms, seen, not_(explained))
    with_maintenance = await conn.scalar(
        select(func.count()).where(
            i.first_seen_ms > now_ms - DAY_MS, i.first_seen_ms <= now_ms, seen, explained
        )
    )
    return Begun(daily, int(with_maintenance or 0))


async def verdicts(conn: AsyncConnection, now_ms: int, days: int) -> tuple[int, int]:
    """The verdicts kept in the last `days` days, and how many of them were `ignore`."""
    e = issue_events.c
    ignored = func.json_extract(e.detail, "$.severity") == "ignore"
    row = (
        await conn.execute(
            select(func.count(), func.coalesce(func.sum(case((ignored, 1), else_=0)), 0)).where(
                e.type == "verdict", e.at_ms > now_ms - days * DAY_MS, e.at_ms <= now_ms
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def model_use(conn: AsyncConnection, now_ms: int) -> ModelUse:
    c = model_calls.c
    calls = await _daily(conn, c.at_ms, now_ms)
    row = (
        await conn.execute(
            select(
                func.coalesce(func.sum(c.cost_micro), 0), func.coalesce(func.sum(call_tokens()), 0)
            ).where(c.at_ms > now_ms - DAY_MS, c.at_ms <= now_ms)
        )
    ).one()
    return ModelUse(calls, int(row[0]), int(row[1]))


def behind(waiting: Backlog, now_ms: int) -> bool:
    """Whether more issues wait for a verdict, or one has for longer, than a pass or two explain."""
    return waiting.count >= BACKLOG_COUNT or (
        waiting.oldest_ms is not None and now_ms - waiting.oldest_ms > BACKLOG_AGE_MS
    )


async def backlog(conn: AsyncConnection, now_ms: int) -> Backlog:
    """The issues waiting for a verdict, and since when the one that has waited longest has: an
    issue that got worse waits from then, any other from the start of its episode. A muted issue
    is left out, since triage leaves it until its mute ends on purpose."""
    i = issues.c
    since = case(
        (i.status == str(Status.WORSE), func.coalesce(i.escalated_ms, i.episode_started_ms)),
        else_=i.episode_started_ms,
    )
    row = (
        await conn.execute(
            select(func.count(), func.min(since)).where(
                i.status.in_(_PENDING),
                or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
            )
        )
    ).one()
    return Backlog(int(row[0]), None if row[1] is None else int(row[1]))


async def churn(conn: AsyncConnection, now_ms: int, days: int) -> list[Churn]:
    """For each source on whose first read is more than `days` days behind it, the streams first
    seen in the last `days` days and those seen before, gone or not, in id order. A host read for
    the first time within the period found every stream then, so it is left out."""
    s, src = streams.c, sources.c
    since = now_ms - days * DAY_MS
    new = func.coalesce(func.sum(case((s.first_seen_ms > since, 1), else_=0)), 0)
    rows = await conn.execute(
        select(src.name, new, func.count() - new)
        .join(streams, s.source_id == src.id)
        .where(src.enabled.is_(True), src.first_read_ms.is_not(None), src.first_read_ms <= since)
        .group_by(src.id)
        .order_by(src.id)
    )
    return [Churn(row[0], int(row[1]), int(row[2])) for row in rows]
