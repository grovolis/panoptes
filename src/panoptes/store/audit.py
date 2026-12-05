"""The record of what programs did through the MCP server: each call and refusal, by grant, tool,
target, result size and outcome, never with free text, so that the record itself carries nothing
a program sent or a log said."""

from dataclasses import dataclass

from sqlalchemy import case, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import mcp_audit

KEEP_MS = 90 * 86_400_000
MAX_ROWS = 10_000


@dataclass(frozen=True)
class Entry:
    grant_id: int | None
    tool: str
    target: str | None
    result_bytes: int | None
    outcome: str
    error_code: str | None
    at_ms: int


async def record(conn: AsyncConnection, entry: Entry) -> None:
    """Keeps `entry`, then holds the record to its age and its ceiling: past the ceiling the
    oldest refusals go first, since a program refused over and over is how the record would
    otherwise push out the calls that did something."""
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
    # Never the row just kept: it is the newest, and a full record of calls must still show it.
    oldest = (
        select(a.id)
        .where(a.id != added)
        .order_by(case((a.outcome == "ok", 1), else_=0), a.id)
        .limit(over)
    )
    await conn.execute(delete(mcp_audit).where(a.id.in_(oldest)))
