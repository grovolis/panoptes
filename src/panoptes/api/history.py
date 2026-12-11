"""Routes over the hours the hub keeps, for the views longer than a day: an issue's hours, where it
hurts over a month, and a host's lines by the hour. Registered before the issue routes, so that
`/api/issues/hours` is not taken for an issue's id."""

import dataclasses

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, path_id, whole_number
from panoptes.store.activity import HOURS, first_hour
from panoptes.store.history import (
    MAX_HOURS,
    MAX_IDS,
    MAX_WEEK_HOURS,
    MONTH_HOURS,
    issue_seen,
    read_trouble,
    volume_by_stream,
)

HOURS_PROBLEM = f"hours must be a whole number from 1 to {MAX_HOURS}."
HOST_HOURS_PROBLEM = f"hours must be a whole number from 1 to {MAX_WEEK_HOURS}."
IDS_PROBLEM = f"ids must be from 1 to {MAX_IDS} issue ids, separated by commas."
NO_SUCH_SOURCE = "No such source."

router = APIRouter()


def _ids(request: Request) -> list[int]:
    raw = request.query_params.get("ids")
    parts = [] if raw is None else raw.split(",")
    if not 1 <= len(parts) <= MAX_IDS or not all(
        p.isascii() and p.isdigit() and len(p) <= len(str(MAX_ID)) and 1 <= int(p) <= MAX_ID
        for p in parts
    ):
        raise HTTPException(status_code=422, detail=IDS_PROBLEM)
    return [int(p) for p in parts]


@router.get("/api/issues/hours")
async def issue_hours(request: Request) -> JSONResponse:
    """The hours each issue named was seen in over the last `hours` clock hours, a day unless
    asked, as offsets from the first."""
    ids = _ids(request)
    hours = whole_number(request, "hours", 1, MAX_HOURS, HOURS_PROBLEM) or HOURS
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await issue_seen(conn, ids, now_ms=now_ms, hours=hours)
    return JSONResponse(
        {
            "first_hour_ms": first_hour(now_ms, hours),
            "hours": hours,
            "issues": [{"id": issue_id, "seen": seen} for issue_id, seen in found.items()],
        }
    )


@router.get("/api/issues/trouble")
@remembered(30)
async def trouble(request: Request) -> JSONResponse:
    """Where it hurts: every issue seen in the last `hours` clock hours, a month unless asked, with
    the hours it was seen in, and the maintenance that explained the rest."""
    hours = whole_number(request, "hours", 1, MAX_HOURS, HOURS_PROBLEM) or MONTH_HOURS
    async with request.app.state.engine.connect() as conn:
        found = await read_trouble(conn, now_ms=request.app.state.clock(), hours=hours)
    return JSONResponse(dataclasses.asdict(found))


@router.get("/api/sources/{source_id}/hours")
async def source_hours(request: Request, source_id: str) -> JSONResponse:
    """Each of the host's streams with its lines read in each of the last `hours` clock hours, a
    day unless asked, the current one last."""
    wanted = path_id(source_id, NO_SUCH_SOURCE)
    hours = whole_number(request, "hours", 1, MAX_WEEK_HOURS, HOST_HOURS_PROBLEM) or HOURS
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await volume_by_stream(conn, wanted, now_ms=now_ms, hours=hours)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    return JSONResponse(
        {
            "first_hour_ms": first_hour(now_ms, hours),
            "hours": hours,
            "streams": [{"id": stream_id, "events": events} for stream_id, events in found.items()],
        }
    )
