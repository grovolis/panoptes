"""A stream's recent logs, read from its source when asked, joined into events and redacted.

Nothing read here is stored: the source's own logs are the only copy.
"""

import asyncio
import heapq
from collections import deque
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.params import MAX_ID, path_id, whole_number
from panoptes.pipeline.normalise import KEY_BLOCK_LINES, may_be_inside_key, to_events
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import Level, LogEvent, RawLine
from panoptes.sources.base import ContainerGone, LogRead, Source, SourceUnreachable
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.views import log_target

NO_SUCH_STREAM = "No such stream."
CONTAINER_GONE = "This stream's container no longer exists."
NOT_READING = "Panoptes is not reading this stream's source now."
TOO_SLOW = "Reading these logs took too long. Choose a shorter range."
TOO_MANY = "Too many log reads at once. Try again in a moment."
NO_LIVE = (
    "Home Assistant's logs cannot be followed live, since many of their lines carry no time. "
    "Refresh to see newer entries."
)
# A live tail reads on by time, which a journal whose lines carry no time of their own cannot
# give: every poll would show its undated lines again.
_NO_LIVE_KINDS = frozenset({"home_assistant"})
# Each read streams from Docker and is parsed on the event loop, so a long range of a busy
# container is bounded in time, and only a few run at once.
READ_DEADLINE_S = 10.0
MAX_READS = 2
SLOT_WAIT_S = 1.0
DEFAULT_WINDOW_MS = 15 * 60_000
MAX_RANGE_MS = 7 * 86_400_000
DEFAULT_LIMIT = 500
MAX_LIMIT = 1_000
MAX_FILTER_CHARS = 200
# The levels the view filters by, each with those it stands for: few lines say Debug or Critical,
# so they are shown with their neighbours rather than offered on their own.
LEVELS: dict[str, frozenset[int]] = {
    "info": frozenset({Level.DEBUG, Level.INFO}),
    "warning": frozenset({Level.WARNING}),
    "error": frozenset({Level.ERROR, Level.CRITICAL}),
}
# Twice the most events a request returns, so that a trace or a filter still fills a page. At the
# line cap below that is 32 MiB of lines, the pipeline's own default budget for one read, held
# once as Docker sent them and once as text, so with the context read about 65 MiB at worst.
READ_LINES = 2_000
# A longer line is cut for the view however the pipeline's own limit is set, which bounds what
# one request holds.
MAX_LINE_BYTES = 16_384
# Read from before a window's start, so that an event the window starts inside is joined and
# redacted whole before it is left out: a secret on the line after its key, or the body of a
# private key block, would otherwise come back without what makes it one. As many lines as the
# pipeline joins in one key block, and only from the minute before, since a multi-line entry is
# written at once and a live tail asks every few seconds.
CONTEXT_LINES = 128
CONTEXT_NS = 60 * 1_000_000_000
_MS = 1_000_000
# Positions in nanoseconds stay within what SQLite and Docker take as a whole number.
_MAX_MS = MAX_ID // _MS

# The same rules the runner applies before anything is stored, so the view shows no more; the
# hub's own secrets are added as each request reads them.
_REDACTOR = Redactor()

router = APIRouter()


def _sentence(reason: str) -> str:
    return reason[:1].upper() + reason[1:] + "."


def _range(request: Request) -> tuple[int, int | None]:
    """The read's start (exclusive) and end (inclusive), in nanoseconds; no end means now."""
    problem = "{} must be a time in milliseconds."
    from_ms = whole_number(request, "from_ms", 0, _MAX_MS, problem.format("from_ms"))
    to_ms = whole_number(request, "to_ms", 0, _MAX_MS, problem.format("to_ms"))
    end_ms = request.app.state.clock() if to_ms is None else to_ms
    start_ms = end_ms - DEFAULT_WINDOW_MS if from_ms is None else from_ms
    if end_ms < start_ms:
        raise HTTPException(status_code=422, detail="to_ms must not be before from_ms.")
    if end_ms - start_ms > MAX_RANGE_MS:
        raise HTTPException(status_code=422, detail="Choose a range of at most 7 days.")
    until_ns = None if to_ms is None else to_ms * _MS + _MS - 1
    return start_ms * _MS - 1, until_ns


def _levels(request: Request) -> frozenset[int] | None:
    """The levels asked for, as a set of the pipeline's numbers, or None for every line."""
    raw = request.query_params.get("level")
    if raw is None:
        return None
    names = raw.split(",")
    if not all(name in LEVELS for name in names):
        known = ", ".join(LEVELS)
        raise HTTPException(status_code=422, detail=f"level must be among {known}.")
    return frozenset().union(*(LEVELS[name] for name in names))


def _stream_events(
    lines: list[RawLine], stderr: bool, max_line_bytes: int, *, drop_first: bool
) -> tuple[list[tuple[LogEvent, bool]], bool]:
    """The events of one output stream, and whether any were left out at a cut."""
    events = list(to_events((line for line in lines if line.stderr == stderr), max_line_bytes))
    skip = 0
    if drop_first and events:
        skip, skipped_lines = 1, 0
        # The body of a private key block joins only after the line that opens it, so lines of
        # a block that began before the cut come out one event each and are passed over too, as
        # far as the pipeline would join a block; ordinary lines can look like a key's body.
        while (
            skip < len(events)
            and skipped_lines + events[skip].lines <= KEY_BLOCK_LINES
            and may_be_inside_key(events[skip].text)
        ):
            skipped_lines += events[skip].lines
            skip += 1
    return [(event, stderr) for event in events[skip:]], skip > 0


def _events(
    lines: list[RawLine],
    max_line_bytes: int,
    query: str,
    limit: int,
    *,
    start_ns: int,
    cut: bool,
    redactor: Redactor = _REDACTOR,
    levels: frozenset[int] | None = None,
) -> tuple[list[dict[str, Any]], bool, int]:
    """The newest `limit` events that begin after `start_ns`, whose redacted text holds `query`
    and whose level is among `levels` when given, oldest first; whether any were left out, by the
    limit or at a cut; and how many matched in all.

    With `cut`, the oldest lines may have lost the start of their event to a cap, so each output
    stream's first event is left out, whatever it holds, and any that could be the rest of a
    private key block after it.
    """
    # Each output stream is joined on its own, so that a line on stdout cannot split a trace on
    # stderr, as in the pipeline.
    out, out_skipped = _stream_events(lines, False, max_line_bytes, drop_first=cut)
    err, err_skipped = _stream_events(lines, True, max_line_bytes, drop_first=cut)
    wanted = query.casefold()
    kept: deque[dict[str, Any]] = deque(maxlen=limit)
    matched = 0
    for event, stderr in heapq.merge(out, err, key=lambda pair: pair[0].ts_ns):
        # Begun before the window, so read only for its context.
        if event.ts_ns <= start_ns:
            continue
        # A line that names no level is in none of them.
        if levels is not None and (event.level is None or int(event.level) not in levels):
            continue
        text = redactor.redact(event.text)
        # On the redacted text, so that a filter cannot find a secret the view does not show.
        if wanted and wanted not in text.casefold():
            continue
        matched += 1
        level = None if event.level is None else int(event.level)
        kept.append({"ts_ns": str(event.ts_ns), "stderr": stderr, "level": level, "text": text})
    return list(kept), matched > limit or out_skipped or err_skipped, matched


async def _redactor(request: Request) -> Redactor:
    state = request.app.state
    async with state.engine.connect() as conn:
        held = await held_secrets(conn, state.box)
    return Redactor(literals=held.whole, token_literals=held.parts)


async def _read(
    source: Source, container_id: str, since_ns: int, until_ns: int | None, tail: int, size: int
) -> LogRead:
    try:
        return await source.read_logs(
            container_id, since_ns=since_ns, until_ns=until_ns, tail=tail, max_line_bytes=size
        )
    except ContainerGone:
        raise HTTPException(status_code=404, detail=CONTAINER_GONE) from None
    except SourceUnreachable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


async def _window_and_context(
    source: Source, container_id: str, since_ns: int, until_ns: int | None, line_bytes: int
) -> tuple[LogRead, LogRead | None]:
    window = await _read(source, container_id, since_ns, until_ns, READ_LINES, line_bytes)
    # A read that may have been cut kept only the newest lines, and its oldest may be the middle
    # of an event; lines from before the window would not join on to them, so none are read.
    if window.cut:
        return window, None
    context = await _read(
        source, container_id, since_ns - CONTEXT_NS, since_ns, CONTEXT_LINES, line_bytes
    )
    return window, context


@router.get("/api/streams/{stream_id}/logs")
async def stream_logs(request: Request, stream_id: str) -> JSONResponse:
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    after_ns = whole_number(
        request, "after_ns", 0, MAX_ID, "after_ns must be a position in nanoseconds."
    )
    if after_ns is not None:
        now_ns = request.app.state.clock() * _MS
        if abs(now_ns - after_ns) > MAX_RANGE_MS * _MS:
            raise HTTPException(
                status_code=422, detail="after_ns must be within 7 days of the hub's clock."
            )
    # A live tail reads on from its position, whatever range the page last asked for.
    since_ns, until_ns = (after_ns, None) if after_ns is not None else _range(request)
    limit = whole_number(
        request, "limit", 1, MAX_LIMIT, f"limit must be a whole number from 1 to {MAX_LIMIT}."
    )
    query = request.query_params.get("q", "")
    if len(query) > MAX_FILTER_CHARS:
        raise HTTPException(
            status_code=422, detail=f"Keep the filter to {MAX_FILTER_CHARS} characters."
        )
    levels = _levels(request)
    async with request.app.state.engine.connect() as conn:
        target = await log_target(conn, wanted)
        line_bytes = min((await get_pipeline_settings(conn)).max_line_bytes, MAX_LINE_BYTES)
    if target is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_STREAM)
    if after_ns is not None and target.source_kind in _NO_LIVE_KINDS:
        raise HTTPException(status_code=422, detail=NO_LIVE)
    if target.gone:
        raise HTTPException(status_code=404, detail=CONTAINER_GONE)
    if target.no_logs is not None:
        raise HTTPException(status_code=409, detail=_sentence(target.no_logs))
    source: Source | None = request.app.state.sources.get(target.source_id)
    # One turned off during a pass stays open here until the pass ends.
    if source is None or not target.enabled:
        raise HTTPException(status_code=503, detail=NOT_READING)
    slots: asyncio.Semaphore = request.app.state.log_reads
    try:
        async with asyncio.timeout(SLOT_WAIT_S):
            await slots.acquire()
    except TimeoutError:
        raise HTTPException(status_code=503, detail=TOO_MANY) from None
    try:
        async with asyncio.timeout(READ_DEADLINE_S):
            window, context = await _window_and_context(
                source, target.container_id, since_ns, until_ns, line_bytes
            )
    except TimeoutError:
        raise HTTPException(status_code=503, detail=TOO_SLOW) from None
    finally:
        slots.release()
    lines = window.lines
    joined = lines if context is None else context.lines + lines
    cut = window.cut or (context is not None and context.cut)
    # Joining and redacting a full read takes long enough to hold up other requests.
    events, limited, matched = await asyncio.to_thread(
        _events,
        joined,
        line_bytes,
        query,
        DEFAULT_LIMIT if limit is None else limit,
        start_ns=since_ns,
        cut=cut,
        redactor=await _redactor(request),
        levels=levels,
    )
    # Where the next tail reads from: past every line read, shown or filtered out.
    position = max(
        (line.ts_ns for line in lines), default=since_ns if until_ns is None else until_ns
    )
    return JSONResponse(
        {
            "events": events,
            "truncated": limited or cut,
            "until_ns": str(position),
            # Of the lines read, which a cut read leaves short of the range.
            "matched": matched,
            "cut": cut,
        }
    )
