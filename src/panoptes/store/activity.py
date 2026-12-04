"""An issue's last clock hours, 24 for its row on the Issues page and more for the longer views:
how often a log pattern was seen in each, or whether an observation's condition held in each.
Observations write no hourly counts (the digest and escalation read those), so their hours come
from their episodes."""

from collections.abc import Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issue_hours, issues
from panoptes.pipeline.lifecycle import Status
from panoptes.store.lanes import HOUR_MS, Span, mark_hours

HOURS = 24
_OPENS = ("created", "returned")
_CLOSES = "resolved"


def first_hour(now_ms: int, hours: int = HOURS) -> int:
    """The start of the earliest of the hours, the current one being the last."""
    return now_ms - now_ms % HOUR_MS - (hours - 1) * HOUR_MS


def hour_series(first_hour_ms: int, counts: Mapping[int, int], hours: int = HOURS) -> list[int]:
    return [counts.get(first_hour_ms + i * HOUR_MS, 0) for i in range(hours)]


def presence(first_hour_ms: int, spans: Sequence[Span], hours: int = HOURS) -> list[bool]:
    return [mark is not None for mark in mark_hours(first_hour_ms, hours, spans)]


async def row_hours(
    conn: AsyncConnection, ids: Sequence[int], now_ms: int, hours: int = HOURS
) -> dict[int, list[int]]:
    """Each issue's counts by hour, in one query."""
    first = first_hour(now_ms, hours)
    found: dict[int, dict[int, int]] = {issue_id: {} for issue_id in ids}
    if not ids:
        return {}
    h = issue_hours.c
    rows = await conn.execute(
        select(h.issue_id, h.hour_ms, h.count).where(h.issue_id.in_(list(ids)), h.hour_ms >= first)
    )
    for issue_id, hour_ms, n in rows:
        found[issue_id][hour_ms] = n
    return {issue_id: hour_series(first, counts, hours) for issue_id, counts in found.items()}


async def row_presence(
    conn: AsyncConnection, ids: Sequence[int], now_ms: int, hours: int = HOURS
) -> dict[int, list[bool]]:
    """Each observation's hours with its condition held: its episodes from its events, the open
    one lasting to its last sighting. Log issues are left out."""
    if not ids:
        return {}
    first = first_hour(now_ms, hours)
    i, e = issues.c, issue_events.c
    shown = {
        row.id: row
        for row in await conn.execute(
            select(i.id, i.status, i.episode_started_ms, i.last_seen_ms).where(
                i.id.in_(list(ids)), i.kind == "observation"
            )
        )
    }
    if not shown:
        return {}
    events: dict[int, list[tuple[int, str]]] = {issue_id: [] for issue_id in shown}
    for issue_id, at_ms, kind in await conn.execute(
        select(e.issue_id, e.at_ms, e.type)
        .where(e.issue_id.in_(list(shown)), e.type.in_([*_OPENS, _CLOSES]))
        .order_by(e.issue_id, e.at_ms, e.id)
    ):
        events[issue_id].append((at_ms, kind))
    found = {}
    for issue_id, row in shown.items():
        spans: list[Span] = []
        opened: int | None = None
        for at_ms, kind in events[issue_id]:
            if kind in _OPENS and opened is None:
                opened = at_ms
            elif kind == _CLOSES and opened is not None:
                spans.append(Span(opened, at_ms, "now"))
                opened = None
        if row.status != str(Status.RESOLVED):
            start = row.episode_started_ms if opened is None else opened
            spans.append(Span(start, row.last_seen_ms + 1, "now"))
        found[issue_id] = presence(first, spans, hours)
    return found
