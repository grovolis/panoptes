"""What the owner sets on a stream as a whole."""

from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from panoptes.api.params import path_id, whole_number
from panoptes.store import actions
from panoptes.store.views import VOLUME_HOURS, routine_lines, stream_volume

NO_SUCH_STREAM = "No such stream."
# A week, which the hosts page's column of volume draws.
MAX_VOLUME_HOURS = 7 * 24
HOURS_PROBLEM = f"hours must be a whole number from 1 to {MAX_VOLUME_HOURS}."

router = APIRouter()


class StreamPin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pin: Literal["alert", "digest", "ignore"] | None


@router.post("/api/streams/{stream_id}/pin")
async def pin(request: Request, stream_id: str, body: StreamPin) -> JSONResponse:
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    async with request.app.state.engine.begin() as conn:
        if not await actions.set_stream_pin(conn, wanted, body.pin, request.app.state.clock()):
            raise HTTPException(status_code=404, detail=NO_SUCH_STREAM)
    return JSONResponse({"id": wanted, "pin": body.pin})


@router.get("/api/streams/{stream_id}/hours")
async def hours(request: Request, stream_id: str) -> JSONResponse:
    """The stream's lines in each of the last `hours` clock hours, 24 unless asked, as each read
    stored them."""
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    count = whole_number(request, "hours", 1, MAX_VOLUME_HOURS, HOURS_PROBLEM) or VOLUME_HOURS
    async with request.app.state.engine.connect() as conn:
        found = await stream_volume(conn, wanted, now_ms=request.app.state.clock(), hours=count)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_STREAM)
    return JSONResponse({"hours": [asdict(h) for h in found]})


@router.get("/api/streams/{stream_id}/routine-lines")
async def routine(request: Request, stream_id: str) -> JSONResponse:
    """What the stream writes that asks nothing of the owner: how many kinds of line and how
    many lines, and the busiest of those that were once an issue, each with its issue."""
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    async with request.app.state.engine.connect() as conn:
        found = await routine_lines(conn, wanted)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_STREAM)
    return JSONResponse(asdict(found))
