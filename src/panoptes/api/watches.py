"""The owner's watches: the ways an issue can be watched, making one from it, and listing,
changing and removing them, for the issue's sheet and the Tuning page."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, path_id
from panoptes.api.settings import INVALID_REQUEST
from panoptes.api.sources import json_object
from panoptes.store import watches
from panoptes.store.model import holds_stored_key

NO_SUCH_WATCH = "No such watch."
NO_SUCH_ISSUE = "No such issue."
_CHOICE = ("loud", "cadence", "every_minutes", "through_quiet", "reason")

router = APIRouter()


def _body(watch: watches.Watch, seen: tuple[int, int] = (0, 0)) -> dict[str, Any]:
    return {
        "id": watch.id,
        "scope": watch.scope,
        "title": watch.title,
        "host": None if watch.source_id is None else {"id": watch.source_id, "name": watch.host},
        "service": (
            None if watch.stream_id is None else {"id": watch.stream_id, "name": watch.service}
        ),
        "topic": watch.topic,
        "loud": watch.loud,
        "cadence": watch.cadence,
        "every_minutes": watch.every_minutes,
        "through_quiet": watch.through_quiet,
        "reason": watch.reason,
        "origin": watch.origin,
        "from_issue_id": watch.from_issue_id,
        "created_ms": watch.created_ms,
        "changed_ms": watch.changed_ms,
        # The issues it matched in the last 30 days, and of those how many Panoptes alerted on
        # by itself: a watch whose every match alerted anyway adds nothing but repeats.
        "matched": seen[0],
        "alerted_anyway": seen[1],
    }


def _choice(body: dict[str, Any], allowed: tuple[str, ...]) -> watches.Choice:
    """Read by hand rather than as a model, so that a refusal never repeats the reason."""
    if any(name not in allowed for name in body):
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    loud, cadence = body.get("loud"), body.get("cadence")
    every = body.get("every_minutes")
    through = body.get("through_quiet", False)
    reason = body.get("reason")
    if (
        not isinstance(loud, str)
        or not isinstance(cadence, str)
        or not (every is None or (isinstance(every, int) and not isinstance(every, bool)))
        or not isinstance(through, bool)
        or not (reason is None or isinstance(reason, str))
    ):
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return watches.Choice(loud, cadence, every, through, reason)


async def _checked(request: Request, choice: watches.Choice) -> None:
    problem = watches.choice_problem(choice)
    reason = watches.kept_reason(choice.reason)
    if problem is None and reason is not None:
        async with request.app.state.engine.connect() as conn:
            if await holds_stored_key(conn, request.app.state.box, reason):
                problem = watches.REASON_SECRET
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)


@router.get("/api/watches")
@remembered(60)
async def listing(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await watches.listing(conn)
        seen = await watches.adds(conn, request.app.state.clock())
    return JSONResponse({"watches": [_body(watch, seen.get(watch.id, (0, 0))) for watch in found]})


@router.get("/api/issues/{issue_id}/watch")
async def issue_watch(request: Request, issue_id: str) -> JSONResponse:
    """The ways the issue can be watched, and the watches that already match it."""
    wanted = path_id(issue_id, NO_SUCH_ISSUE)
    async with request.app.state.engine.connect() as conn:
        offered = await watches.options(conn, wanted)
        if offered is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
        matching = await watches.of_issue(conn, wanted)
        would = await watches.would_match(conn, wanted, request.app.state.clock())
    return JSONResponse(
        {
            "options": [
                {
                    "scope": option.scope,
                    "title": option.title,
                    # What a watch this wide matched in the last 30 days, as one kept says it.
                    "matched": would[option.scope][0],
                    "alerted_anyway": would[option.scope][1],
                }
                for option in offered
            ],
            "watches": [_body(watch) for watch in matching],
        }
    )


@router.post("/api/watches")
async def make_watch(request: Request) -> JSONResponse:
    body = await json_object(request)
    issue_id, scope = body.get("issue_id"), body.get("scope")
    if not isinstance(issue_id, int) or isinstance(issue_id, bool) or scope not in watches.SCOPES:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    if not 1 <= issue_id <= MAX_ID:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    choice = _choice({k: v for k, v in body.items() if k not in ("issue_id", "scope")}, _CHOICE)
    await _checked(request, choice)
    try:
        async with request.app.state.engine.begin() as conn:
            made = await watches.make(conn, issue_id, scope, choice, request.app.state.clock())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if made is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return JSONResponse(status_code=201, content=_body(made))


@router.patch("/api/watches/{watch_id}")
async def change_watch(request: Request, watch_id: str) -> JSONResponse:
    wanted = path_id(watch_id, NO_SUCH_WATCH)
    choice = _choice(await json_object(request), _CHOICE)
    await _checked(request, choice)
    try:
        async with request.app.state.engine.begin() as conn:
            changed = await watches.change(conn, wanted, choice, request.app.state.clock())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if changed is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_WATCH)
    return JSONResponse(_body(changed))


@router.delete("/api/watches/{watch_id}")
async def delete_watch(request: Request, watch_id: str) -> Response:
    wanted = path_id(watch_id, NO_SUCH_WATCH)
    async with request.app.state.engine.begin() as conn:
        if not await watches.remove(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_WATCH)
    return Response(status_code=204)
