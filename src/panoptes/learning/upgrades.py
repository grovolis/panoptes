"""Relearning after an upgrade: noticing a stream's upgrades and judging which log patterns came
or went in the day after, against the week before."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import ColumnElement, Text, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_hours,
    issues,
    settings,
    stream_changes,
    stream_read_hours,
    streams,
)
from panoptes.learning.calls import int_or_none
from panoptes.learning.decisions import _stream_open
from panoptes.learning.upgrades_request import MAX_PATTERNS
from panoptes.store.settings import get_pipeline_settings, set_setting

KIND = "upgrade"
# {stream id: the highest change id decided}.
SINCE = "learning.upgrades_done"
WAIT_MS = 24 * 3_600_000
WEEK_DAYS = 7
LOOKBACK_DAYS = 3
KEEP_DAYS = 14
READ_SHARE = 0.8
GONE_MIN_DAYS = 3
UPGRADE_KINDS = ("image_changed", "updated")

_HOUR_MS = 3_600_000
_DAY_MS = 24 * _HOUR_MS

Verdict = Literal["changed", "unchanged", "no_history", "lapsed", "closed"]


@dataclass(frozen=True)
class Chain:
    stream_id: int
    source_id: int
    change_ids: tuple[int, ...]
    first_ms: int
    last_ms: int
    versions: tuple[str, str] | None


@dataclass(frozen=True)
class Pattern:
    issue_id: int
    title: str
    topic: str | None
    summary: str | None
    # Times seen in the day after for a new pattern; days seen in the week before for a gone one.
    weight: int


@dataclass(frozen=True)
class Judged:
    chain: Chain
    verdict: Verdict
    new: tuple[Pattern, ...]
    gone: tuple[Pattern, ...]
    new_total: int
    gone_total: int


async def read_markers(conn: AsyncConnection) -> dict[int, int]:
    """Each stream's marker; an entry that cannot be read is no marker."""
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return {}
    if not isinstance(held, dict):
        return {}
    found: dict[int, int] = {}
    for key, value in held.items():
        change_id = int_or_none(value)
        if isinstance(key, str) and key.isdecimal() and change_id is not None:
            found[int(key)] = change_id
    return found


async def advance(conn: AsyncConnection, decided: Mapping[int, int]) -> None:
    held = await read_markers(conn)
    for stream_id, change_id in decided.items():
        held[stream_id] = max(held.get(stream_id, change_id), change_id)
    # A deleted stream's changes went with it, so its entry would only grow the setting.
    present = set(await conn.scalars(select(streams.c.id).where(streams.c.id.in_(list(held)))))
    await set_setting(conn, SINCE, {str(key): held[key] for key in sorted(held) if key in present})


async def retained(conn: AsyncConnection) -> bool:
    # The week before and the day after are read from the hours of runs and of issues, which a
    # shorter retention deletes before a chain could be judged.
    kept = await get_pipeline_settings(conn)
    return kept.keep_runs_days >= KEEP_DAYS and kept.keep_resolved_days >= KEEP_DAYS


def _versions(details: list[object]) -> tuple[str, str] | None:
    pairs: list[tuple[str, str]] = []
    for detail in details:
        if isinstance(detail, dict):
            start, end = detail.get("from"), detail.get("to")
            if isinstance(start, str) and isinstance(end, str):
                pairs.append((start, end))
    # Across back-to-back updates, from the version before the first to the one after the last.
    return (pairs[0][0], pairs[-1][1]) if pairs else None


async def ripe_chains(
    conn: AsyncConnection, markers: Mapping[int, int], now_ms: int
) -> list[Chain]:
    """Each stream's chains of upgrades past its marker whose last change is at least a day old,
    oldest first."""
    c, s = stream_changes.c, streams.c
    rows = await conn.execute(
        select(c.id, c.stream_id, s.source_id, c.at_ms, c.kind, c.detail)
        .join(streams, s.id == c.stream_id)
        .where(c.kind.in_(UPGRADE_KINDS), c.at_ms <= now_ms)
        .order_by(c.stream_id, c.at_ms, c.id)
    )
    found: list[Chain] = []
    held: list[tuple[int, int, str, object]] = []
    held_stream: tuple[int, int] | None = None

    def close() -> None:
        if held_stream is None or not held or now_ms - held[-1][1] < WAIT_MS:
            return
        found.append(
            Chain(
                stream_id=held_stream[0],
                source_id=held_stream[1],
                change_ids=tuple(row[0] for row in held),
                first_ms=held[0][1],
                last_ms=held[-1][1],
                versions=_versions([row[3] for row in held if row[2] == "updated"]),
            )
        )

    for row in rows:
        if row.id <= markers.get(row.stream_id, 0):
            continue
        stream = (row.stream_id, row.source_id)
        if stream != held_stream or row.at_ms - held[-1][1] >= WAIT_MS:
            close()
            held, held_stream = [], stream
        held.append((row.id, row.at_ms, row.kind, row.detail))
    close()
    return sorted(found, key=lambda chain: (chain.first_ms, chain.stream_id))


def _hours_in(lo_ms: int, hi_ms: int) -> int:
    """The hours that begin in [lo, hi)."""
    return max(0, -(-hi_ms // _HOUR_MS) - -(-lo_ms // _HOUR_MS))


def _empty(chain: Chain, verdict: Verdict) -> Judged:
    return Judged(chain, verdict, (), (), 0, 0)


async def _history(conn: AsyncConnection, chain: Chain, after_hi: int) -> bool:
    """Whether the stream was watched, and read whole, enough of the week before and the day
    after for what is missing after to mean something."""
    first_seen = await conn.scalar(
        select(streams.c.first_seen_ms).where(streams.c.id == chain.stream_id)
    )
    before_lo = chain.first_ms - WEEK_DAYS * _DAY_MS
    if first_seen is None or first_seen > before_lo:
        return False
    r = stream_read_hours.c

    def within(lo: int, hi: int) -> ColumnElement[int]:
        return func.count(case((and_(r.hour_ms >= lo, r.hour_ms < hi), 1)))

    row = (
        await conn.execute(
            select(
                within(before_lo, chain.first_ms).label("before"),
                within(chain.last_ms, after_hi).label("after"),
            ).where(r.stream_id == chain.stream_id, r.hour_ms >= before_lo, r.hour_ms < after_hi)
        )
    ).one()
    before = int(row.before) >= READ_SHARE * _hours_in(before_lo, chain.first_ms)
    return before and int(row.after) >= READ_SHARE * _hours_in(chain.last_ms, after_hi)


def _summary(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _heaviest(found: list[Pattern]) -> tuple[Pattern, ...]:
    return tuple(sorted(found, key=lambda p: (-p.weight, p.issue_id))[:MAX_PATTERNS])


async def judge(conn: AsyncConnection, chain: Chain, now_ms: int) -> Judged:
    open_stream = await conn.scalar(
        select(streams.c.id).where(streams.c.id == chain.stream_id, _stream_open())
    )
    if open_stream is None:
        return _empty(chain, "closed")
    if now_ms - chain.first_ms > LOOKBACK_DAYS * _DAY_MS:
        return _empty(chain, "lapsed")
    after_hi = chain.last_ms + WAIT_MS
    if not await _history(conn, chain, after_hi):
        return _empty(chain, "no_history")

    i, ih = issues.c, issue_hours.c
    counted = and_(i.stream_id == chain.stream_id, i.kind == "log", i.hard_rule.is_(False))
    summary = func.json_extract(i.verdict, "$.summary")
    # The hour in which the first change fell begins before it, so a pattern first seen then has
    # its first times there.
    first_hour = chain.first_ms // _HOUR_MS * _HOUR_MS
    times = func.coalesce(
        func.sum(
            case(
                (
                    and_(ih.hour_ms >= first_hour, ih.hour_ms < after_hi),
                    ih.count,
                ),
                else_=0,
            )
        ),
        0,
    )
    new = [
        Pattern(row.id, row.title, row.topic, _summary(row.summary), int(row.times))
        for row in await conn.execute(
            select(i.id, i.title, i.topic, summary.label("summary"), times.label("times"))
            .outerjoin(issue_hours, ih.issue_id == i.id)
            .where(counted, i.first_seen_ms >= chain.first_ms, i.first_seen_ms < after_hi)
            .group_by(i.id)
            # An issue is made by the pass that first reads its lines, which may be lines logged
            # before the change: a backlog read after downtime, or the old version's last words.
            .having(func.coalesce(func.min(ih.hour_ms), first_hour) >= first_hour)
        )
    ]

    before_lo = chain.first_ms - WEEK_DAYS * _DAY_MS
    # Days counted as 24 h steps back from the first change, 0 being the day just before it.
    step = (chain.first_ms - 1 - ih.hour_ms) // _DAY_MS
    days = func.count(func.distinct(case((ih.hour_ms < chain.first_ms, step))))
    # Any hour that overlaps the window after, the one in which the first change fell among them,
    # since what was seen then may have come after it.
    seen_after = func.sum(case((ih.hour_ms > chain.first_ms - _HOUR_MS, 1), else_=0))
    gone = [
        Pattern(row.id, row.title, row.topic, _summary(row.summary), int(row.days))
        for row in await conn.execute(
            select(i.id, i.title, i.topic, summary.label("summary"), days.label("days"))
            .join(issue_hours, ih.issue_id == i.id)
            .where(counted, ih.hour_ms >= before_lo, ih.hour_ms < after_hi, ih.count > 0)
            .group_by(i.id)
            .having(and_(days >= GONE_MIN_DAYS, seen_after == 0))
        )
    ]
    verdict: Verdict = "changed" if new or gone else "unchanged"
    return Judged(chain, verdict, _heaviest(new), _heaviest(gone), len(new), len(gone))


def changed_words(new: int, gone: int) -> str:
    made = "1 new log pattern" if new == 1 else f"{new} new log patterns"
    if new and gone:
        return f"{made} and {gone} gone"
    if new:
        return made
    return "1 log pattern gone" if gone == 1 else f"{gone} log patterns gone"
