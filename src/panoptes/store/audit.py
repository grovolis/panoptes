"""The record of what programs did through the MCP server: each call and refusal, by grant, tool,
target, result size and outcome, never with free text, so that the record itself carries nothing
a program sent or a log said."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, case, delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import mcp_audit

# The record's tool names that are not tools: a read of a resource or a prompt, by its method, the
# resource or prompt being its target; a grant a program ended itself; and the authorisation
# server's steps, a code exchanged or presented again and a refresh.
RESOURCE_IN_AUDIT = "resources/read"
PROMPT_IN_AUDIT = "prompts/get"
REVOKE = "revoke"
OAUTH_TOKEN = "oauth/token"  # noqa: S105  (a path)
OAUTH_REFRESH = "oauth/refresh"
# The target of an exchange, which names no thing of the hub's: never the code itself.
CODE = "code"
# Why the authorisation server refused, ending the grant: a code presented again, and a refresh
# token used again.
REPLAYED = "replayed"
REUSED = "reused"
# The calls that say least of what a program did, which the record lets go first when it is full:
# reads, and the hourly refresh of a connector. A read of logs is not among them: what a program
# read of them is kept as long as its acts.
READS = frozenset(
    {"overview", "list_issues", "get", "doctor", RESOURCE_IN_AUDIT, PROMPT_IN_AUDIT, OAUTH_REFRESH}
)

KEEP_MS = 90 * 86_400_000
MAX_ROWS = 10_000
# Refusals and calls are kept apart, so that a flood of either never pushes out the other.
MAX_REFUSALS = 1_000
MAX_CALLS = MAX_ROWS - MAX_REFUSALS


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
    (anything but `ok`) to `MAX_REFUSALS`, those of the grant with the most going first, `busy`
    before the others, the oldest first; calls to `MAX_CALLS`, the oldest of the tools in `reads`
    first, which say least. Never the row just kept."""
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
        await _hold(
            conn,
            bucket=called,
            most=MAX_CALLS,
            added=added,
            order=[case((a.tool.in_(list(reads)), 0), else_=1)],
        )
    else:
        # The grant with the most refusals loses its own first, so that one flooding the record
        # cannot push out another grant's. Counted once, by grant, rather than for each row.
        refused = a.outcome != "ok"
        counts = (
            select(a.grant_id, func.count().label("held"))
            .where(refused)
            .group_by(a.grant_id)
            .subquery()
        )
        held = (
            select(counts.c.held)
            .where(counts.c.grant_id.is_not_distinct_from(a.grant_id))
            .scalar_subquery()
        )
        await _hold(
            conn,
            bucket=refused,
            most=MAX_REFUSALS,
            added=added,
            order=[held.desc(), case((a.error_code == "busy", 0), else_=1)],
        )


async def _hold(
    conn: AsyncConnection,
    *,
    bucket: ColumnElement[bool],
    most: int,
    added: int,
    order: list[ColumnElement[Any]],
) -> None:
    """Holds the rows of one bucket to `most`, those first in `order` going first and the oldest
    among them, never the row just kept."""
    a = mcp_audit.c
    over = (await conn.execute(select(func.count()).where(bucket))).scalar_one() - most
    if over <= 0:
        return
    oldest = select(a.id).where(bucket, a.id != added).order_by(*order, a.id).limit(over)
    await conn.execute(delete(mcp_audit).where(a.id.in_(oldest)))


async def recent(conn: AsyncConnection, grant_id: int, limit: int) -> list[Entry]:
    """A grant's latest calls and refusals, the newest first."""
    a = mcp_audit.c
    rows = await conn.execute(
        select(a.grant_id, a.tool, a.target, a.result_bytes, a.outcome, a.error_code, a.at_ms)
        .where(a.grant_id == grant_id)
        .order_by(a.at_ms.desc(), a.id.desc())
        .limit(limit)
    )
    return [Entry(**row._mapping) for row in rows]
