"""The windows of maintenance the hub has seen, for the line Today and the Issues page show
under their verdict."""

from dataclasses import asdict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.api.params import whole_number
from panoptes.store.maintenance import read_windows

# A week, the longest a page may ask for.
MAX_HOURS = 7 * 24
DEFAULT_HOURS = 24
HOURS = f"hours must be a whole number from 1 to {MAX_HOURS}."

router = APIRouter()


@router.get("/api/maintenance")
async def maintenance(request: Request) -> JSONResponse:
    hours = whole_number(request, "hours", 1, MAX_HOURS, HOURS)
    async with request.app.state.engine.connect() as conn:
        found = await read_windows(
            conn,
            now_ms=request.app.state.clock(),
            hours=DEFAULT_HOURS if hours is None else hours,
        )
    return JSONResponse({"windows": [asdict(window) for window in found]})
