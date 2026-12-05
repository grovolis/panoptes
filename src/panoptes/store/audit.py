"""The record of what programs did through the MCP server: each call and refusal, by grant, tool,
target, result size and outcome, never with free text, so that the record itself carries nothing
a program sent or a log said."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import and_, case, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import mcp_audit

KEEP_MS = 90 * 86_400_000
MAX_ROWS = 10_000
# The newest refusals are kept whatever else comes, so that a program refused over and over is
# still on the record however many calls follow.
KEEP_REFUSALS = 1_000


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
    """Keeps `entry`, then holds the record to its age and its ceiling. Past the ceiling the
    oldest calls of the tools in `reads` go first, which say least, then the oldest other calls,
    then the oldest refusals beyond the newest `KEEP_REFUSALS`; never the row just kept."""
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
    over = (await conn.execute(select(func.count()).select_from(mcp_audit))).scalar_one() - MAX_ROWS
    if over <= 0:
        return
    newest_refusals = (
        select(a.id).where(a.outcome != "ok").order_by(a.id.desc()).limit(KEEP_REFUSALS)
    )
    called = a.outcome == "ok"
    order = case((and_(called, a.tool.in_(list(reads))), 0), (called, 1), else_=2)
    oldest = (
        select(a.id)
        .where(a.id != added, a.id.not_in(newest_refusals))
        .order_by(order, a.id)
        .limit(over)
    )
    await conn.execute(delete(mcp_audit).where(a.id.in_(oldest)))
