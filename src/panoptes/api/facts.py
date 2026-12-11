"""The facts the owner keeps about the setup, for the Tuning page to list, add, edit, remove."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, path_id
from panoptes.api.settings import INVALID_REQUEST
from panoptes.api.sources import json_object
from panoptes.store import facts
from panoptes.store.model import holds_stored_key

NO_SUCH_FACT = "No such fact."
NO_SUCH_SCOPE = "No such host or stream."

# What add refuses for the text or the count, as against a scope it cannot find.
_SENTENCES = (facts.EMPTY, facts.TOO_LONG, facts.HOLDS_SECRET, facts.FULL)

router = APIRouter()


@asynccontextmanager
async def _write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction that holds SQLite's writer lock from its start, so that the count the add
    checks is still the count when it inserts."""
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


def _scope_id(body: dict[str, Any], name: str) -> int | None:
    value = body.get(name)
    if value is None:
        return None
    # A bool is an int to Python, and is not an id.
    if not isinstance(value, int) or isinstance(value, bool):
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    # SQLite cannot be asked about an id outside its range, and holds none under 1.
    if not 1 <= value <= MAX_ID:
        raise HTTPException(status_code=404, detail=NO_SUCH_SCOPE)
    return value


def _text(body: dict[str, Any], allowed: tuple[str, ...]) -> str:
    text = body.get("text")
    if not isinstance(text, str) or any(name not in allowed for name in body):
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return text


async def _checked(request: Request, text: str) -> None:
    """Refuses a text with a sentence that never repeats it."""
    problem = facts.owner_problem(text)
    if problem is None:
        async with request.app.state.engine.connect() as conn:
            # Searched as it would be stored, so that a key split by what cleaning removes is
            # still found.
            if await holds_stored_key(conn, request.app.state.box, facts.cleaned(text)):
                problem = facts.HOLDS_SECRET
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)


@router.get("/api/facts")
@remembered(None)
async def listing(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await facts.listing(conn)
    return JSONResponse(
        {
            "facts": [
                {
                    "id": item.fact.id,
                    "scope": item.scope,
                    "source_id": item.fact.source_id,
                    "stream_id": item.fact.stream_id,
                    "name": item.name,
                    "host": item.host,
                    "text": item.fact.text,
                    "origin": item.fact.origin,
                    "created_ms": item.fact.created_ms,
                    "last_used_ms": item.fact.last_used_ms,
                }
                for item in found
            ]
        }
    )


@router.post("/api/facts")
async def add_fact(request: Request) -> JSONResponse:
    # Read by hand rather than as a model, so that a refusal never repeats the text.
    body = await json_object(request)
    text = _text(body, ("text", "source_id", "stream_id"))
    source_id = _scope_id(body, "source_id")
    stream_id = _scope_id(body, "stream_id")
    await _checked(request, text)
    try:
        async with _write_locked(request.app.state.engine) as conn:
            created = await facts.add(
                conn,
                text=text,
                source_id=source_id,
                stream_id=stream_id,
                now_ms=request.app.state.clock(),
            )
    except ValueError as error:
        if str(error) in _SENTENCES:
            raise HTTPException(status_code=422, detail=str(error)) from None
        raise HTTPException(status_code=404, detail=NO_SUCH_SCOPE) from None
    return JSONResponse(status_code=201, content={"id": created})


@router.put("/api/facts/{fact_id}")
async def edit_fact(request: Request, fact_id: str) -> JSONResponse:
    wanted = path_id(fact_id, NO_SUCH_FACT)
    text = _text(await json_object(request), ("text",))
    await _checked(request, text)
    async with request.app.state.engine.begin() as conn:
        if not await facts.edit(conn, wanted, text):
            raise HTTPException(status_code=404, detail=NO_SUCH_FACT)
    return JSONResponse({"id": wanted})


@router.delete("/api/facts/{fact_id}")
async def delete_fact(request: Request, fact_id: str) -> Response:
    wanted = path_id(fact_id, NO_SUCH_FACT)
    async with request.app.state.engine.begin() as conn:
        if not await facts.remove(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_FACT)
    return Response(status_code=204)
