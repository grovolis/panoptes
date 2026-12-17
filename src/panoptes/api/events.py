"""Everything that happened to what Panoptes watches, newest first: a page at a time, which the
timeline's list reads, and one window of it by what overlaps, which its lanes read."""

import dataclasses
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, choice, whole_number
from panoptes.store.events import (
    GROUPS,
    MAX_PAGE,
    PAGE,
    Cursor,
    Event,
    kinds_of,
    read_events,
    read_window,
)
from panoptes.store.settings import get_pipeline_settings

DAY_MS = 86_400_000
SINCE_PROBLEM = "since_ms must be a time no later than now."
CURSOR_PROBLEM = "cursor must be one the hub gave."
SOURCE_PROBLEM = "source_id must be a host's id."
STREAM_PROBLEM = "stream_id must be a service's id."
KIND_PROBLEM = "kind must be issues, changes or alerts."
LIMIT_PROBLEM = f"limit must be a whole number from 1 to {MAX_PAGE}."
TO_PROBLEM = "to_ms must be a time no later than now."
FROM_PROBLEM = "from_ms must be before to_ms and at most 7 days before it."
# The longest window the lanes draw at once.
MAX_WINDOW_MS = 7 * DAY_MS
# A time, and how many rows of its millisecond were given; far more than one could hold.
_CURSOR = re.compile(r"(\d{1,15})\.(\d{1,6})")

router = APIRouter()


def _body(event: Event) -> dict[str, Any]:
    body = dataclasses.asdict(event)
    del body["row_id"]
    if body["service"] is not None:
        body["service"]["from"] = body["service"].pop("from_")
    return body


async def _kept_since(conn: AsyncConnection, now_ms: int) -> int:
    """How far back the hub keeps everything a row needs: the shorter of its two keep periods."""
    settings = await get_pipeline_settings(conn)
    return now_ms - min(settings.keep_runs_days, settings.keep_resolved_days) * DAY_MS


def _cursor(request: Request) -> Cursor | None:
    raw = request.query_params.get("cursor")
    if raw is None:
        return None
    found = _CURSOR.fullmatch(raw)
    if found is None:
        raise HTTPException(status_code=422, detail=CURSOR_PROBLEM)
    return Cursor(int(found.group(1)), int(found.group(2)))


@router.get("/api/events")
@remembered(30)
async def events(request: Request) -> JSONResponse:
    """A page of what happened after `since_ms`, newest first, from `cursor` on, of one host or
    service and one group of kinds when asked; `next` is where the following page starts. Nothing
    from before what the hub keeps: a `since_ms` earlier than that is moved to it, and the answer
    says both."""
    now_ms: int = request.app.state.clock()
    since_ms = whole_number(request, "since_ms", 0, now_ms, SINCE_PROBLEM)
    cursor = _cursor(request)
    source_id = whole_number(request, "source_id", 1, MAX_ID, SOURCE_PROBLEM)
    stream_id = whole_number(request, "stream_id", 1, MAX_ID, STREAM_PROBLEM)
    group = choice(request, "kind", tuple(GROUPS), KIND_PROBLEM)
    limit = whole_number(request, "limit", 1, MAX_PAGE, LIMIT_PROBLEM) or PAGE
    async with request.app.state.engine.connect() as conn:
        kept_since_ms = await _kept_since(conn, now_ms)
        since_ms = max(since_ms if since_ms is not None else kept_since_ms, kept_since_ms)
        page = await read_events(
            conn,
            since_ms=since_ms,
            now_ms=now_ms,
            cursor=cursor,
            limit=limit,
            source_id=source_id,
            stream_id=stream_id,
            kinds=kinds_of(group),
        )
    return JSONResponse(
        {
            "now_ms": now_ms,
            "since_ms": since_ms,
            "kept_since_ms": kept_since_ms,
            "next": None if page.next is None else f"{page.next.at_ms}.{page.next.given}",
            "events": [_body(event) for event in page.events],
        }
    )


@router.get("/api/events/window")
@remembered(30)
async def window(request: Request) -> JSONResponse:
    """Everything going on after `from_ms` up to `to_ms`, a day up to now unless asked and at
    most a week: what lasted and overlaps it, and what happened at a moment inside it, of one host
    or service and one group of kinds when asked, with every host still watched. `cut` says the
    window held more than is given."""
    now_ms: int = request.app.state.clock()
    to_ms = whole_number(request, "to_ms", 0, now_ms, TO_PROBLEM)
    to_ms = now_ms if to_ms is None else to_ms
    from_ms = whole_number(request, "from_ms", 0, now_ms, FROM_PROBLEM)
    from_ms = to_ms - DAY_MS if from_ms is None else from_ms
    if not to_ms - MAX_WINDOW_MS <= from_ms < to_ms:
        raise HTTPException(status_code=422, detail=FROM_PROBLEM)
    source_id = whole_number(request, "source_id", 1, MAX_ID, SOURCE_PROBLEM)
    stream_id = whole_number(request, "stream_id", 1, MAX_ID, STREAM_PROBLEM)
    group = choice(request, "kind", tuple(GROUPS), KIND_PROBLEM)
    async with request.app.state.engine.connect() as conn:
        kept_since_ms = await _kept_since(conn, now_ms)
        from_ms = max(from_ms, kept_since_ms)
        found = await read_window(
            conn,
            from_ms=from_ms,
            to_ms=max(to_ms, from_ms),
            now_ms=now_ms,
            source_id=source_id,
            stream_id=stream_id,
            kinds=kinds_of(group),
        )
    return JSONResponse(
        {
            "now_ms": now_ms,
            "from_ms": from_ms,
            "to_ms": to_ms,
            "kept_since_ms": kept_since_ms,
            "cut": found.cut,
            "hosts": [dataclasses.asdict(host) for host in found.hosts],
            "events": [_body(event) for event in found.events],
        }
    )
