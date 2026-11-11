"""A stream's recent logs, read from its source when asked, joined into events and redacted.

Nothing read here is stored: the source's own logs are the only copy.
"""

import asyncio
import heapq
from collections import deque
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.params import MAX_ID, path_id, whole_number
from panoptes.pipeline.normalise import to_events
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import LogEvent, RawLine
from panoptes.sources.base import ContainerGone, Source, SourceUnreachable
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.views import log_target

NO_SUCH_STREAM = "No such stream."
CONTAINER_GONE = "This stream's container no longer exists."
NOT_READING = "Panoptes is not reading this stream's source now."
DEFAULT_WINDOW_MS = 15 * 60_000
MAX_RANGE_MS = 7 * 86_400_000
DEFAULT_LIMIT = 500
MAX_LIMIT = 1_000
MAX_FILTER_CHARS = 200
# Twice the most events a request returns, so that a trace or a filter still fills a page. At the
# line cap below it is the pipeline's own default budget for one read, 32 MiB.
READ_LINES = 2_000
# A longer line is cut for the view however the pipeline's own limit is set, which bounds what
# one request holds.
MAX_LINE_BYTES = 16_384
_MS = 1_000_000
# Positions in nanoseconds stay within what SQLite and Docker take as a whole number.
_MAX_MS = MAX_ID // _MS

# The same rules the runner applies before anything is stored, so the view shows no more.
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


def _tagged(events: Iterator[LogEvent], stderr: bool) -> Iterator[tuple[LogEvent, bool]]:
    return ((event, stderr) for event in events)


def _events(
    lines: list[RawLine], max_line_bytes: int, query: str, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """The newest `limit` events whose redacted text holds `query`, oldest first, and whether
    the limit left some out."""
    # Each output stream is joined on its own, so that a line on stdout cannot split a trace on
    # stderr, as in the pipeline.
    out = to_events((line for line in lines if not line.stderr), max_line_bytes)
    err = to_events((line for line in lines if line.stderr), max_line_bytes)
    wanted = query.casefold()
    kept: deque[dict[str, Any]] = deque(maxlen=limit)
    matched = 0
    for event, stderr in heapq.merge(
        _tagged(out, False), _tagged(err, True), key=lambda pair: pair[0].ts_ns
    ):
        text = _REDACTOR.redact(event.text)
        # On the redacted text, so that a filter cannot find a secret the view does not show.
        if wanted and wanted not in text.casefold():
            continue
        matched += 1
        level = None if event.level is None else int(event.level)
        kept.append({"ts_ns": str(event.ts_ns), "stderr": stderr, "level": level, "text": text})
    return list(kept), matched > limit


@router.get("/api/streams/{stream_id}/logs")
async def stream_logs(request: Request, stream_id: str) -> JSONResponse:
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    after_ns = whole_number(
        request, "after_ns", 0, MAX_ID, "after_ns must be a position in nanoseconds."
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
    async with request.app.state.engine.connect() as conn:
        target = await log_target(conn, wanted)
        line_bytes = min((await get_pipeline_settings(conn)).max_line_bytes, MAX_LINE_BYTES)
    if target is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_STREAM)
    if target.gone:
        raise HTTPException(status_code=404, detail=CONTAINER_GONE)
    if target.no_logs is not None:
        raise HTTPException(status_code=409, detail=_sentence(target.no_logs))
    source: Source | None = request.app.state.sources.get(target.source_id)
    if source is None:
        raise HTTPException(status_code=503, detail=NOT_READING)
    try:
        lines = await source.read_logs(
            target.container_id,
            since_ns=since_ns,
            until_ns=until_ns,
            tail=READ_LINES,
            max_line_bytes=line_bytes,
        )
    except ContainerGone:
        raise HTTPException(status_code=404, detail=CONTAINER_GONE) from None
    except SourceUnreachable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    # Joining and redacting a full read takes long enough to hold up other requests.
    events, cut = await asyncio.to_thread(
        _events, lines, line_bytes, query, DEFAULT_LIMIT if limit is None else limit
    )
    # Where the next tail reads from: past every line read, shown or filtered out.
    position = max(
        (line.ts_ns for line in lines), default=since_ns if until_ns is None else until_ns
    )
    return JSONResponse(
        {
            "events": events,
            "truncated": cut or len(lines) >= READ_LINES,
            "until_ns": str(position),
        }
    )
