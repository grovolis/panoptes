"""A pass asked for by the owner, and what it found of the issue it was asked for from."""

import dataclasses

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.issues import NO_SUCH_ISSUE, parse_issue_id
from panoptes.api.params import whole_number
from panoptes.pipeline.scheduler import Admission
from panoptes.store.check import read_check

NOT_WATCHING = "Panoptes is not reading your hosts now, so it cannot check."
REFUSED: dict[str, str] = {
    "running": "Panoptes is reading your hosts already. Try again once it has finished.",
    "recent": "Panoptes read your hosts less than a minute ago. Try again in a minute.",
    "hourly": "Ten checks were asked for in the last hour, the most allowed. Try again later.",
    "stopped": NOT_WATCHING,
}
SINCE_PROBLEM = "since_ms must be the time the check was asked for."
_MAX_MS = 2**53

router = APIRouter()


@router.post("/api/passes")
async def ask(request: Request) -> JSONResponse:
    """Ask for a pass over every host now, under the limits every program shares."""
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is None:
        raise HTTPException(status_code=409, detail=NOT_WATCHING)
    admission: Admission = await scheduler.request()
    if admission.outcome != "admitted":
        raise HTTPException(status_code=409, detail=REFUSED[admission.outcome])
    return JSONResponse({"at_ms": admission.at_ms}, status_code=202)


@router.get("/api/issues/{issue_id}/check")
async def check(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    since_ms = whole_number(request, "since_ms", 0, _MAX_MS, SINCE_PROBLEM)
    if since_ms is None:
        raise HTTPException(status_code=422, detail=SINCE_PROBLEM)
    async with request.app.state.engine.connect() as conn:
        found = await read_check(conn, wanted, since_ms)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return JSONResponse(dataclasses.asdict(found))
