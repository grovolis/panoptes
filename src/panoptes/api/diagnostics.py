"""What the diagnostics page reads: the model's status and the recent runs."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.model.status import model_status
from panoptes.store.diagnostics import recent_runs

router = APIRouter()


@router.get("/api/diagnostics")
async def diagnostics(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        status = await model_status(conn, request.app.state.box, now_ms)
        found = await recent_runs(conn)
    return JSONResponse(
        {"model": dataclasses.asdict(status), "runs": [dataclasses.asdict(r) for r in found]}
    )
