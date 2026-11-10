from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

import panoptes

router = APIRouter()


@router.get("/api/health")
async def health(request: Request) -> JSONResponse:
    try:
        async with request.app.state.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        database = "ok"
    except SQLAlchemyError:
        database = "error"
    healthy = database == "ok"
    # Docker acts on the status code, so an unhealthy hub must not answer 200.
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "status": "ok" if healthy else "degraded",
            "version": panoptes.__version__,
            "checks": {"database": database},
        },
    )
