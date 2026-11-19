"""The outside monitor's address and its test ping.

The address is write-only, as a channel's is: it is sealed when given and never returned, and
the route that takes one reads its own body, so that a refusal never repeats any part of it.
"""

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.settings import INVALID_REQUEST, read_body
from panoptes.crypto import SecretUnreadable
from panoptes.notify import heartbeat
from panoptes.store.heartbeat import SECRET, clear, read_state, store_url
from panoptes.store.secrets import has_secret

NO_URL = "No heartbeat address is set."
UNREADABLE = "The heartbeat address cannot be opened with this hub's secret key. Enter it again."

router = APIRouter()


def _sentence(problem: str | None) -> str | None:
    return None if problem is None else heartbeat.SENTENCES.get(problem)


async def read_summary(conn: AsyncConnection) -> dict[str, Any]:
    """The heartbeat as the dashboard and the diagnostics show it."""
    state = await read_state(conn)
    return {
        "configured": await has_secret(conn, SECRET),
        "last_ms": state.last_ms,
        "ok": state.ok,
        "failing_since_ms": state.failing_since_ms,
    }


async def _body(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        state = await read_state(conn)
        url_set = await has_secret(conn, SECRET)
    return JSONResponse(
        {
            # Whether an address is stored, never the address.
            "url_set": url_set,
            "last_ms": state.last_ms,
            "ok": state.ok,
            "problem": _sentence(state.problem),
            "failing_since_ms": state.failing_since_ms,
        }
    )


@router.get("/api/settings/heartbeat")
async def read_heartbeat(request: Request) -> JSONResponse:
    return await _body(request)


@router.put("/api/settings/heartbeat")
async def set_heartbeat(request: Request) -> JSONResponse:
    try:
        parsed: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(parsed, dict) or set(parsed) != {"url"}:
        # The keys are not named back: an address pasted in the wrong place could be one.
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    try:
        url = heartbeat.check_heartbeat_url(parsed["url"])
    except ValueError:
        raise HTTPException(status_code=422, detail=heartbeat.ADDRESS) from None
    state = request.app.state
    async with state.engine.begin() as conn:
        await store_url(conn, state.box, url, state.clock())
    return await _body(request)


@router.delete("/api/settings/heartbeat")
async def delete_heartbeat(request: Request) -> Response:
    async with request.app.state.engine.begin() as conn:
        await clear(conn)
    return Response(status_code=204)


@router.post("/api/settings/heartbeat/test")
async def test_heartbeat(request: Request) -> JSONResponse:
    state = request.app.state
    try:
        pinged = await heartbeat.ping_stored(
            state.engine, state.box, state.clock, heartbeat.ping, test=True
        )
    except SecretUnreadable:
        raise HTTPException(status_code=409, detail=UNREADABLE) from None
    if pinged is None:
        raise HTTPException(status_code=409, detail=NO_URL)
    ok, problem = pinged
    return JSONResponse({"ok": ok, "problem": _sentence(problem)})
