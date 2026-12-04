"""What the hub handled in the overview's 24 hours: each alert it sent, with the issues the alert
concerned and whether they have resolved since, and the windows of maintenance that explained
what began and stopped. It reads only what the notifier and the passes stored."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    deliveries,
    issues,
    notification_issues,
    notifications,
    sources,
    streams,
)
from panoptes.store.activity import HOURS, first_hour
from panoptes.store.maintenance import WindowView, read_windows
from panoptes.store.views import Ref

# The most alerts listed, the newest kept: the hourly cap keeps a day well under it.
MAX_ALERTS = 50


@dataclass(frozen=True)
class AlertedIssue:
    id: int
    title: str
    # The model's name for the problem, so shown only as text.
    topic: str | None
    kind: str
    status: str
    resolved_ms: int | None
    # `sent`, or `cool_down` for an issue the message covered without alerting on it.
    role: str
    source: Ref
    stream: Ref | None


@dataclass(frozen=True)
class Alert:
    id: int
    at_ms: int
    # Its first delivery, None while none has gone.
    sent_ms: int | None
    issues: Sequence[AlertedIssue]


@dataclass(frozen=True)
class Handled:
    first_hour_ms: int
    hours: int
    alerts: Sequence[Alert]
    windows: Sequence[WindowView]


async def _alerts(conn: AsyncConnection, since_ms: int) -> list[Alert]:
    n, d = notifications.c, deliveries.c
    sent = (
        select(func.min(d.sent_ms))
        .where(d.notification_id == n.id, d.status == "sent")
        .scalar_subquery()
    )
    rows = (
        await conn.execute(
            select(n.id, n.created_ms, sent.label("sent_ms"))
            .where(n.kind == "alert", n.created_ms >= since_ms)
            .order_by(n.created_ms.desc(), n.id.desc())
            .limit(MAX_ALERTS)
        )
    ).all()
    ni, i = notification_issues.c, issues.c
    found = await conn.execute(
        select(
            ni.notification_id,
            ni.role,
            i.id,
            i.title,
            i.topic,
            i.kind,
            i.status,
            i.resolved_ms,
            sources.c.id.label("source_id"),
            sources.c.name.label("source_name"),
            streams.c.id.label("stream_id"),
            streams.c.name.label("stream_name"),
        )
        .select_from(
            notification_issues.join(issues, i.id == ni.issue_id)
            .join(sources, sources.c.id == i.source_id)
            .outerjoin(streams, streams.c.id == i.stream_id)
        )
        .where(ni.notification_id.in_([row.id for row in rows]))
        # What the alert was sent for first, then what it covered.
        .order_by(ni.notification_id, ni.role.desc(), i.id)
    )
    by_alert: dict[int, list[AlertedIssue]] = {}
    for r in found:
        by_alert.setdefault(r.notification_id, []).append(
            AlertedIssue(
                id=r.id,
                title=r.title,
                topic=r.topic or None,
                kind=r.kind,
                status=r.status,
                resolved_ms=r.resolved_ms,
                role=r.role,
                source=Ref(r.source_id, r.source_name),
                stream=None if r.stream_id is None else Ref(r.stream_id, r.stream_name),
            )
        )
    return [Alert(row.id, row.created_ms, row.sent_ms, by_alert.get(row.id, [])) for row in rows]


async def read_handled(conn: AsyncConnection, *, now_ms: int) -> Handled:
    since_ms = first_hour(now_ms, HOURS)
    windows = await read_windows(conn, now_ms=now_ms, hours=HOURS)
    return Handled(
        first_hour_ms=since_ms,
        hours=HOURS,
        alerts=await _alerts(conn, since_ms),
        windows=[w for w in windows if w.end_ms >= since_ms],
    )
