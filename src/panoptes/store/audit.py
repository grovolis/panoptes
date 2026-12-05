"""The record of what programs did through the MCP server: each call and refusal, by grant, tool,
target, result size and outcome, never with free text, so that the record itself carries nothing
a program sent or a log said."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, case, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import mcp_audit

KEEP_MS = 90 * 86_400_000
MAX_ROWS = 10_000
# Refusals and calls are kept apart, so that a flood of either never pushes out the other.
MAX_REFUSALS = 1_000
MAX_CALLS = MAX_ROWS - MAX_REFUSALS
# The newest calls that changed something are kept whatever reads come after them.
KEEP_ACTS = 500


@dataclass(frozen=True)
class Entry:
    grant_id: int | None
    tool: str
    target: str | None
    result_bytes: int | None
    outcome: str
    error_code: str | None
    at_ms: int


async def record(conn: AsyncConnection, entry: Entry, *, reads: Collection[str] = ()) -> None:
    """Keeps `entry`, then holds the record to its age and its share of the ceiling: refusals
    (anything but `ok`) to `MAX_REFUSALS`, the oldest `busy` ones first; calls to `MAX_CALLS`,
    the oldest of the tools in `reads` first, which say least, and never the newest `KEEP_ACTS`
    of the others. Never the row just kept."""
    a = mcp_audit.c
    added = (
        await conn.execute(
            insert(mcp_audit)
            .values(
                grant_id=entry.grant_id,
                tool=entry.tool,
                target=entry.target,
                result_bytes=entry.result_bytes,
                outcome=entry.outcome,
                error_code=entry.error_code,
                at_ms=entry.at_ms,
            )
            .returning(a.id)
        )
    ).scalar_one()
    await conn.execute(delete(mcp_audit).where(a.at_ms < entry.at_ms - KEEP_MS))
    called = a.outcome == "ok"
    if entry.outcome == "ok":
        read = a.tool.in_(list(reads))
        newest_acts = select(a.id).where(called, ~read).order_by(a.id.desc()).limit(KEEP_ACTS)
        await _hold(
            conn,
            bucket=called,
            most=MAX_CALLS,
            added=added,
            order=case((read, 0), else_=1),
            spared=a.id.not_in(newest_acts),
        )
    else:
        await _hold(
            conn,
            bucket=~called,
            most=MAX_REFUSALS,
            added=added,
            order=case((a.error_code == "busy", 0), else_=1),
        )


async def _hold(
    conn: AsyncConnection,
    *,
    bucket: ColumnElement[bool],
    most: int,
    added: int,
    order: ColumnElement[int],
    spared: ColumnElement[bool] | None = None,
) -> None:
    """Holds the rows of one bucket to `most`, its oldest going first in `order`, never the row
    just kept nor any `spared` excludes."""
    a = mcp_audit.c
    over = (await conn.execute(select(func.count()).where(bucket))).scalar_one() - most
    if over <= 0:
        return
    kept = [a.id != added] if spared is None else [a.id != added, spared]
    oldest = select(a.id).where(bucket, *kept).order_by(order, a.id).limit(over)
    await conn.execute(delete(mcp_audit).where(a.id.in_(oldest)))
