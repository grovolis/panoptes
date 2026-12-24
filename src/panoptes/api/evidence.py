"""What the hub knows that suggests an issue matters, for the question asked before the owner
quietens it: one issue, a selection, or what an ignore rule or a service's pin would take. It
reads what is stored, changes nothing and asks no model."""

from dataclasses import asdict
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from sqlalchemy import select

from panoptes.api.issues import MAX_BULK, NO_SUCH_ISSUE, window_body
from panoptes.api.params import MAX_ID, path_id
from panoptes.api.streams import NO_SUCH_STREAM
from panoptes.db.schema import issues
from panoptes.store import actions, evidence, fixes, windows
from panoptes.store.conversations import IssueSubject
from panoptes.store.settings import get_pipeline_settings
from panoptes.triage.chat import QUESTIONS, questions_left

router = APIRouter()

_DAY_MS = 86_400_000


def _body(found: evidence.Evidence) -> dict[str, Any]:
    return asdict(found) | {"matters": found.matters}


def _covered(found: evidence.Covered) -> dict[str, Any]:
    return {
        "issues": found.issues,
        "open": found.open,
        "services": found.services,
        "alerts": found.alerts,
        "worth": [{"issue": asdict(named), "evidence": _body(one)} for named, one in found.worth],
        "worth_total": found.worth_total,
        "cut_short": found.cut_short,
    }


@router.get("/api/issues/{issue_id}/evidence")
async def issue_evidence(request: Request, issue_id: str) -> JSONResponse:
    wanted = path_id(issue_id, NO_SUCH_ISSUE)
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        noted = await fixes.noted(conn)
        found = (await evidence.read_evidence(conn, [wanted], now_ms=now_ms, noted=noted)).get(
            wanted
        )
        first_ms = await conn.scalar(select(issues.c.first_seen_ms).where(issues.c.id == wanted))
        kept = await get_pipeline_settings(conn)
        began = await windows.for_issue(conn, wanted)
        left = await questions_left(conn, request.app.state.box, IssueSubject(wanted), now_ms)
    if found is None or first_ms is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    # Older history may be gone, so that what is said reaches only so far back.
    days = min(kept.keep_resolved_days, kept.keep_runs_days)
    older = first_ms < now_ms - days * _DAY_MS
    return JSONResponse(
        _body(found)
        | {
            "kept_days": days if older else None,
            "windows": [window_body(window) for window in began],
            # What the button that asks the model says, and whether it is shown.
            "questions_left": left,
            "questions": QUESTIONS,
        }
    )


class Weigh(BaseModel):
    model_config = ConfigDict(extra="forbid")

    what: Literal["issues", "rule", "pin"]
    issue_ids: list[StrictInt] | None = None
    stream_id: StrictInt | None = None
    # An ignore rule's pattern; none for every line of the stream.
    value: StrictStr | None = None


def _refused(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


@router.post("/api/evidence")
async def weigh(request: Request, body: Weigh) -> JSONResponse:
    """What is known of several issues together, or of those a rule or a pin would take. A read,
    sent as a POST for what it holds."""
    now_ms = request.app.state.clock()
    if body.what == "issues":
        ids = body.issue_ids or []
        if not 0 < len(ids) <= MAX_BULK or len(set(ids)) != len(ids):
            raise _refused(f"Give 1 to {MAX_BULK} issues, each once.")
        async with request.app.state.engine.connect() as conn:
            found = await evidence.weigh(
                conn,
                [one for one in ids if 0 < one <= MAX_ID],
                now_ms=now_ms,
                noted=await fixes.noted(conn),
            )
        return JSONResponse(_covered(found))
    rule = body.what == "rule"
    if rule:
        problem = actions.rule_problem(
            kind="stream" if body.value is None else "regex",
            stream_id=body.stream_id,
            value=body.value or "",
            note=None,
        )
        if problem is not None:
            raise _refused(problem)
    elif body.stream_id is None:
        raise _refused(NO_SUCH_STREAM)
    async with request.app.state.engine.connect() as conn:
        if body.stream_id is not None and not (
            1 <= body.stream_id <= MAX_ID and await actions.stream_exists(conn, body.stream_id)
        ):
            raise _refused(NO_SUCH_STREAM)
        found = await evidence.covered(
            conn,
            now_ms=now_ms,
            stream_id=body.stream_id,
            pattern=body.value if rule else None,
            rule=rule,
            noted=await fixes.noted(conn),
        )
    return JSONResponse(_covered(found))
