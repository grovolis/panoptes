"""How much each source raised in a period and how the owner settled it, counted from the issues
and their events as they are stored, so that nothing is kept for it."""

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, sources, streams

PERIODS = (7, 30, 90)

_DAY_MS = 86_400_000
# What only the owner does to an issue. A `resolved` event is the owner's only when it says so,
# since the pipeline records one too when the quiet period ends.
_OWNER_EVENTS = ("muted", "unmuted", "pinned", "ignored", "reopened")
# Rank for `ignore < digest < alert`, the order of `triage.severity.Severity`.
_RANK = {"ignore": 0, "digest": 1, "alert": 2}


@dataclass(frozen=True)
class SourceNoise:
    source_id: int
    name: str
    kind: str
    raised: int = 0
    alerted: int = 0
    muted: int = 0
    ignored: int = 0
    pinned_down: int = 0
    resolved_untouched: int = 0


def _rank(value: sa.ColumnElement[str | None], missing: int) -> sa.ColumnElement[int]:
    return sa.case(*((value == name, rank) for name, rank in _RANK.items()), else_=missing)


def _flags(since_ms: int, now_ms: int) -> sa.Subquery:
    """One row for each issue first seen in the period that has events, saying which kinds of
    them it has. Only those issues are read, so that the cost follows the period and not all the
    history that is stored."""
    e = issue_events.c
    by_owner = sa.func.json_extract(e.detail, "$.by") == "owner"
    owner_acted = sa.or_(e.type.in_(_OWNER_EVENTS), sa.and_(e.type == "resolved", by_owner))

    def has(condition: sa.ColumnElement[bool]) -> sa.ColumnElement[int]:
        return sa.func.max(sa.case((condition, 1), else_=0))

    return (
        sa.select(
            e.issue_id.label("issue_id"),
            has(e.type == "alert_sent").label("alerted"),
            has(e.type == "muted").label("muted"),
            has(e.type == "ignored").label("ignored"),
            has(owner_acted).label("owner_acted"),
        )
        .where(
            e.issue_id.in_(
                sa.select(issues.c.id).where(
                    issues.c.first_seen_ms >= since_ms, issues.c.first_seen_ms <= now_ms
                )
            )
        )
        .group_by(e.issue_id)
        .subquery("flags")
    )


async def read_noise(
    conn: AsyncConnection, *, now_ms: int, days: int, keep_resolved_days: int
) -> list[SourceNoise]:
    """Every source, in id order, with the issues first seen in the last `days` days counted by
    how they ended up. The effective pin, the issue's or else its stream's, counts as pinning
    down when it ranks below the verdict's base, which is a digest for an issue with no verdict.
    An issue resolved more than `keep_resolved_days` ago has had its events pruned, so it is
    never counted as resolved untouched."""
    i = issues.c
    since_ms = now_ms - days * _DAY_MS
    f = _flags(since_ms, now_ms)
    flags = f.c
    base = _rank(sa.func.coalesce(sa.func.json_extract(i.verdict, "$.base"), "digest"), 1)
    # The issue's pin, else its stream's, as `severity.pinned` reads them. With neither, the
    # rank is the highest, which is never below a base.
    # A pin on trial is one Panoptes set alone and has not kept, so it is not the owner's
    # pinning down, and an issue it holds may still resolve untouched.
    stream_pin = sa.case((streams.c.pin_origin == "trial", None), else_=streams.c.pin)
    pinned_down = _rank(sa.func.coalesce(i.pin, stream_pin), 2) < base
    # A stream pin below the base is the owner's doing too, though it records no event on the
    # issue.
    untouched = sa.and_(
        i.status == "resolved",
        i.resolved_ms >= now_ms - keep_resolved_days * _DAY_MS,
        sa.func.coalesce(flags.owner_acted, 0) == 0,
        sa.not_(pinned_down),
    )

    def count(condition: sa.ColumnElement[bool]) -> sa.ColumnElement[int]:
        return sa.func.coalesce(sa.func.sum(sa.case((condition, 1), else_=0)), 0)

    in_period = sa.and_(
        i.source_id == sources.c.id,
        i.first_seen_ms >= since_ms,
        i.first_seen_ms <= now_ms,
    )
    result = await conn.execute(
        sa.select(
            sources.c.id,
            sources.c.name,
            sources.c.kind,
            sa.func.count(i.id),
            count(sa.func.coalesce(flags.alerted, 0) == 1),
            count(sa.func.coalesce(flags.muted, 0) == 1),
            count(sa.func.coalesce(flags.ignored, 0) == 1),
            count(pinned_down),
            count(untouched),
        )
        .select_from(
            sources.outerjoin(issues, in_period)
            .outerjoin(streams, streams.c.id == i.stream_id)
            .outerjoin(f, flags.issue_id == i.id)
        )
        .group_by(sources.c.id)
        .order_by(sources.c.id)
    )
    return [SourceNoise(*row) for row in result]
