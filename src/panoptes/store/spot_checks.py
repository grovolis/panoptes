"""The weekly spot check: three things a model judged noise, drawn each week so that the owner
can say whether the silence was right. Where the owner said one should have reached them in the
last 30 days, one of the three is drawn from that host when it has a candidate. An alert the owner
quietens is counted where it is sent; a problem never told of is counted nowhere unless someone
looks, and this is the looking.

Nothing here is sent to a model. A check's title and names are its issue's, text from a log,
shown as text. A check goes when its issue does, so the tally covers what is still kept."""

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any

from sqlalchemy import delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, sources, spot_checks, streams
from panoptes.store import actions

DRAWN = 3
RIGHT = "right"
MISSED = "missed"
ANSWERS = (RIGHT, MISSED)

_DAY_MS = 86_400_000
_LOOK_BACK_MS = 7 * _DAY_MS
# How long a check and its answer are kept, well past the 90 days the tally looks back.
_KEPT_MS = 180 * _DAY_MS
# The most candidates a week's draw is made from, the newest.
_MOST = 500
# How far back a check the owner said was missed leans the draw towards its host.
_LEAN_MS = 30 * _DAY_MS


@dataclass(frozen=True)
class SpotCheck:
    id: int
    week: str
    issue_id: int
    title: str
    source: str
    stream: str | None
    created_ms: int
    told_ms: int | None
    answer: str | None
    answered_ms: int | None


@dataclass(frozen=True)
class Tally:
    checked: int
    missed: int


def week_of(now_ms: int, zone: tzinfo) -> str:
    """The week an instant falls in, as the ISO date of its Monday in the digest's zone: a week
    is known by its date, since a change of zone moves its instants by up to a day."""
    day = datetime.fromtimestamp(now_ms / 1000, zone).date()
    return (day - timedelta(days=day.weekday())).isoformat()


def _order(week: str, issue_id: int) -> str:
    # Fixed for the week, so that the page and the digest show the same three, and no log line
    # can choose which of a week's silences are looked at.
    return hashlib.sha256(f"{week}:{issue_id}".encode()).hexdigest()


def _checks() -> Any:
    c, i = spot_checks.c, issues.c
    return (
        select(
            c.id,
            c.week,
            c.issue_id,
            i.title,
            sources.c.name.label("source"),
            streams.c.name.label("stream"),
            c.created_ms,
            c.told_ms,
            c.answer,
            c.answered_ms,
        )
        .join(issues, i.id == c.issue_id)
        .join(sources, sources.c.id == i.source_id)
        .outerjoin(streams, streams.c.id == i.stream_id)
    )


async def this_week(conn: AsyncConnection, week: str) -> list[SpotCheck]:
    rows = await conn.execute(
        _checks().where(spot_checks.c.week == week).order_by(spot_checks.c.id)
    )
    return [SpotCheck(**row._mapping) for row in rows]


async def draw(conn: AsyncConnection, week: str, now_ms: int) -> list[SpotCheck]:
    """The week's checks, drawn now if the week has none yet. A week with nothing to draw from
    stays empty, to be tried again the next night."""
    c = spot_checks.c
    await conn.execute(delete(spot_checks).where(c.created_ms < now_ms - _KEPT_MS))
    held = await this_week(conn, week)
    if held:
        return held
    i, e = issues.c, issue_events.c
    alerted = exists().where(e.issue_id == i.id, e.type == "alert_sent")
    rows = list(
        await conn.execute(
            select(i.id, i.stream_id, i.source_id)
            .where(
                i.kind == "log",
                i.hard_rule.is_(False),
                # The model's own judgement, and not a pin's or a rule's.
                func.json_extract(i.verdict, "$.by") == "model",
                func.json_extract(i.verdict, "$.base") == "ignore",
                i.severity == "ignore",
                i.pin.is_(None),
                i.triaged_ms >= now_ms - _LOOK_BACK_MS,
                i.triaged_ms <= now_ms,
                # Never told of: what alerted is scored where it was sent.
                ~alerted,
            )
            .order_by(i.triaged_ms.desc(), i.id.desc())
            .limit(_MOST)
        )
    )
    rows.sort(key=lambda row: _order(week, row.id))
    chosen: list[Any] = []
    seen: set[int | None] = set()
    # One of the three from a host where the owner said a silence was wrong, when there is one,
    # so that the checks look again where Panoptes was too quiet.
    missed = await _missed_hosts(conn, now_ms)
    leaning = next((row for row in rows if row.source_id in missed), None)
    if leaning is not None:
        chosen.append(leaning)
        seen.add(leaning.stream_id)
    # One from each stream first, so that one chatty service does not fill the week.
    for row in rows:
        if len(chosen) < DRAWN and row.stream_id not in seen:
            chosen.append(row)
            seen.add(row.stream_id)
    for row in rows:
        if len(chosen) < DRAWN and row not in chosen:
            chosen.append(row)
    if chosen:
        await conn.execute(
            insert(spot_checks),
            [{"week": week, "issue_id": row.id, "created_ms": now_ms} for row in chosen],
        )
    return await this_week(conn, week)


async def _missed_hosts(conn: AsyncConnection, now_ms: int) -> set[int]:
    c = spot_checks.c
    rows = await conn.execute(
        select(issues.c.source_id)
        .join(issues, issues.c.id == c.issue_id)
        .where(c.answer == MISSED, c.answered_ms >= now_ms - _LEAN_MS)
        .distinct()
    )
    return set(rows.scalars())


async def untold(conn: AsyncConnection, week: str) -> list[SpotCheck]:
    """The week's checks no digest has carried and the owner has not answered."""
    return [
        check
        for check in await this_week(conn, week)
        if check.told_ms is None and check.answer is None
    ]


async def mark_told(conn: AsyncConnection, check_ids: Collection[int], now_ms: int) -> None:
    if not check_ids:
        return
    await conn.execute(
        update(spot_checks).where(spot_checks.c.id.in_(list(check_ids))).values(told_ms=now_ms)
    )


async def answer(
    conn: AsyncConnection, check_id: int, said: str, now_ms: int
) -> SpotCheck | bool | None:
    """Keep the owner's answer to a check: the check as answered, None when there is no such
    check, False when it was answered already. "Should have reached me" also pins the issue to
    the digest as the owner's own pin, if it is still there and has none, so that it is told
    from then on whatever a model makes of it."""
    if said not in ANSWERS:
        raise ValueError(f"An answer is right or missed, not {said!r}")
    c = spot_checks.c
    moved = await conn.execute(
        update(spot_checks)
        .where(c.id == check_id, c.answer.is_(None))
        .values(answer=said, answered_ms=now_ms)
        .returning(c.issue_id)
    )
    issue_id = moved.scalar_one_or_none()
    if issue_id is None:
        found = await conn.scalar(select(c.id).where(c.id == check_id))
        return None if found is None else False
    if said == MISSED:
        pinned = await conn.scalar(select(issues.c.pin).where(issues.c.id == issue_id))
        if pinned is None:
            await actions.set_pin(conn, issue_id, "digest", now_ms)
    row = (await conn.execute(_checks().where(c.id == check_id))).one()
    return SpotCheck(**row._mapping)


async def tally(conn: AsyncConnection, since_ms: int) -> Tally:
    """How many checks the owner has answered since a time, and how many of them should have
    reached them."""
    c = spot_checks.c
    rows = await conn.execute(
        select(c.answer, func.count()).where(c.answered_ms >= since_ms).group_by(c.answer)
    )
    counts = {said: int(n) for said, n in rows}
    return Tally(checked=sum(counts.values()), missed=counts.get(MISSED, 0))
