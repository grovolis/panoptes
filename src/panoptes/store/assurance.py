"""What Today's "Nothing needs you" rests on: that the hosts are being read, that what is found is
judged, and that a message would reach the owner.

Worked out as the dashboard is read and stored nowhere. Each of the three is `ok` only on
evidence, `trouble` where the sentence cannot be relied on, and `chosen` where the owner set it
so. It says that everything was judged, never that it was judged rightly."""

from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    channels,
    deliveries,
    model_calls,
    notifications,
    runs,
    sources,
    streams,
)
from panoptes.store import vitals

State = Literal["ok", "trouble", "chosen"]
# `host`: out of reach; `late`: not read for more than two intervals; `checks`: it answers, but
# its own checks were not read; `new`: turned on and not read yet, which is not trouble.
HostWhy = Literal["host", "late", "checks", "new"]
JudgingWhy = Literal["off", "failing", "backlog", "no_model", "dry_run"]
ReachingWhy = Literal["failing", "partly", "no_channel", "dry_run"]
# The services named on the page; the rest are counted.
MOST_NAMED = 10
# More passes than fit in two intervals, on request included. A host read before them is late.
RECENT_PASSES = 50
# The tries after which a message counts as not getting through. The first is tried again after a
# minute, and the last is hours later, which is too long to go on reassuring.
FAILED_TRIES = 2


@dataclass(frozen=True)
class HostRead:
    id: int
    name: str
    read_ms: int | None
    why: HostWhy | None


@dataclass(frozen=True)
class ServiceUnread:
    id: int
    name: str
    source: str


@dataclass(frozen=True)
class Watching:
    state: State
    why: HostWhy | Literal["service"] | None
    # When the host read longest ago was read, so that every host was read then or since.
    read_ms: int | None
    hosts: list[HostRead]
    services: list[ServiceUnread]
    services_unread: int
    ignored: int


@dataclass(frozen=True)
class Judging:
    state: State
    why: JudgingWhy | None
    waiting: int
    oldest_ms: int | None
    # When the model last answered triage, None when no call that did is still kept.
    answered_ms: int | None


@dataclass(frozen=True)
class ChannelReach:
    id: int
    name: str
    sent_ms: int | None
    failing_since_ms: int | None
    # One of the hub's fixed sentences.
    error: str | None


@dataclass(frozen=True)
class Reaching:
    state: State
    why: ReachingWhy | None
    sent_ms: int | None
    since_ms: int | None
    channels: list[ChannelReach]


@dataclass(frozen=True)
class Assurance:
    watching: Watching
    judging: Judging
    reaching: Reaching


async def read_assurance(
    conn: AsyncConnection,
    *,
    now_ms: int,
    interval_seconds: int,
    model_state: str,
    model_reason: str | None,
    preset: str | None,
) -> Assurance:
    """`model_state`, `model_reason` and `preset` are those of `model/status.py`'s status."""
    return Assurance(
        await _watching(conn, now_ms - 2 * interval_seconds * 1000),
        await _judging(conn, now_ms, model_state, model_reason, preset),
        await _reaching(conn, dry_run=model_state == "dry_run"),
    )


def _host(row: Any, late_ms: int, passes: set[int]) -> HostRead:
    # An agent's hello at pairing reaches a host without reading it.
    read_ms = None if row.first_read_ms is None else row.last_ok_ms
    why: HostWhy | None = None
    if row.unreachable_since_ms is not None:
        why = "host"
    elif read_ms is None:
        why = "new"
    elif read_ms < late_ms:
        why = "late"
    # Unknown for a host not read since the hub began to keep it, which is no evidence of trouble.
    elif read_ms in passes and row.last_checked_ms is not None and row.last_checked_ms < read_ms:
        why = "checks"
    return HostRead(row.id, row.name, read_ms, why)


async def _watching(conn: AsyncConnection, late_ms: int) -> Watching:
    s, st = sources.c, streams.c
    # A pass marks the hosts it reaches with the time it started; a hello, with its own.
    passes = set(
        (
            await conn.execute(
                select(runs.c.started_ms).order_by(runs.c.id.desc()).limit(RECENT_PASSES)
            )
        ).scalars()
    )
    hosts = [
        _host(row, late_ms, passes)
        for row in await conn.execute(
            select(
                s.id,
                s.name,
                s.first_read_ms,
                s.last_ok_ms,
                s.last_checked_ms,
                s.unreachable_since_ms,
            )
            .where(s.enabled)
            .order_by(s.id)
        )
    ]
    watched = streams.join(sources, s.id == st.source_id)
    # While its host is out of reach, the host stands for every service on it.
    unread = and_(
        s.enabled,
        s.unreachable_since_ms.is_(None),
        st.last_error.is_not(None),
        st.logs_available,
        ~st.ignored,
        ~st.gone,
    )
    services = [
        ServiceUnread(row.id, row.name, row.source)
        for row in await conn.execute(
            select(st.id, st.name, s.name.label("source"))
            .select_from(watched)
            .where(unread)
            .order_by(st.id)
            .limit(MOST_NAMED)
        )
    ]
    count = select(func.count()).select_from(watched)
    services_unread = (await conn.execute(count.where(unread))).scalar_one()
    ignored = (await conn.execute(count.where(s.enabled, st.ignored, ~st.gone))).scalar_one()
    found = {host.why for host in hosts}
    order: tuple[HostWhy, ...] = ("host", "late")
    why: HostWhy | Literal["service"] | None = next((w for w in order if w in found), None)
    if why is None and services_unread:
        why = "service"
    if why is None and "checks" in found:
        why = "checks"
    return Watching(
        "ok" if why is None else "trouble",
        why,
        min((host.read_ms for host in hosts if host.read_ms is not None), default=None),
        hosts,
        services,
        services_unread,
        ignored,
    )


async def _judging(
    conn: AsyncConnection, now_ms: int, state: str, reason: str | None, preset: str | None
) -> Judging:
    c = model_calls.c
    answered = (
        await conn.execute(select(func.max(c.at_ms)).where(c.job == "triage", c.outcome == "ok"))
    ).scalar()
    waits = await vitals.backlog(conn, now_ms)
    found: State = "ok"
    why: JudgingWhy | None = None
    if state == "dry_run":
        found, why = "chosen", "dry_run"
    elif state == "off" and reason == "no_provider" and preset is None:
        found, why = "chosen", "no_model"
    elif state == "off":
        found, why = "trouble", "off"
    elif state == "failing" and waits.count:
        # With nothing waiting, one failed request has cost the owner nothing.
        found, why = "trouble", "failing"
    elif vitals.behind(waits, now_ms):
        found, why = "trouble", "backlog"
    return Judging(found, why, waits.count, waits.oldest_ms, answered)


async def _reaching(conn: AsyncConnection, *, dry_run: bool) -> Reaching:
    c, d, n = channels.c, deliveries.c, notifications.c
    taking = (
        await conn.execute(select(c.id, c.name).where(c.enabled, c.alerts).order_by(c.id))
    ).all()
    ids = [row.id for row in taking]
    sent: dict[int, int] = {
        row.channel_id: row.at_ms
        for row in await conn.execute(
            select(d.channel_id, func.max(d.sent_ms).label("at_ms"))
            .where(d.channel_id.in_(ids), d.status == "sent")
            .group_by(d.channel_id)
        )
    }
    since: dict[int, int] = {}
    errors: dict[int, str | None] = {}
    for row in await conn.execute(
        select(d.channel_id, d.last_attempt_ms, d.error, n.created_ms)
        .select_from(deliveries.join(notifications, n.id == d.notification_id))
        .where(
            d.channel_id.in_(ids),
            or_(
                d.status == "failed",
                and_(d.status.in_(("pending", "sending")), d.attempts >= FAILED_TRIES),
            ),
        )
        .order_by(d.last_attempt_ms, d.id)
    ):
        # A message sent since shows that the channel works again.
        if (row.last_attempt_ms or 0) > sent.get(row.channel_id, 0):
            since[row.channel_id] = min(since.get(row.channel_id, row.created_ms), row.created_ms)
            errors[row.channel_id] = row.error
    found = [
        ChannelReach(row.id, row.name, sent.get(row.id), since.get(row.id), errors.get(row.id))
        for row in taking
    ]
    state: State = "ok"
    why: ReachingWhy | None = None
    if dry_run:
        state, why = "chosen", "dry_run"
    elif not found:
        state, why = "chosen", "no_channel"
    elif len(since) == len(found):
        state, why = "trouble", "failing"
    elif since:
        why = "partly"
    return Reaching(
        state,
        why,
        max(sent.values(), default=None),
        min(since.values(), default=None),
        found,
    )
