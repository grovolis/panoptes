"""What the server records of each call, in Panoptes's own words only: the tool by its registered
name, the target as the ids the call was validated to carry, the size of what was sent and how it
ended. A name a program made up, its arguments and every text of a result stay out of it."""

from typing import Any, Literal, get_args

from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.mcp.models import ErrorCode, check_opaque
from panoptes.mcp.present import size_of
from panoptes.store.audit import Entry, record
from panoptes.store.grants import Grant

__all__ = [
    "AT_THE_GATE",
    "PROMPT_IN_AUDIT",
    "RESOURCE_IN_AUDIT",
    "UNKNOWN_TOOL",
    "Outcome",
    "audit",
]

# `invalid` for arguments a tool's own model refused, `unknown` for a tool that does not exist,
# `failed` for a tool that raised: none of them has a refusal's code.
Outcome = Literal["ok", "refused", "invalid", "unknown", "failed"]
# In place of the name a program asked for, which is its own text.
UNKNOWN_TOOL = "unknown"
# In place of a tool for a request the gate refused before its body, and so its tool, was read.
AT_THE_GATE = "mcp"
# A read of a resource or a prompt, by its method, the resource or prompt being its target.
RESOURCE_IN_AUDIT = "resources/read"
PROMPT_IN_AUDIT = "prompts/get"
# Their calls say least of what a program did, so the record lets them go first when full. A read
# of logs is not among them: what a program read of them is kept as long as its acts.
READS = frozenset({"overview", "list_issues", "get", "doctor", RESOURCE_IN_AUDIT, PROMPT_IN_AUDIT})
_CODES = frozenset(get_args(ErrorCode))


async def audit(
    engine: AsyncEngine,
    *,
    grant: Grant,
    tool: str,
    outcome: Outcome,
    now_ms: int,
    target: str | None = None,
    result: CallToolResult | None = None,
    code: ErrorCode | None = None,
) -> None:
    """`code` is a refusal's when there is no result to read it from, as for the gate's."""
    async with engine.begin() as conn:
        await record(
            conn,
            Entry(
                grant_id=grant.id,
                tool=tool,
                target=_target(target),
                result_bytes=None if result is None else _size(result),
                outcome=outcome,
                error_code=code if result is None else _code(result),
                at_ms=now_ms,
            ),
            reads=READS,
        )


def _target(target: str | None) -> str | None:
    if target is None:
        return None
    try:
        return check_opaque(target)
    except ValueError:
        # A tool's own words for what it was asked about; one that is not opaque is a bug, and
        # the record keeps nothing rather than whatever it holds.
        return None


def _size(result: CallToolResult) -> int:
    summary = "".join(part.text for part in result.content if isinstance(part, TextContent))
    return size_of(result.structured_content or {}, summary)


def _code(result: CallToolResult) -> str | None:
    if not result.is_error:
        return None
    structured: dict[str, Any] = result.structured_content or {}
    code = structured.get("code")
    return code if code in _CODES else None
