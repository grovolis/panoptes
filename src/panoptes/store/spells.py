"""The episodes of observations: one begun when a pass finds what was not there on the pass before,
carried on while passes keep finding it, and ended by the first pass that does not. An event, such
as a kill, is an episode of its own each time it is raised."""

from collections.abc import Collection, Mapping

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import observation_spells
from panoptes.pipeline.observations import Episodes, Spell, episode_sentence, episodes

DAY_MS = 86_400_000
# Longer than the flapping window, so that the episodes it counts are all still here, and than the
# week the issue page tells.
KEEP_MS = 8 * 86_400_000

_s = observation_spells.c


async def begins(conn: AsyncConnection, issue_id: int | None, *, lasting: bool) -> bool:
    """Whether finding it now begins an episode: always for an event or a new issue, and for a
    state that lasts unless an episode of it is still open."""
    if issue_id is None or not lasting:
        return True
    found = await conn.scalar(
        select(_s.id).where(_s.issue_id == issue_id, _s.open.is_(True)).limit(1)
    )
    return found is None


async def seen(
    conn: AsyncConnection, issue_id: int, now_ms: int, *, started_ms: int, lasting: bool
) -> None:
    """Record a pass that found it: carry the open episode on, or begin one at `started_ms`."""
    if lasting:
        carried = await conn.execute(
            update(observation_spells)
            .where(_s.issue_id == issue_id, _s.open.is_(True))
            .values(last_seen_ms=now_ms)
        )
        if carried.rowcount:
            return
    await conn.execute(
        insert(observation_spells).values(
            issue_id=issue_id,
            started_ms=min(started_ms, now_ms),
            last_seen_ms=now_ms,
            open=lasting,
        )
    )
    await conn.execute(
        delete(observation_spells).where(
            _s.issue_id == issue_id, _s.open.is_(False), _s.last_seen_ms < now_ms - KEEP_MS
        )
    )


async def end(conn: AsyncConnection, issue_id: int) -> None:
    await conn.execute(
        update(observation_spells)
        .where(_s.issue_id == issue_id, _s.open.is_(True))
        .values(open=False)
    )


async def began_since(conn: AsyncConnection, issue_id: int, since_ms: int) -> int:
    found = await conn.scalar(
        select(func.count()).where(_s.issue_id == issue_id, _s.started_ms >= since_ms)
    )
    return int(found or 0)


async def summaries(
    conn: AsyncConnection, issue_ids: Collection[int], start_ms: int, end_ms: int
) -> dict[int, Episodes]:
    """Each issue's episodes in the period, for the issues that had any in it."""
    if not issue_ids:
        return {}
    rows = await conn.execute(
        select(_s.issue_id, _s.started_ms, _s.last_seen_ms, _s.open).where(
            _s.issue_id.in_(list(issue_ids)),
            and_(_s.started_ms < end_ms, _s.last_seen_ms >= start_ms),
        )
    )
    by_issue: dict[int, list[Spell]] = {}
    for issue_id, started_ms, last_seen_ms, is_open in rows:
        by_issue.setdefault(issue_id, []).append(Spell(started_ms, last_seen_ms, bool(is_open)))
    return {issue_id: episodes(found, start_ms, end_ms) for issue_id, found in by_issue.items()}


async def last_day(conn: AsyncConnection, keys: Mapping[int, str], now_ms: int) -> dict[int, str]:
    """For the observations of these issue keys that began more than once in the last 24 hours,
    the sentence that says how often and for how long."""
    found = await summaries(conn, list(keys), now_ms - DAY_MS, now_ms + 1)
    said = {}
    for issue_id, held in found.items():
        sentence = episode_sentence(
            keys[issue_id].removeprefix("obs:"), held, "in the last 24 hours"
        )
        if sentence is not None:
            said[issue_id] = sentence
    return said
