"""Everything that happened to what Panoptes watches, newest first, a page at a time, which the
timeline reads."""

import dataclasses
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, choice, whole_number
from panoptes.store.events import GROUPS, MAX_PAGE, PAGE, Cursor, Event, kinds_of, read_events
from panoptes.store.settings import get_pipeline_settings

DAY_MS = 86_400_000
SINCE_PROBLEM = "since_ms must be a time no later than now."
CURSOR_PROBLEM = "cursor must be one the hub gave."
SOURCE_PROBLEM = "source_id must be a host's id."
STREAM_PROBLEM = "stream_id must be a service's id."
KIND_PROBLEM = "kind must be issues, changes or alerts."
LIMIT_PROBLEM = f"limit must be a whole number from 1 to {MAX_PAGE}."
# A time, and how many rows of its millisecond were given; far more than one could hold.
_CURSOR = re.compile(r"(\d{1,15})\.(\d{1,6})")

router = APIRouter()


def _body(event: Event) -> dict[str, Any]:
    body = dataclasses.asdict(event)
    del body["row_id"]
    if body["service"] is not None:
        body["service"]["from"] = body["service"].pop("from_")
    return body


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
        settings = await get_pipeline_settings(conn)
        kept_days = min(settings.keep_runs_days, settings.keep_resolved_days)
        kept_since_ms = now_ms - kept_days * DAY_MS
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
