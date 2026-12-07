"""The doctor's checks for the web app's page of the hub's own health: what `panoptes doctor`
finds, from the snapshot the hub keeps of it."""

import dataclasses

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from panoptes.doctor import DoctorSnapshot

router = APIRouter()


@router.get("/api/doctor")
async def doctor(request: Request) -> JSONResponse:
    """The checks in the order the doctor makes them, each with its name, status (`ok`, `warn`
    or `fail`), sentence and fix, and when they were made. The snapshot is the `doctor` tool's
    own, so the page and a program are told the same and the checks run for neither alone."""
    snapshot: DoctorSnapshot = request.app.state.doctor
    checks, made_ms = await snapshot.checks(request.app.state.clock())
    return JSONResponse(
        {
            "checked_ms": made_ms,
            "ok": all(check.status != "fail" for check in checks),
            "checks": [dataclasses.asdict(check) for check in checks],
        }
    )
