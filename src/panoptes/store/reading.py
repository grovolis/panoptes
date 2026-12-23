"""Whether what an issue is about is being read, which is what makes not seeing it mean anything.

A pass ends whole though a host was out of reach, was lost on the way after its streams were
listed, or answered without its own checks, and though one stream's log could not be read."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, sources, streams

# `off`: the owner turned the host off; `host`: it is out of reach; `checks`: it answers, but its
# own checks were not read; `gone`: the service is no longer on it; `skipped`: the service is
# ignored or keeps no log Panoptes can read; `service`: reading it failed.
Unread = Literal["off", "host", "checks", "gone", "skipped", "service"]

# The one finding of a host that its being reached settles.
_UNREACHABLE = "obs:unreachable"


@dataclass(frozen=True)
class Reading:
    # When a pass last read it, None when none has.
    read_ms: int | None
    # Why it is not being read, None while it is.
    why: Unread | None


async def read_reading(conn: AsyncConnection, issue_id: int) -> Reading | None:
    """Of what the issue is about: its stream, or its host's own checks. None where there is no
    such issue."""
    i, s, st = issues.c, sources.c, streams.c
    row = (
        await conn.execute(
            select(
                i.kind,
                i.key,
                i.stream_id,
                s.enabled,
                s.last_ok_ms,
                s.last_checked_ms,
                s.unreachable_since_ms,
                st.last_listed_ms,
                st.last_error,
                st.gone,
                st.logs_available,
                st.ignored,
            )
            .select_from(
                issues.join(sources, s.id == i.source_id).outerjoin(streams, st.id == i.stream_id)
            )
            .where(i.id == issue_id)
        )
    ).first()
    if row is None:
        return None
    if not row.enabled:
        return Reading(row.last_ok_ms, "off")
    if row.unreachable_since_ms is not None:
        return Reading(row.last_ok_ms, "host")
    if row.stream_id is None:
        if row.key == _UNREACHABLE:
            return Reading(row.last_ok_ms, None)
        behind = (row.last_checked_ms or 0) < (row.last_ok_ms or 0)
        return Reading(row.last_checked_ms, "checks" if behind else None)
    why: Unread | None = None
    if row.gone:
        why = "gone"
    elif row.ignored or (row.kind == "log" and not row.logs_available):
        why = "skipped"
    elif row.last_error is not None:
        why = "service"
    return Reading(min(row.last_listed_ms, row.last_ok_ms or 0) or None, why)
