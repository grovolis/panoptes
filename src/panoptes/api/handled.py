"""Handled today: the overview's list of what the hub dealt with in its 24 hours."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.store.handled import read_handled

router = APIRouter()


@router.get("/api/handled")
async def handled(request: Request) -> JSONResponse:
    """The alerts of the timeline's 24 hours, newest first, each with the issues it concerned and
    whether they have resolved since, and the windows of maintenance of those hours."""
    async with request.app.state.engine.connect() as conn:
        found = await read_handled(conn, now_ms=request.app.state.clock())
    return JSONResponse(dataclasses.asdict(found))
