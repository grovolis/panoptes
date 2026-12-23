"""Whether an issue the owner resolved has stayed away, and what says so.

Worked out as the issue is read, and never "fixed": not seeing a problem says something only while
what it is about is read and has been at work since."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import ignore_rules, issues, streams
from panoptes.store import routines
from panoptes.store.fixes import read_fixes
from panoptes.store.reading import Unread, read_reading

# What a `holding` rests on, what a `waiting` still wants, or why it is `unknown`.
On = Literal["logged", "ran", "checked", "silent", "not_run", "not_checked", "ignored"] | Unread
_JUDGED = ("ok", "late")


@dataclass(frozen=True)
class Hold:
    state: Literal["holding", "waiting", "unknown"]
    on: On
    # When the owner resolved it.
    since_ms: int
    # When what it is about was last read.
    read_ms: int | None
    # The routine's name, and how often it has run since, where it rests on one.
    routine: str | None = None
    runs: int = 0


async def read_hold(conn: AsyncConnection, issue_id: int) -> Hold | None:
    """None unless the issue is resolved, and by the owner."""
    if not (await read_fixes(conn, issue_id)).may_write:
        return None
    i, r = issues.c, ignore_rules.c
    row = (
        await conn.execute(
            select(
                i.kind,
                i.key,
                i.stream_id,
                i.resolved_ms,
                streams.c.last_event_ms,
                exists()
                .where(r.kind == "fingerprint", r.stream_id == i.stream_id, r.value == i.key)
                .label("ruled"),
            )
            .select_from(issues.outerjoin(streams, streams.c.id == i.stream_id))
            .where(i.id == issue_id)
        )
    ).one()
    reading = await read_reading(conn, issue_id)
    if reading is None:
        return None
    since, read = row.resolved_ms, reading.read_ms
    if reading.why is not None:
        return Hold("unknown", reading.why, since, read)
    log = row.kind == "log"
    if log and row.ruled:
        # A rule keeps the pattern from being seen, so not seeing it says nothing.
        return Hold("unknown", "ignored", since, read)
    routine = None if row.stream_id is None else await routines.for_stream(conn, row.stream_id)
    if routine is not None and (
        log or row.key.removeprefix("obs:") in routines.observation_keys(routine.id)
    ):
        found = (await routines.runs_since(conn, [routine.id], 0))[routine.id]
        ran = sum(
            one.state in _JUDGED and one.start_ms is not None and one.start_ms > since
            for one in found
        )
        if ran:
            return Hold("holding", "ran", since, read, routine.name, ran)
        return Hold("waiting", "not_run", since, read, routine.name)
    if log:
        if (row.last_event_ms or 0) > since:
            return Hold("holding", "logged", since, read)
        return Hold("waiting", "silent", since, read)
    if (read or 0) > since:
        return Hold("holding", "checked", since, read)
    return Hold("waiting", "not_checked", since, read)
