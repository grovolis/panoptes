"""The pipeline's settings, read and changed by the owner."""

import dataclasses
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered
from panoptes.model.preview import volume_preview
from panoptes.pipeline.types import Level
from panoptes.store.model import get_model_settings
from panoptes.store.settings import (
    VOLUME_PRESETS,
    InvalidSettings,
    get_pipeline_settings,
    pipeline_bounds,
    pipeline_defaults,
    pipeline_lengths,
    set_pipeline_settings,
    volume_of,
)

INVALID_REQUEST = "The request is not valid."
INVALID_SETTINGS = "Some settings are not valid."
TOO_LARGE = "The request is too large."
NOT_A_PRESET = "Must be frugal, balanced or thorough."

# Far above a body that changes every setting, so that a huge one is refused before it is parsed.
MAX_BODY_BYTES = 16_384
MAX_FIELDS = 50
MAX_KEY_ECHOED = 80
# The settings the hub reads only when it starts; there are none now that the schedule reads its
# interval before each sleep, and the web app still reads the list.
AFTER_RESTART: list[str] = []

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


async def _pipeline(request: Request, **extra: object) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        current = await get_pipeline_settings(conn)
    # A level is sent as its number, which is what is stored and what a client sends back.
    values = {
        name: int(value) if isinstance(value, Level) else value
        for name, value in dataclasses.asdict(current).items()
    }
    bounds = {name: [int(low), int(high)] for name, (low, high) in pipeline_bounds().items()}
    lengths = {name: [low, high] for name, (low, high) in pipeline_lengths().items()}
    return JSONResponse(
        {
            **extra,
            "values": values,
            "defaults": pipeline_defaults(),
            "bounds": bounds,
            # The settings that are text, with their shortest and longest value.
            "lengths": lengths,
            "after_restart": AFTER_RESTART,
        }
    )


@router.get("/api/settings/pipeline")
@remembered(None)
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


@router.get("/api/settings/volume")
async def read_volume(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        current = await get_pipeline_settings(conn)
    return JSONResponse(
        {
            "preset": volume_of(current),
            "presets": {name: dict(values) for name, values in VOLUME_PRESETS.items()},
        }
    )


@router.get("/api/settings/volume/preview")
async def preview_volume(request: Request) -> JSONResponse:
    """What each preset would have sent to the model in the last 24 hours, and its cost."""
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        body = await volume_preview(
            conn, await get_model_settings(conn), await get_pipeline_settings(conn), now_ms
        )
    return JSONResponse(body)


@router.put("/api/settings/volume")
async def choose_volume(request: Request) -> JSONResponse:
    """Fill the settings a preset sets; custom is what editing any of them by hand makes."""
    try:
        chosen: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(chosen, dict) or set(chosen) != {"preset"}:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    preset = chosen["preset"]
    if not isinstance(preset, str) or preset not in VOLUME_PRESETS:
        return JSONResponse(
            status_code=422,
            content={"detail": INVALID_SETTINGS, "fields": {"preset": NOT_A_PRESET}},
        )
    async with request.app.state.engine.begin() as conn:
        await set_pipeline_settings(conn, VOLUME_PRESETS[preset])
    return await _pipeline(request, preset=preset)
