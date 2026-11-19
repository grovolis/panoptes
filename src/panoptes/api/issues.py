"""The issues: a list that filters and pages, each one in full, what the owner does to one, and
the ignore rules."""

import dataclasses
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr

from panoptes.api.params import MAX_ID, choice, path_id, whole_number
from panoptes.pipeline.patterns import PatternProblem, compile_user_pattern
from panoptes.store import actions
from panoptes.store.views import (
    MAX_LIST,
    MUTED_FOREVER,
    IssueRow,
    issue_detail,
    issue_row,
    list_issues,
)

NO_SUCH_ISSUE = "No such issue."
NO_SUCH_RULE = "No such rule."
NO_SUCH_STREAM = "No such stream."
CHOOSE_STREAM = "Choose the stream to ignore."
MUTE_RANGE = "Mute for 1 minute to 365 days, or until you unmute it."
NOT_A_LOG_PATTERN = "Only a log pattern can be ignored. Mute this issue instead."
MAX_MUTE_MINUTES = 525_600
MAX_NOTE_CHARS = 200
NOTE_TOO_LONG = f"Keep the note to {MAX_NOTE_CHARS} characters."
DEFAULT_LIMIT = 50
MAX_LEVEL = 50
MAX_SEARCH_CHARS = 100
_MINUTE_MS = 60_000

ASSESSMENT_KEYS = (
    "summary",
    "cause",
    "next_step",
    "by",
    "model",
    "note",
    "at_ms",
    "model_severity",
    "base",
    "action",
    "action_reason",
)

router = APIRouter()


def issue_body(row: IssueRow) -> dict[str, Any]:
    return dataclasses.asdict(row)


def assessment_body(verdict: Any) -> dict[str, Any] | None:
    """The stored verdict with exactly the keys a page reads, each null if the row lacks it."""
    if not isinstance(verdict, dict):
        return None
    return {key: verdict.get(key) for key in ASSESSMENT_KEYS}


def parse_issue_id(raw: str) -> int:
    """The issue named in a path, or a 404 for anything that cannot be one."""
    return path_id(raw, NO_SUCH_ISSUE)


@router.get("/api/issues")
async def issues(request: Request) -> JSONResponse:
    positive = "{} must be a positive whole number."
    status = choice(
        request, "status", ("open", "resolved", "all"), "status must be open, resolved or all."
    )
    kind = choice(request, "kind", ("log", "observation"), "kind must be log or observation.")
    severity = choice(
        request,
        "severity",
        ("alert", "digest", "ignore"),
        "severity must be alert, digest or ignore.",
    )
    limit = whole_number(
        request, "limit", 1, MAX_LIST, f"limit must be a whole number from 1 to {MAX_LIST}."
    )
    min_level = whole_number(
        request,
        "min_level",
        0,
        MAX_LEVEL,
        f"min_level must be a whole number from 0 to {MAX_LEVEL}.",
    )
    source_id = whole_number(request, "source_id", 1, MAX_ID, positive.format("source_id"))
    before_id = whole_number(request, "before_id", 1, MAX_ID, positive.format("before_id"))
    stream_id = whole_number(request, "stream_id", 1, MAX_ID, positive.format("stream_id"))
    q = request.query_params.get("q")
    if q is not None and not 1 <= len(q) <= MAX_SEARCH_CHARS:
        raise HTTPException(
            status_code=422, detail=f"q must be 1 to {MAX_SEARCH_CHARS} characters."
        )
    async with request.app.state.engine.connect() as conn:
        page = await list_issues(
            conn,
            now_ms=request.app.state.clock(),
            status=status or "open",
            source_id=source_id,
            stream_id=stream_id,
            q=q,
            min_level=min_level,
            kind=kind,
            severity=severity,
            limit=DEFAULT_LIMIT if limit is None else limit,
            before_id=before_id,
        )
    return JSONResponse(
        {
            "issues": [issue_body(row) for row in page.issues],
            "next": page.next,
            "folds": [dataclasses.asdict(fold) for fold in page.folds],
            "totals": dataclasses.asdict(page.totals),
        }
    )


@router.get("/api/issues/{issue_id}")
async def issue(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.connect() as conn:
        found = await issue_detail(conn, wanted, now_ms=request.app.state.clock())
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    body = issue_body(found.issue)
    body.update(
        samples=[dataclasses.asdict(s) for s in found.samples],
        hours=[dataclasses.asdict(h) for h in found.hours],
        baseline_per_hour=found.baseline_per_hour,
        events=[dataclasses.asdict(e) for e in found.events],
        changes=[dataclasses.asdict(c) for c in found.changes],
        first_logged_ms=found.first_logged_ms,
        last_logged_ms=found.last_logged_ms,
        assessment=assessment_body(found.verdict),
        source_learning_until_ms=found.source_learning_until_ms,
    )
    return JSONResponse(body)


# --- actions -----------------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Mute(_Body):
    # Required, so that a page that forgets it does not mute for ever.
    for_minutes: StrictInt | None


class Pin(_Body):
    pin: Literal["alert", "digest", "ignore"] | None


async def _answer(request: Request, issue_id: int) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await issue_row(conn, issue_id, now_ms=request.app.state.clock())
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return JSONResponse(issue_body(found))


def _found(done: bool) -> None:
    if not done:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)


@router.post("/api/issues/{issue_id}/mute")
async def mute(request: Request, issue_id: str, body: Mute) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    minutes = body.for_minutes
    if minutes is not None and not 1 <= minutes <= MAX_MUTE_MINUTES:
        raise HTTPException(status_code=422, detail=MUTE_RANGE)
    now_ms: int = request.app.state.clock()
    until = MUTED_FOREVER if minutes is None else now_ms + minutes * _MINUTE_MS
    async with request.app.state.engine.begin() as conn:
        _found(await actions.set_mute(conn, wanted, until, now_ms=now_ms))
    return await _answer(request, wanted)


@router.post("/api/issues/{issue_id}/unmute")
async def unmute(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        _found(await actions.set_mute(conn, wanted, None, now_ms=request.app.state.clock()))
    return await _answer(request, wanted)


@router.post("/api/issues/{issue_id}/pin")
async def pin(request: Request, issue_id: str, body: Pin) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        _found(await actions.set_pin(conn, wanted, body.pin, request.app.state.clock()))
    return await _answer(request, wanted)


@router.post("/api/issues/{issue_id}/resolve")
async def resolve(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        _found(await actions.resolve(conn, wanted, request.app.state.clock()))
    return await _answer(request, wanted)


@router.post("/api/issues/{issue_id}/ignore")
async def ignore(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        outcome = await actions.ignore(conn, wanted, request.app.state.clock())
    _found(outcome is not actions.Ignored.NO_SUCH_ISSUE)
    if outcome is actions.Ignored.NOT_A_LOG_PATTERN:
        raise HTTPException(status_code=409, detail=NOT_A_LOG_PATTERN)
    return await _answer(request, wanted)


# --- ignore rules ------------------------------------------------------------------------------


class NewRule(_Body):
    kind: Literal["stream", "regex"]
    stream_id: StrictInt | None = None
    value: StrictStr | None = None
    note: StrictStr | None = None


@router.get("/api/ignore-rules")
async def ignore_rules(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await actions.list_rules(conn)
    return JSONResponse({"rules": [dataclasses.asdict(rule) for rule in found]})


@router.post("/api/ignore-rules")
async def add_ignore_rule(request: Request, body: NewRule) -> JSONResponse:
    value = ""
    if body.kind == "stream" and body.stream_id is None:
        raise HTTPException(status_code=422, detail=CHOOSE_STREAM)
    if body.kind == "regex":
        value = body.value or ""
        try:
            compile_user_pattern(value)
        except PatternProblem as problem:
            raise HTTPException(status_code=422, detail=str(problem)) from None
    if body.note is not None and len(body.note) > MAX_NOTE_CHARS:
        raise HTTPException(status_code=422, detail=NOTE_TOO_LONG)
    async with request.app.state.engine.begin() as conn:
        if body.stream_id is not None and not (
            1 <= body.stream_id <= MAX_ID and await actions.stream_exists(conn, body.stream_id)
        ):
            raise HTTPException(status_code=422, detail=NO_SUCH_STREAM)
        made, resolved = await actions.add_rule(
            conn,
            kind=body.kind,
            stream_id=body.stream_id,
            value=value,
            note=body.note,
            now_ms=request.app.state.clock(),
        )
    return JSONResponse(status_code=201, content=dataclasses.asdict(made) | {"resolved": resolved})


@router.delete("/api/ignore-rules/{rule_id}")
async def delete_ignore_rule(request: Request, rule_id: str) -> Response:
    wanted = path_id(rule_id, NO_SUCH_RULE)
    async with request.app.state.engine.begin() as conn:
        if not await actions.delete_rule(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_RULE)
    return Response(status_code=204)
