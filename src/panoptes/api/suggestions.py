"""The suggestions the nightly step leaves for the owner, and deciding each of them."""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.params import MAX_ID, path_id
from panoptes.learning.producers import read_notes
from panoptes.store import suggestions
from panoptes.store.suggestions import Outcome, Suggestion

NO_SUCH = "No such suggestion."

router = APIRouter()


class Decision(BaseModel):
    """The revision of the suggestion as the page showed it, so that a decision or an Undo made
    on a page that has missed a later decision is refused rather than acting on that one."""

    model_config = ConfigDict(extra="forbid")

    revision: Annotated[StrictInt, Field(ge=0, le=MAX_ID)]


def _ref(ref_id: int | None, held: dict[int, str]) -> dict[str, Any] | None:
    if ref_id is None or ref_id not in held:
        return None
    return {"id": ref_id, "name": held[ref_id]}


def _proposed_by(s: Suggestion) -> dict[str, Any] | None:
    """Who proposed an assistant's proposal and why, as stored with it: the grant's name as it was,
    since a restore deletes grants, and the assistant's reason, which is its own text and is
    shown only as text."""
    if not suggestions.by_assistant(s.kind):
        return None
    name, reason = s.evidence.get("name"), s.evidence.get("reason")
    return {
        "name": name if isinstance(name, str) else None,
        "reason": reason if isinstance(reason, str) else None,
    }


async def _views(conn: AsyncConnection, shown: list[Suggestion]) -> list[dict[str, Any]]:
    source_names, stream_names = await suggestions.names(conn, shown)
    # `applied` and the dedupe key are the store's own bookkeeping and stay out of the page.
    return [
        {
            "id": s.id,
            "kind": s.kind,
            "status": s.status.value,
            "title": s.title,
            "why": s.why,
            "proposal": s.proposal,
            "evidence": s.evidence,
            "created_ms": s.created_ms,
            "decided_ms": s.decided_ms,
            "revision": s.revision,
            "undoable": suggestions.undoable(s),
            "proposed_by": _proposed_by(s),
            "source": _ref(s.source_id, source_names),
            "stream": _ref(s.stream_id, stream_names),
        }
        for s in shown
    ]


@router.get("/api/suggestions")
async def list_suggestions(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await suggestions.listing(conn, now_ms)
        views = await _views(conn, found.open + found.recent)
        notes = await read_notes(conn)
    return JSONResponse(
        {
            "open": views[: len(found.open)],
            "open_total": found.open_total,
            "recent": views[len(found.open) :],
            "notes": notes,
        }
    )


async def _decide(
    request: Request,
    raw_id: str,
    run: Callable[[int, int], Awaitable[suggestions.Decided]],
) -> JSONResponse:
    wanted = path_id(raw_id, NO_SUCH)
    decided = await run(wanted, request.app.state.clock())
    if decided.outcome is Outcome.NO_SUCH:
        raise HTTPException(status_code=404, detail=NO_SUCH)
    if decided.outcome is not Outcome.DONE or decided.suggestion is None:
        raise HTTPException(status_code=409, detail=decided.sentence)
    # The row as the deciding transaction committed it. Not read again, since by now it could
    # show a later decision.
    async with request.app.state.engine.connect() as conn:
        view = (await _views(conn, [decided.suggestion]))[0]
    # A decision made that has more to say, such as an Undo that found nothing left to revert.
    if decided.sentence is not None:
        view["said"] = decided.sentence
    return JSONResponse(view)


@router.post("/api/suggestions/{suggestion_id}/accept")
async def accept(request: Request, suggestion_id: str, body: Decision) -> JSONResponse:
    return await _decide(
        request,
        suggestion_id,
        lambda wanted, now_ms: suggestions.accept(
            request.app.state.engine, wanted, body.revision, now_ms
        ),
    )


@router.post("/api/suggestions/{suggestion_id}/dismiss")
async def dismiss(request: Request, suggestion_id: str, body: Decision) -> JSONResponse:
    async def run(wanted: int, now_ms: int) -> suggestions.Decided:
        async with request.app.state.engine.begin() as conn:
            return await suggestions.dismiss(conn, wanted, body.revision, now_ms)

    return await _decide(request, suggestion_id, run)


@router.post("/api/suggestions/{suggestion_id}/undo")
async def undo(request: Request, suggestion_id: str, body: Decision) -> JSONResponse:
    return await _decide(
        request,
        suggestion_id,
        lambda wanted, now_ms: suggestions.undo(
            request.app.state.engine, wanted, body.revision, now_ms
        ),
    )
