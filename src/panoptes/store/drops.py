"""The drops of a network several hosts share: found from the hosts one pass lost, by the rule of
`pipeline/drops.py`, each kept as a story whose members are what began while it lasted, and read
for that story's words, for the alerts it holds and for the digest."""

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, and_, case, delete, exists, func, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_samples,
    issues,
    network_drop_hosts,
    network_drops,
    outages,
    sources,
    stories,
    story_members,
)
from panoptes.pipeline.drops import (
    HOLD_MS,
    LOOKBACK_MS,
    MIN_HOSTS,
    DropHost,
    drop_title,
    drop_words,
    shared,
    since,
    until,
)
from panoptes.store.dependencies import pairs as dependency_pairs

JOINED_BY = "drop"
UNREACHABLE_KEY = "obs:unreachable"
_LOCAL = "docker_local"


# --- finding and following ---------------------------------------------------------------------


async def follow(conn: AsyncConnection, now_ms: int) -> None:
    """Find the drops a pass has just seen, note which hosts are back, and gather what began with
    each that has not settled. Run once every source is read and before stories are judged, so
    that no other story takes what is a drop's."""
    await _find(conn, now_ms)
    d = network_drops.c
    for row in list(
        await conn.execute(
            select(d.id, d.story_id, d.since_ms, d.start_ms)
            .where(d.settled_ms.is_(None))
            .order_by(d.id)
        )
    ):
        end_ms = await _note_back(conn, row.id, now_ms)
        await _gather(conn, row, until(row.start_ms, end_ms))


async def _find(conn: AsyncConnection, now_ms: int) -> None:
    o, s, d = outages.c, sources.c, network_drops.c
    rows = await conn.execute(
        select(o.source_id, o.start_ms, s.last_ok_ms)
        .join(sources, s.id == o.source_id)
        # A host never read was not lost: its address may never have been right. The hub's own
        # is read over a socket, which no network takes away.
        .where(
            o.start_ms >= now_ms - LOOKBACK_MS,
            s.enabled,
            s.last_ok_ms.is_not(None),
            s.kind != _LOCAL,
        )
        .order_by(o.start_ms, o.source_id)
    )
    lost: dict[int, set[int]] = defaultdict(set)
    read_ms: dict[int, int] = {}
    for row in rows:
        lost[row.start_ms].add(row.source_id)
        early = since(row.start_ms, row.last_ok_ms)
        read_ms[row.start_ms] = min(early, read_ms.get(row.start_ms, early))
    if all(len(hosts) < 2 for hosts in lost.values()):
        return
    depends = await dependency_pairs(conn)
    for start_ms, hosts in lost.items():
        if not shared(hosts, depends):
            continue
        # The latest drop that had begun by then takes it while it holds, so that a network that
        # comes and goes is one event; one it already told of is not told again.
        latest = (
            await conn.execute(
                select(d.id, d.start_ms, d.settled_ms)
                .where(d.start_ms <= start_ms)
                .order_by(d.start_ms.desc(), d.id.desc())
                .limit(1)
            )
        ).one_or_none()
        if latest is not None and latest.settled_ms is not None and latest.settled_ms >= start_ms:
            continue
        if (
            latest is not None
            and latest.settled_ms is None
            and start_ms < latest.start_ms + HOLD_MS
        ):
            drop_id = latest.id
        else:
            drop_id = await _open(conn, read_ms[start_ms], start_ms, now_ms)
        await conn.execute(
            sqlite_insert(network_drop_hosts).on_conflict_do_nothing(),
            [{"drop_id": drop_id, "source_id": source_id} for source_id in sorted(hosts)],
        )


async def _open(conn: AsyncConnection, since_ms: int, start_ms: int, now_ms: int) -> int:
    story_id = await conn.scalar(
        insert(stories).values(began_ms=start_ms, created_ms=now_ms).returning(stories.c.id)
    )
    drop_id = await conn.scalar(
        insert(network_drops)
        .values(since_ms=since_ms, start_ms=start_ms, story_id=story_id)
        .returning(network_drops.c.id)
    )
    return int(drop_id or 0)


async def _note_back(conn: AsyncConnection, drop_id: int, now_ms: int) -> int | None:
    """Mark each host of the drop back or away by whether a period it could not be read is open,
    and return when the last was back, or None while one is away. A host turned off is not read,
    so it is waited for no longer; turning it off closed its period."""
    h, o = network_drop_hosts.c, outages.c
    away = exists().where(o.source_id == h.source_id, o.end_ms.is_(None))
    await conn.execute(
        update(network_drop_hosts).where(h.drop_id == drop_id, away).values(back_ms=None)
    )
    ended = (
        select(func.max(o.end_ms))
        .where(o.source_id == h.source_id, o.end_ms <= now_ms)
        .scalar_subquery()
    )
    await conn.execute(
        update(network_drop_hosts)
        .where(h.drop_id == drop_id, ~away, h.back_ms.is_(None))
        .values(back_ms=func.coalesce(ended, now_ms))
    )
    row = (
        await conn.execute(
            select(func.count() - func.count(h.back_ms), func.max(h.back_ms)).where(
                h.drop_id == drop_id
            )
        )
    ).one()
    # With every host removed there is nothing left to wait for.
    end_ms = None if row[0] else (row[1] if row[1] is not None else now_ms)
    await conn.execute(
        update(network_drops).where(network_drops.c.id == drop_id).values(end_ms=end_ms)
    )
    return end_ms


async def _gather(conn: AsyncConnection, drop: Any, until_ms: int) -> None:
    """Take into the drop's story what began while it lasted on the hosts it lost and on the hub's
    own, out of any story that had it. A crash stays news of its own, but a host's own finding
    that it cannot be reached is the drop itself."""
    i, m, h = issues.c, story_members.c, network_drop_hosts.c
    lost = select(h.source_id).where(h.drop_id == drop.id)
    local = select(sources.c.id).where(sources.c.kind == _LOCAL)
    found = (
        await conn.execute(
            select(i.id, i.onset_ms).where(
                i.onset_ms >= drop.since_ms,
                i.onset_ms <= until_ms,
                i.baseline.is_(False),
                or_(i.source_id.in_(lost), i.source_id.in_(local)),
                or_(i.hard_rule.is_(False), i.key == UNREACHABLE_KEY),
                ~exists().where(
                    m.issue_id == i.id, m.onset_ms == i.onset_ms, m.story_id == drop.story_id
                ),
            )
        )
    ).all()
    for row in found:
        await conn.execute(
            delete(story_members).where(m.issue_id == row.id, m.onset_ms == row.onset_ms)
        )
    if found:
        await conn.execute(
            insert(story_members),
            [
                {
                    "story_id": drop.story_id,
                    "issue_id": row.id,
                    "onset_ms": row.onset_ms,
                    "joined_by": JOINED_BY,
                }
                for row in found
            ],
        )
    # The drop explains them, whatever update a window has found on the way: a host's restart
    # would otherwise claim every issue the drop set off.
    mine = select(m.issue_id).where(m.story_id == drop.story_id, m.onset_ms == i.onset_ms)
    await conn.execute(
        update(issues)
        .where(i.maintenance_id.is_not(None), i.id.in_(mine))
        .values(maintenance_id=None, maintenance_alert=False)
    )


# --- what a pass asks while it reads a host ----------------------------------------------------


@dataclass(frozen=True)
class Reach:
    drop_id: int
    since_ms: int
    until_ms: int
    # One of the hosts lost, and not only the hub's own.
    lost: bool


async def reaching(conn: AsyncConnection, source_id: int) -> Reach | None:
    """The drop not yet settled that this host was lost in, or that the hub's own host saw."""
    d, h, s = network_drops.c, network_drop_hosts.c, sources.c
    lost = exists().where(h.drop_id == d.id, h.source_id == source_id)
    local = exists().where(s.id == source_id, s.kind == _LOCAL)
    row = (
        await conn.execute(
            select(d.id, d.since_ms, d.start_ms, d.end_ms, lost.label("lost"))
            .where(d.settled_ms.is_(None), or_(lost, local))
            .order_by(d.id.desc())
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return None
    return Reach(row.id, row.since_ms, until(row.start_ms, row.end_ms), bool(row.lost))


async def note_restart(conn: AsyncConnection, drop_id: int, source_id: int) -> None:
    h = network_drop_hosts.c
    await conn.execute(
        update(network_drop_hosts)
        .where(h.drop_id == drop_id, h.source_id == source_id)
        .values(restarted=True)
    )


# --- reading -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class DropView:
    id: int
    story_id: int
    start_ms: int
    end_ms: int | None
    notified: bool
    title: str
    words: tuple[str, ...]
    hosts: tuple[DropHost, ...]


def story_ids() -> Select[tuple[int]]:
    """The stories that are drops, whose words are Panoptes's own and which no other rule adds
    to."""
    return select(network_drops.c.story_id)


def holding(now_ms: int) -> Select[tuple[int]]:
    """The issues whose alert waits for a drop to settle. Bounded by time as well, so that a drop
    nothing ever settles holds nothing for good."""
    d, m, i = network_drops.c, story_members.c, issues.c
    return (
        select(m.issue_id)
        .join(network_drops, d.story_id == m.story_id)
        .join(issues, and_(i.id == m.issue_id, i.onset_ms == m.onset_ms))
        .where(d.settled_ms.is_(None), now_ms < d.start_ms + HOLD_MS + LOOKBACK_MS)
    )


async def _read(conn: AsyncConnection, *where: Any) -> list[DropView]:
    # Imported here because the notifier reads drops, and stands on stories, which do too.
    from panoptes.notify.alerts import digest_zone_or_utc
    from panoptes.store.notify import get_notification_settings

    d, h, s = network_drops.c, network_drop_hosts.c, sources.c
    rows = list(await conn.execute(select(network_drops).where(*where).order_by(d.start_ms, d.id)))
    if not rows:
        return []
    hosts: dict[int, list[DropHost]] = defaultdict(list)
    for row in await conn.execute(
        select(h.drop_id, s.id, s.name, h.back_ms, h.restarted)
        .join(sources, s.id == h.source_id)
        .where(h.drop_id.in_([row.id for row in rows]))
        .order_by(s.id)
    ):
        hosts[row.drop_id].append(DropHost(row.id, row.name, row.back_ms, bool(row.restarted)))
    hub = await conn.scalar(
        select(s.name).where(s.kind == _LOCAL, s.enabled).order_by(s.id).limit(1)
    )
    zone = digest_zone_or_utc(await get_notification_settings(conn))
    return [
        DropView(
            id=row.id,
            story_id=row.story_id,
            start_ms=row.start_ms,
            end_ms=row.end_ms,
            notified=row.notification_id is not None,
            title=drop_title(len(hosts[row.id]), row.start_ms, zone),
            words=tuple(drop_words(hub, hosts[row.id], row.start_ms)),
            hosts=tuple(hosts[row.id]),
        )
        for row in rows
        # With fewer than two of its hosts still known there is no drop to tell of.
        if len(hosts[row.id]) >= 2
    ]


async def of_stories(conn: AsyncConnection, ids: Collection[int]) -> Mapping[int, DropView]:
    if not ids:
        return {}
    found = await _read(conn, network_drops.c.story_id.in_(list(ids)))
    return {view.story_id: view for view in found}


async def unsettled(conn: AsyncConnection) -> list[DropView]:
    return await _read(conn, network_drops.c.settled_ms.is_(None))


async def mark_told(conn: AsyncConnection, drop_id: int, notification_id: int | None) -> None:
    await conn.execute(
        update(network_drops)
        .where(network_drops.c.id == drop_id)
        .values(notification_id=notification_id)
    )


async def told_by(conn: AsyncConnection, drop_id: int) -> int | None:
    d = network_drops.c
    found = await conn.scalar(select(d.notification_id).where(d.id == drop_id))
    return None if found is None else int(found)


async def going(conn: AsyncConnection, issue_ids: Collection[int], after_ms: int) -> set[int]:
    """Those of the issues still going after `after_ms`: a log by the time of its newest line,
    since a pass that reads late stamps what it read with its own time, and a finding by the
    latest check that had it."""
    i, s = issues.c, issue_samples.c
    line = select(func.max(s.at_ms)).where(s.issue_id == i.id).scalar_subquery()
    seen = case((i.kind == "log", func.coalesce(line, i.last_seen_ms)), else_=i.last_seen_ms)
    return set(await conn.scalars(select(i.id).where(i.id.in_(list(issue_ids)), seen > after_ms)))


async def settle_lapsed(conn: AsyncConnection, now_ms: int) -> None:
    """Settle what nothing else will: a drop past its hold, and one whose hosts were removed until
    fewer than two are left, which is told no more."""
    d, h = network_drops.c, network_drop_hosts.c
    left = select(func.count()).where(h.drop_id == d.id).scalar_subquery()
    await conn.execute(
        update(network_drops)
        .where(d.settled_ms.is_(None), or_(d.start_ms + HOLD_MS <= now_ms, left < MIN_HOSTS))
        .values(settled_ms=now_ms)
    )


async def settle_due(conn: AsyncConnection, drop_ids: Collection[int], now_ms: int) -> None:
    await conn.execute(
        update(network_drops)
        .where(network_drops.c.id.in_(list(drop_ids)))
        .values(settled_ms=now_ms)
    )


async def counts(conn: AsyncConnection, story_id: int) -> tuple[int, int]:
    """How many issues began with the drop, and how many of them are resolved."""
    m, i = story_members.c, issues.c
    row = (
        await conn.execute(
            select(func.count(), func.count().filter(i.status == "resolved"))
            .select_from(story_members)
            .join(issues, i.id == m.issue_id)
            .where(m.story_id == story_id)
        )
    ).one()
    return int(row[0]), int(row[1])


async def settled_in(conn: AsyncConnection, start_ms: int, end_ms: int) -> list[DropView]:
    d = network_drops.c
    return await _read(conn, d.settled_ms >= start_ms, d.settled_ms < end_ms)
