"""What each source learned while it was learning, and ending that period early."""

import dataclasses

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.issues import path_id
from panoptes.store import actions
from panoptes.store.views import read_learning, source_learning

NO_SUCH_SOURCE = "No such source."

router = APIRouter()


@router.get("/api/learning")
async def learning(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await read_learning(conn, now_ms=request.app.state.clock())
    return JSONResponse(dataclasses.asdict(found))


@router.post("/api/learning/{source_id}/end")
async def end_learning(request: Request, source_id: str) -> JSONResponse:
    wanted = path_id(source_id, NO_SUCH_SOURCE)
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.begin() as conn:
        if not await actions.end_learning(conn, wanted, now_ms):
            raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    async with request.app.state.engine.connect() as conn:
        entry = await source_learning(conn, wanted, now_ms=now_ms)
    if entry is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    return JSONResponse(dataclasses.asdict(entry))
