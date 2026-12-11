"""The suggestions the nightly step leaves for the owner, deciding each of them, and what Panoptes
changed by itself: the list of it, keeping a trial, and the switch that turns it off."""

import dataclasses
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, path_id
from panoptes.learning import alone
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


# The most of a suggestion the owner may choose, far above what one holds.
MAX_CHOSEN = 1000


class Acceptance(Decision):
    """A decision to accept, with the part chosen of a suggestion that may be accepted in part."""

    issue_ids: (
        Annotated[
            list[Annotated[StrictInt, Field(ge=1, le=MAX_ID)]],
            Field(min_length=1, max_length=MAX_CHOSEN),
        ]
        | None
    ) = None


class Acting(BaseModel):
    """The switch for changes made alone, or the notice of them put away; one or both."""

    model_config = ConfigDict(extra="forbid")

    on: StrictBool | None = None
    # Only ever put away: it is shown again by nothing.
    noticed: Literal[True] | None = None

    @model_validator(mode="after")
    def _something(self) -> Acting:
        if self.on is None and self.noticed is None:
            raise ValueError("Say whether it is on, or that the notice was read.")
        return self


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
            # Who accepted it, and for a change Panoptes made alone on trial, until when and,
            # once it has ended, when and how.
            "decided_by": s.decided_by,
            "trial_until_ms": s.trial_until_ms,
            "trial_ended_ms": s.trial_ended_ms,
            "trial_end": s.trial_end,
        }
        for s in shown
    ]


@router.get("/api/suggestions")
@remembered(60)
async def list_suggestions(request: Request) -> JSONResponse:
    now_ms: int = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await suggestions.listing(conn, now_ms)
        views = await _views(conn, found.open + found.recent + found.alone)
        notes = await read_notes(conn)
        acting = await alone.state(conn)
    opened, decided = len(found.open), len(found.open) + len(found.recent)
    return JSONResponse(
        {
            "open": views[:opened],
            "open_total": found.open_total,
            "recent": views[opened:decided],
            "notes": notes,
            "alone": views[decided:],
            "acting": dataclasses.asdict(acting),
        }
    )


@router.put("/api/suggestions/alone")
async def set_acting(request: Request, body: Acting) -> JSONResponse:
    """Turn changes made alone on or off, or put away the notice that says what they are."""
    async with request.app.state.engine.begin() as conn:
        if body.on is not None:
            await alone.set_on(conn, body.on)
        if body.noticed:
            await alone.set_noticed(conn)
        acting = await alone.state(conn)
    return JSONResponse(dataclasses.asdict(acting))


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
async def accept(request: Request, suggestion_id: str, body: Acceptance) -> JSONResponse:
    chosen = None if body.issue_ids is None else sorted(set(body.issue_ids))
    return await _decide(
        request,
        suggestion_id,
        lambda wanted, now_ms: suggestions.accept(
            request.app.state.engine, wanted, body.revision, now_ms, chosen=chosen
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


@router.post("/api/suggestions/{suggestion_id}/keep")
async def keep(request: Request, suggestion_id: str, body: Decision) -> JSONResponse:
    """Keep a change Panoptes made on trial for good, before its term."""
    return await _decide(
        request,
        suggestion_id,
        lambda wanted, now_ms: suggestions.keep(
            request.app.state.engine, wanted, body.revision, now_ms
        ),
    )
