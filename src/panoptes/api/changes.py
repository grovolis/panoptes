"""What changed since a time, which Today reads with the time the owner last looked."""

import dataclasses
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered
from panoptes.api.params import whole_number
from panoptes.store.changes import MAX_BACK_MS, Change, read_changes

SINCE_PROBLEM = "since_ms must be a time within the last 8 days."

router = APIRouter()


def _body(change: Change) -> dict[str, Any]:
    body = dataclasses.asdict(change)
    body["from"] = body.pop("from_")
    del body["row_id"]
    return body


@router.get("/api/changes")
@remembered(30)
async def changes(request: Request) -> JSONResponse:
    """The changes after `since_ms`, newest first and a page at most, each a `kind` with when it
    happened and what the page words it from; `more` says that older ones were left out."""
    now_ms: int = request.app.state.clock()
    since_ms = whole_number(request, "since_ms", now_ms - MAX_BACK_MS, now_ms, SINCE_PROBLEM)
    if since_ms is None:
        raise HTTPException(status_code=422, detail=SINCE_PROBLEM)
    async with request.app.state.engine.connect() as conn:
        found, more = await read_changes(conn, since_ms=since_ms, now_ms=now_ms)
    return JSONResponse(
        {
            "since_ms": since_ms,
            "now_ms": now_ms,
            "changes": [_body(change) for change in found],
            "more": more,
        }
    )
