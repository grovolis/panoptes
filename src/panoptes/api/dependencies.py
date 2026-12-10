"""Which hosts depend on which, for the Tuning page to list, add and remove."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select

from panoptes.api.params import MAX_ID, path_id
from panoptes.api.settings import INVALID_REQUEST
from panoptes.api.sources import json_object
from panoptes.db.schema import sources
from panoptes.store import dependencies

NO_SUCH_DEPENDENCY = "No such dependency."

router = APIRouter()


def _host_id(body: dict[str, Any], name: str) -> int:
    value = body.get(name)
    # A bool is an int to Python, and is not an id.
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_ID:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return value


@router.get("/api/dependencies")
async def listing(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await dependencies.every(conn)
        hosts = list(
            await conn.execute(select(sources.c.id, sources.c.name).order_by(sources.c.name))
        )
    return JSONResponse(
        {
            "dependencies": [
                {
                    "id": d.id,
                    "host": {"id": d.source_id, "name": d.source},
                    "on": {"id": d.on_source_id, "name": d.on_source},
                    "origin": d.origin,
                    "created_ms": d.created_ms,
                }
                for d in found
            ],
            "hosts": [{"id": row.id, "name": row.name} for row in hosts],
        }
    )


@router.post("/api/dependencies")
async def add_dependency(request: Request) -> JSONResponse:
    body = await json_object(request)
    if set(body) != {"source_id", "on_source_id"}:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    source_id, on_source_id = _host_id(body, "source_id"), _host_id(body, "on_source_id")
    try:
        async with request.app.state.engine.begin() as conn:
            created = await dependencies.add(
                conn, source_id, on_source_id, request.app.state.clock()
            )
    except dependencies.Refused as refused:
        raise HTTPException(status_code=422, detail=str(refused)) from None
    return JSONResponse(status_code=201, content={"id": created})


@router.delete("/api/dependencies/{dependency_id}")
async def delete_dependency(request: Request, dependency_id: str) -> Response:
    wanted = path_id(dependency_id, NO_SUCH_DEPENDENCY)
    async with request.app.state.engine.begin() as conn:
        if not await dependencies.remove(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_DEPENDENCY)
    return Response(status_code=204)
