"""The pipeline's settings, read and changed by the owner."""

import dataclasses
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.store.settings import (
    InvalidSettings,
    get_pipeline_settings,
    pipeline_bounds,
    pipeline_defaults,
    set_pipeline_settings,
)

INVALID_REQUEST = "The request is not valid."
INVALID_SETTINGS = "Some settings are not valid."
TOO_LARGE = "The request is too large."

# Far above a body that changes every setting, so that a huge one is refused before it is parsed.
MAX_BODY_BYTES = 16_384
MAX_FIELDS = 50
MAX_KEY_ECHOED = 80
# Read only when the hub starts its schedule.
AFTER_RESTART = ["interval_seconds"]

router = APIRouter()


async def read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    # `isdigit` alone also takes digits that `int` cannot read, such as a superscript two.
    if declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE)
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail=TOO_LARGE)
    return bytes(received)


async def _pipeline(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        current = await get_pipeline_settings(conn)
    # A level is sent as its number, which is what is stored and what a client sends back.
    values = {
        name: int(value) if isinstance(value, int) else value
        for name, value in dataclasses.asdict(current).items()
    }
    bounds = {name: [int(low), int(high)] for name, (low, high) in pipeline_bounds().items()}
    return JSONResponse(
        {
            "values": values,
            "defaults": pipeline_defaults(),
            "bounds": bounds,
            "after_restart": AFTER_RESTART,
        }
    )


@router.get("/api/settings/pipeline")
async def read_pipeline(request: Request) -> JSONResponse:
    return await _pipeline(request)


@router.patch("/api/settings/pipeline")
async def change_pipeline(request: Request) -> JSONResponse:
    try:
        changes: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(changes, dict) or len(changes) > MAX_FIELDS:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    try:
        async with request.app.state.engine.begin() as conn:
            await set_pipeline_settings(conn, changes)
    except InvalidSettings as error:
        # The keys are the caller's own, so they are echoed cut short.
        fields = {name[:MAX_KEY_ECHOED]: reason for name, reason in error.fields.items()}
        return JSONResponse(status_code=422, content={"detail": INVALID_SETTINGS, "fields": fields})
    return await _pipeline(request)
