"""The needs count and the run timing on their own, so that the sidebar's counts and
countdown are right on every page, not only on those that read the dashboard."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered, schedule
from panoptes.api.dashboard import current_interval
from panoptes.pipeline.scheduler import scheduled_next_ms
from panoptes.store.views import read_attention

router = APIRouter()


@router.get("/api/attention")
@remembered(30, varies=schedule)
async def attention(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await read_attention(
            conn,
            now_ms=request.app.state.clock(),
            interval_seconds=await current_interval(request, conn),
            next_pass_ms=scheduled_next_ms(request.app.state),
        )
    return JSONResponse(dataclasses.asdict(found))
