"""What a pass asked for from an issue's page found of that issue."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, runs
from panoptes.store.reading import read_reading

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
    no such issue. An issue it did not see is `not_seen` only where what it is about was read to
    the end, and `not_read` otherwise."""
    i, r = issues.c, runs.c
    row = (
        await conn.execute(
            # A row has a method of the column's own name.
            select(i.kind, i.last_seen_ms, i.count.label("sightings")).where(i.id == issue_id)
        )
    ).first()
    reading = await read_reading(conn, issue_id)
    if row is None or reading is None:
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
    read = reading.why is None and (reading.read_ms or 0) >= began
    if row.kind == "log":
        # A run counts the logs it did not read to their end without naming them, so with any
        # such log this one may be among them.
        read = read and not run.truncated_streams
    state: State = "seen" if row.last_seen_ms >= began else "not_seen" if read else "not_read"
    return Check(state, run.finished_ms or began, row.sightings)
