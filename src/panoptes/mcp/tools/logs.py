"""`read_logs`, under `logs`: a stream's recent lines, read from its source as the logs view reads
them, through the same read, redaction and judging, and folded by pattern.

Nothing read here is stored. A read takes one of the hub's two read slots, shared with the logs
view, while it reads, and one of programs' own two while it reads and is processed; what joining,
redacting, folding and cutting may spend of a worker thread's time is bounded, the oldest lines
going first.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Annotated, cast

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from panoptes.api import logs as view
from panoptes.auth.grants import Scope
from panoptes.mcp.models import (
    Became,
    ErrorCode,
    LogLevel,
    LogLine,
    Logs,
    LogText,
    Refusal,
    Result,
)
from panoptes.mcp.present import ELLIPSIS, LOGS_BYTES, Presentation
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.mcp.tools.read import hub_zone, iso
from panoptes.pipeline.types import Level

__all__ = ["LOG_TOOLS"]

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
# Each line is cut to this once redacted whole, so that a secret is gone before any cut.
LINE_BYTES = 1024
# This thread's time that joining, redacting and hiding one read may spend.
PROCESS_CPU_S = 2.0
_MAX_MS = 2**53
_MS = 1_000_000
_LEVELS: dict[int, LogLevel] = {
    Level.DEBUG: "debug",
    Level.INFO: "info",
    Level.WARNING: "warning",
    Level.ERROR: "error",
    Level.CRITICAL: "critical",
}
_BECAME: frozenset[str] = frozenset({"ignored", "issue", "harmless", "new", "known"})

_DOWN = "The stream's source could not be reached. Try again later."
_SLOW = "Reading these logs took too long. Ask for a shorter period."
# Panoptes's own sentences for the view's refusals: a source's own words, which the view shows the
# owner, may name an address.
_REFUSALS: dict[view.Refused, tuple[ErrorCode, str]] = {
    "no_stream": ("not_found", "There is no stream {stream}."),
    "gone": ("not_found", "Stream {stream}'s container no longer exists."),
    "no_logs": ("not_found", "Stream {stream}'s logs are not read."),
    "no_live": ("invalid", "Stream {stream} cannot be read live."),
    # Turned off by the owner, or not opened: no use trying again soon.
    "not_reading": ("not_found", "Stream {stream}'s source is not read now."),
    "busy": ("busy", view.TOO_MANY),
    "slow": ("busy", _SLOW),
    "down": ("busy", _DOWN),
}


class LogArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    stream: Annotated[StrictInt, Field(ge=1, le=_MAX_MS)]
    # From when, in milliseconds since the epoch: 15 minutes ago by default, 7 days at most.
    since: Annotated[StrictInt, Field(ge=0, le=_MAX_MS)] | None = None
    grep: Annotated[StrictStr, Field(min_length=1, max_length=view.MAX_FILTER_CHARS)] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT


async def read_logs(call: ToolCall) -> Result:
    args = cast(LogArguments, call.arguments)
    # Its own two at once, held while a read is processed as well as while it is read, so that
    # programs cannot keep more than two reads' worth of reading and redacting going; refused, not
    # queued. The page's two are never taken, so an assistant cannot refuse the owner.
    slots: asyncio.Semaphore = call.state.mcp_log_reads
    if slots.locked():
        return Refusal(code="busy", detail=view.TOO_MANY)
    async with slots:
        return await _read(call, args)


async def _read(call: ToolCall, args: LogArguments) -> Result:
    now_ms = call.now_ms
    asked = now_ms - view.DEFAULT_WINDOW_MS if args.since is None else args.since
    from_ms = min(max(asked, now_ms - view.MAX_RANGE_MS), now_ms)
    # Each whole event is shown as the server will show it before it is cut, and `grep` is
    # matched against that, so that a search finds only what it may be shown: never a secret
    # redacted from it, nor under Strict a name it is shown as an alias.
    shown = call.presentation
    try:
        read = await view.read_stream(
            call.state,
            args.stream,
            since_ns=from_ms * _MS - 1,
            until_ns=None,
            query=args.grep or "",
            new_from_ms=from_ms,
            view=shown.clean,
            cpu_s=PROCESS_CPU_S,
            page=False,
        )
    except view.LogsRefused as refused:
        code, detail = _REFUSALS[refused.reason]
        return Refusal(code=code, detail=detail.format(stream=args.stream))
    # Folding and cutting clean text too, so off the event loop and within what the read left of
    # its time.
    left = max(0.0, PROCESS_CPU_S - read.cpu_used_s)
    lines, omitted, spent = await asyncio.to_thread(_folded, read, args.limit, shown, left)
    async with call.state.engine.connect() as conn:
        zone = await hub_zone(conn)
    return Logs(
        stream_id=args.stream,
        host_id=read.source_id,
        from_ms=from_ms,
        from_at=iso(from_ms, zone),
        to_ms=now_ms,
        to_at=iso(now_ms, zone),
        matched=len(read.found),
        lines=lines,
        omitted=omitted,
        read_cut=read.cut or read.skipped,
        spent=read.spent or spent,
    )


def _folded(
    read: view.StreamRead, limit: int, shown: Presentation, cpu_s: float
) -> tuple[list[LogLine], int, bool]:
    """The newest `limit` patterns' lines, newest first, how many patterns were left out, and
    whether `cpu_s` of this thread's time ran out before all were made."""
    began = time.thread_time()
    # Each pattern's lines in the read: how many, the first and the newest.
    patterns: dict[str, list[int]] = {}
    for index, line in enumerate(read.found):
        held = patterns.setdefault(line.shape.fingerprint, [0, line.ts_ns, index])
        held[0] += 1
        held[2] = index
    newest = sorted(patterns.values(), key=lambda held: held[2], reverse=True)
    lines: list[LogLine] = []
    spent = False
    for count, first_ns, index in newest[:limit]:
        if time.thread_time() - began > cpu_s:
            spent = True
            break
        lines.append(_line(read, count, first_ns, index, shown))
    return lines, len(newest) - len(lines), spent


def _cut(text: str, clean: Callable[[str], str]) -> str:
    """`text`, already shown as cleaned whole, cut so that it stays within `LINE_BYTES` once the
    server cleans it again, since a cut can leave an end that redaction reads anew. Only the
    piece kept is cleaned again, never the whole."""
    piece = text if len(text.encode()) <= LINE_BYTES else _within(text, LINE_BYTES)
    limit = LINE_BYTES
    while len((again := clean(piece)).encode()) > LINE_BYTES and limit > 0:
        limit -= 64
        piece = _within(again, limit)
    return piece


def _within(text: str, limit: int) -> str:
    room = limit - len(ELLIPSIS.encode())
    return text.encode()[: max(0, room)].decode(errors="ignore") + ELLIPSIS


def _line(
    read: view.StreamRead, count: int, first_ns: int, index: int, shown: Presentation
) -> LogLine:
    line, made = read.found[index], read.made[index]
    text = _cut(line.shown, shown.clean)
    became = made.get("kind")
    return LogLine(
        # The grant's own alias of the fingerprint, which is an unkeyed hash of the host, the
        # stream's key and the line's shape: sent as it is, it would let a guess of a stream's
        # name hidden under Strict be checked offline.
        pattern=shown.aliases.alias("pattern", line.shape.fingerprint),
        count=count,
        first_ms=first_ns // _MS,
        last_ms=line.ts_ns // _MS,
        level=None if line.level is None else _LEVELS.get(line.level),
        stderr=line.stderr,
        became=cast(Became, became if became in _BECAME else "known"),
        issue_id=made.get("issue"),
        rule_id=made.get("rule"),
        truncated=text != line.shown,
        untrusted=LogText(origin="log", text=text),
    )


LOG_TOOLS = (
    ToolSpec(
        name="read_logs",
        scope=frozenset({Scope.READ, Scope.LOGS}),
        description=(
            "A stream's recent lines by its id, read from its source and redacted, newest first, "
            "repeats folded with counts: 20 by default, 100 at most, from `since` (ms since epoch; "
            "15 minutes ago by default, 7 days at most), holding `grep` when given."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "stream": {"type": "integer", "minimum": 1},
                "since": {"type": "integer", "minimum": 0},
                "grep": {"type": "string", "minLength": 1, "maxLength": view.MAX_FILTER_CHARS},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
            },
            "required": ["stream"],
            "additionalProperties": False,
        },
        # Open world, since it reads from the stream's source as it is called.
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
        results=(Logs,),
        budget=LOGS_BYTES,
        handler=read_logs,
        arguments=LogArguments,
        target=lambda args: f"stream:{args.stream}",
    ),
)
