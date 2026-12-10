"""The windows of lines kept around the first line of each beginning of a log issue: writing one
when an issue begins, adding the lines later batches bring while it is open, and reading them."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_windows
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import LogEvent
from panoptes.pipeline.windows import AFTER, AFTER_BYTES, KEEP, OPEN_MS, Cut, Line, more


@dataclass(frozen=True)
class Window:
    onset_ms: int
    lines: list[Line]
    # Where in `lines` the line the issue began with is.
    trigger: int


async def add(
    conn: AsyncConnection, issue_id: int, stream_id: int, onset_ms: int, cut: Cut, now_ms: int
) -> None:
    """Keep a beginning's window, and only the issue's newest `KEEP`."""
    trigger_ms = cut.lines[cut.before][0]
    await conn.execute(
        insert(issue_windows).values(
            issue_id=issue_id,
            stream_id=stream_id,
            onset_ms=onset_ms,
            lines=[list(line) for line in cut.lines],
            before=cut.before,
            after=cut.after,
            last_ms=cut.last_ms,
            open_until_ms=None if cut.full else trigger_ms + OPEN_MS,
            created_ms=now_ms,
        )
    )
    c = issue_windows.c
    newest = select(c.id).where(c.issue_id == issue_id).order_by(c.id.desc()).limit(KEEP)
    await conn.execute(delete(issue_windows).where(c.issue_id == issue_id, c.id.not_in(newest)))


async def extend(
    conn: AsyncConnection,
    stream_id: int,
    head: Sequence[LogEvent],
    redactor: Redactor,
    now_ms: int,
) -> None:
    """Add a batch's first events to the stream's open windows, and close those that are full or
    past the time they may take lines."""
    c = issue_windows.c
    rows = await conn.execute(
        select(c.id, c.lines, c.before, c.after, c.last_ms, c.open_until_ms).where(
            c.stream_id == stream_id, c.open_until_ms.is_not(None)
        )
    )
    for row in rows.all():
        lines = _lines(row.lines)
        used = sum(len(text.encode("utf-8")) for _, text in lines[row.before + 1 :])
        added = more(
            redactor,
            head,
            after_ms=row.last_ms,
            until_ms=row.open_until_ms,
            room=AFTER - row.after,
            room_bytes=AFTER_BYTES - used,
        )
        closed = added.full or now_ms >= row.open_until_ms
        if not added.lines and not closed:
            continue
        await conn.execute(
            update(issue_windows)
            .where(c.id == row.id)
            .values(
                lines=[list(line) for line in [*lines, *added.lines]],
                after=row.after + len(added.lines),
                last_ms=added.last_ms if added.last_ms is not None else row.last_ms,
                open_until_ms=None if closed else row.open_until_ms,
            )
        )


async def for_issue(conn: AsyncConnection, issue_id: int, limit: int = KEEP) -> list[Window]:
    """The issue's windows, newest first."""
    c = issue_windows.c
    rows = await conn.execute(
        select(c.onset_ms, c.lines, c.before)
        .where(c.issue_id == issue_id)
        .order_by(c.id.desc())
        .limit(limit)
    )
    return [Window(row.onset_ms, _lines(row.lines), row.before) for row in rows]


def _lines(stored: Any) -> list[Line]:
    return [(int(at), str(text)) for at, text in stored] if isinstance(stored, list) else []
