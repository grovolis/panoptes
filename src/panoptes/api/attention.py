"""The needs count and the run timing on their own, so that the top bar's attention state and
countdown are right on every page, not only on those that read the dashboard."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.api.dashboard import current_interval
from panoptes.store.views import read_attention

router = APIRouter()


@router.get("/api/attention")
async def attention(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await read_attention(
            conn,
            now_ms=request.app.state.clock(),
            interval_seconds=await current_interval(request, conn),
        )
    return JSONResponse(dataclasses.asdict(found))
