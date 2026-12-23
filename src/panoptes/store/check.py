"""What a pass asked for from an issue's page found of that issue."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, runs, sources, streams

State = Literal["waiting", "seen", "not_seen", "not_read"]


@dataclass(frozen=True)
class Check:
    state: State
    # When the pass ended; None while none has.
    ended_ms: int | None
    # Every sighting of the issue so far, which the page sets against the count before it asked.
    count: int


async def read_check(conn: AsyncConnection, issue_id: int, since_ms: int) -> Check | None:
    """What the first pass begun at or after `since_ms` found of an issue, or None where there is
    no such issue. A pass ends whole though a host could not be reached, so an issue it did not
    see is `not_seen` only where its own service was read to the end, and `not_read`
    otherwise."""
    i, s, st, r = issues.c, sources.c, streams.c, runs.c
    row = (
        await conn.execute(
            select(
                i.kind,
                # A row has a method of the column's own name.
                i.count.label("sightings"),
                i.last_seen_ms,
                i.stream_id,
                s.last_ok_ms,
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
    # A run is recorded once it has ended, so one found here is over.
    run = (
        await conn.execute(
            select(r.started_ms, r.finished_ms, r.truncated_streams)
            .where(r.started_ms >= since_ms)
            .order_by(r.id)
            .limit(1)
        )
    ).first()
    if run is None:
        return Check("waiting", None, row.sightings)
    began = run.started_ms
    read = (row.last_ok_ms or 0) >= began
    if row.stream_id is not None:
        read = read and row.last_listed_ms >= began and row.last_error is None
        read = read and not row.gone and not row.ignored
        if row.kind == "log":
            # A run counts the logs it did not read to their end without naming them, so with any
            # such log this one may be among them.
            read = read and row.logs_available and not run.truncated_streams
    state: State = "seen" if row.last_seen_ms >= began else "not_seen" if read else "not_read"
    return Check(state, run.finished_ms or began, row.sightings)
