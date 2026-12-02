"""What the owner sets on a stream as a whole."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from panoptes.api.params import path_id
from panoptes.store import actions

NO_SUCH_STREAM = "No such stream."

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
