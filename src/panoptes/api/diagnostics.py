"""What the diagnostics page reads: the model's status, the recent runs, the recent deliveries
and how the heartbeat has gone."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.api.heartbeat import read_summary
from panoptes.api.notifications import delivery_body
from panoptes.model.status import model_status
from panoptes.store.diagnostics import recent_runs
from panoptes.store.notify import failed_deliveries_since, recent_deliveries

LATEST_DELIVERIES = 10
_DAY_MS = 86_400_000

router = APIRouter()


@router.get("/api/diagnostics")
async def diagnostics(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        status = await model_status(conn, request.app.state.box, now_ms)
        found = await recent_runs(conn)
        latest = await recent_deliveries(conn, LATEST_DELIVERIES)
        failed = await failed_deliveries_since(conn, now_ms - _DAY_MS)
        beat = await read_summary(conn)
    return JSONResponse(
        {
            "model": dataclasses.asdict(status),
            "runs": [dataclasses.asdict(r) for r in found],
            "deliveries": {"failed_24h": failed, "latest": [delivery_body(d) for d in latest]},
            "heartbeat": beat,
        }
    )
