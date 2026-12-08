"""The first look: once a host's first read is judged, the one message that tells the owner what
was already wrong when Panoptes started watching it, made once for each host.

A host's baseline is what its first read found, and what had begun by then (`issues.baseline`).
It is due once every baseline issue still open has a verdict, or an hour after the first read
ended, whichever comes first, so that a model that is slow or capped does not hold it back for
long; what is still being judged then goes to the digest. An issue already sent in an alert, as a
hard rule is, or waiting in the queue for one, is not told again.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    alert_queue,
    deliveries,
    issues,
    notification_issues,
    notifications,
    sources,
    streams,
)

# How long after the first read the first look waits for its verdicts.
WAIT_MS = 60 * 60 * 1000
# The issues the message names that need the owner, past which they are counted.
MAX_NEEDS = 50

_RESOLVED = "resolved"


@dataclass(frozen=True)
class LookedIssue:
    id: int
    # The verdict's summary, empty when there is none.
    summary: str
    title: str
    # The stream it is on, or the host's own name for one of the host as a whole.
    where: str


@dataclass(frozen=True)
class FirstLook:
    source_id: int
    name: str
    # The baseline issues whose verdict is alert, the most serious first.
    needs: tuple[LookedIssue, ...]
    # How many more of the baseline can wait for the digest, were judged noise, and are still
    # without a verdict.
    digest: int
    ignore: int
    judging: int
    # The issues named in `needs` and those past `MAX_NEEDS`, all of which the message covers.
    more: int = 0
    # How many of the baseline an alert has told or is about to, which the message does not
    # repeat but which stop it saying that the host looked healthy.
    alerted: int = 0


def _told() -> Any:
    """Whether the issue has been sent in an alert already, or waits in the queue for one. An
    alert made while no channel took alerts went nowhere, and told the owner nothing."""
    n, ni, d = notifications.c, notification_issues.c, deliveries.c
    sent = exists().where(
        ni.issue_id == issues.c.id,
        ni.role == "sent",
        ni.notification_id == n.id,
        n.kind == "alert",
        exists().where(d.notification_id == n.id),
    )
    return or_(sent, exists().where(alert_queue.c.issue_id == issues.c.id))


def _open_baseline(source_id: int, now_ms: int) -> tuple[Any, ...]:
    """The baseline issues still open and not muted: a muted one is the owner's already, and is
    told of no more than its alert would be."""
    i = issues.c
    return (
        i.source_id == source_id,
        i.baseline,
        i.status != _RESOLVED,
        or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
    )


def _baseline(source_id: int, now_ms: int) -> tuple[Any, ...]:
    """The baseline issues the first look tells: those still open and not muted that no alert
    has told."""
    return (*_open_baseline(source_id, now_ms), ~_told())


async def due_first_looks(conn: AsyncConnection, now_ms: int) -> list[int]:
    """The hosts turned on whose first look is owed now, oldest first read first."""
    i, s = issues.c, sources.c
    judging = exists().where(
        i.source_id == s.id,
        i.baseline,
        i.status != _RESOLVED,
        i.severity.is_(None),
        # A muted issue is settled without a verdict, and would otherwise hold the look back.
        or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
    )
    rows = await conn.execute(
        select(s.id)
        .where(
            s.enabled,
            s.first_read_ms.is_not(None),
            s.first_look_ms.is_(None),
            or_(~judging, s.first_read_ms + WAIT_MS <= now_ms),
        )
        .order_by(s.first_read_ms, s.id)
    )
    return [int(source_id) for source_id in rows.scalars()]


async def read_first_look(conn: AsyncConnection, source_id: int, now_ms: int) -> FirstLook | None:
    """What the host's first look tells, or None when there is no such host."""
    name = await conn.scalar(select(sources.c.name).where(sources.c.id == source_id))
    if name is None:
        return None
    i = issues.c
    of_baseline = _baseline(source_id, now_ms)
    counts = dict(
        (
            await conn.execute(
                select(func.coalesce(i.severity, ""), func.count())
                .where(*of_baseline)
                .group_by(func.coalesce(i.severity, ""))
            )
        ).all()
    )
    total_needs = int(counts.get("alert", 0))
    rows = await conn.execute(
        select(
            i.id,
            i.title,
            func.coalesce(func.json_extract(i.verdict, "$.summary"), "").label("summary"),
            streams.c.name.label("stream"),
        )
        .outerjoin(streams, streams.c.id == i.stream_id)
        .where(*of_baseline, i.severity == "alert")
        # Hard rules, then by level, then the loudest, as a need is ranked.
        .order_by(
            i.hard_rule.desc(),
            func.coalesce(i.level, 0).desc(),
            i.count.desc(),
            i.id,
        )
        .limit(MAX_NEEDS)
    )
    needs = tuple(
        LookedIssue(
            row.id,
            row.summary if isinstance(row.summary, str) else "",
            row.title,
            row.stream or name,
        )
        for row in rows
    )
    alerted = await conn.scalar(
        select(func.count()).select_from(issues).where(*_open_baseline(source_id, now_ms), _told())
    )
    return FirstLook(
        source_id=source_id,
        name=name,
        needs=needs,
        digest=int(counts.get("digest", 0)),
        ignore=int(counts.get("ignore", 0)),
        judging=int(counts.get("", 0)),
        more=max(0, total_needs - len(needs)),
        alerted=int(alerted or 0),
    )


async def mark_first_look(conn: AsyncConnection, source_id: int, now_ms: int) -> None:
    await conn.execute(
        update(sources)
        .where(and_(sources.c.id == source_id, sources.c.first_look_ms.is_(None)))
        .values(first_look_ms=now_ms)
    )
