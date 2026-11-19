"""What the diagnostics page reads: the model's status, the recent runs, the recent deliveries,
how the heartbeat has gone and what each source raised."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.api.heartbeat import read_summary
from panoptes.api.notifications import delivery_body
from panoptes.api.params import choice
from panoptes.model.status import model_status
from panoptes.store.diagnostics import recent_runs
from panoptes.store.noise import PERIODS, read_noise
from panoptes.store.notify import failed_deliveries_since, recent_deliveries
from panoptes.store.settings import get_pipeline_settings

LATEST_DELIVERIES = 10
DEFAULT_NOISE_DAYS = 30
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


@router.get("/api/diagnostics/noise")
async def noise(request: Request) -> JSONResponse:
    found = choice(request, "days", tuple(str(p) for p in PERIODS), "days must be 7, 30 or 90.")
    days = int(found) if found is not None else DEFAULT_NOISE_DAYS
    async with request.app.state.engine.connect() as conn:
        keep = (await get_pipeline_settings(conn)).keep_resolved_days
        figures = await read_noise(
            conn, now_ms=request.app.state.clock(), days=days, keep_resolved_days=keep
        )
    return JSONResponse({"days": days, "sources": [dataclasses.asdict(s) for s in figures]})
