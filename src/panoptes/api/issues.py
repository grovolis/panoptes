"""The issues: a list that filters and pages, and each one in full."""

import dataclasses
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.params import MAX_ID, choice, whole_number
from panoptes.store.views import MAX_LIST, IssueRow, issue_detail, list_issues

NO_SUCH_ISSUE = "No such issue."
DEFAULT_LIMIT = 50
MAX_LEVEL = 50

router = APIRouter()


def issue_body(row: IssueRow) -> dict[str, Any]:
    return dataclasses.asdict(row)


def parse_issue_id(raw: str) -> int:
    """The issue named in a path, or a 404 for anything that cannot be one."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > len(str(MAX_ID)):
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    value = int(raw)
    if not 1 <= value <= MAX_ID:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return value


@router.get("/api/issues")
async def issues(request: Request) -> JSONResponse:
    positive = "{} must be a positive whole number."
    status = choice(
        request, "status", ("open", "resolved", "all"), "status must be open, resolved or all."
    )
    kind = choice(request, "kind", ("log", "observation"), "kind must be log or observation.")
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
    async with request.app.state.engine.connect() as conn:
        page = await list_issues(
            conn,
            now_ms=request.app.state.clock(),
            status=status or "open",
            source_id=source_id,
            min_level=min_level,
            kind=kind,
            limit=DEFAULT_LIMIT if limit is None else limit,
            before_id=before_id,
        )
    return JSONResponse({"issues": [issue_body(row) for row in page.issues], "next": page.next})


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
        # The model's verdict arrives with the model.
        assessment=None,
    )
    return JSONResponse(body)
