"""The owner's conversations with the model about an issue: the thread, a question, Start again.
Every text in an answer came from logs, the owner or the model, and the web app shows it as text."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.params import path_id
from panoptes.store import conversations as store
from panoptes.store.conversations import IssueSubject, Subject, Thread
from panoptes.store.triage import issue_for_triage
from panoptes.triage.chat import (
    CALLS_PER_HOUR,
    NO_SUCH_ISSUE,
    QUESTION_CHARS,
    QUESTIONS,
    ask_about_issue,
    restart,
)

router = APIRouter()

_STATUS = {"no_subject": 404, "busy": 409, "invalid": 422, "refused": 422}


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: StrictStr


def _thread_body(thread: Thread, turns: list[store.TurnRow]) -> dict[str, Any]:
    return {
        "id": thread.id,
        "model": thread.model,
        "privacy": thread.privacy,
        "member_ids": list(thread.member_ids),
        "created_ms": thread.created_ms,
        "updated_ms": thread.updated_ms,
        "closed_ms": thread.closed_ms,
        "questions_used": thread.turns_used,
        "questions_left": max(QUESTIONS - thread.turns_used, 0),
        "cost_micro": thread.cost_micro,
        # What the model was sent when the thread began, as it was sent.
        "sent": thread.data,
        "turns": [
            {"id": turn.id, "role": turn.role, "text": turn.text, "at_ms": turn.at_ms}
            for turn in turns
        ],
    }


async def _body(conn: AsyncConnection, subject: Subject) -> dict[str, Any]:
    thread = await store.open_thread(conn, subject)
    earlier = await store.closed_threads(conn, subject)
    return {
        "thread": None
        if thread is None
        else _thread_body(thread, await store.turns(conn, thread.id)),
        "earlier": [_thread_body(closed, await store.turns(conn, closed.id)) for closed in earlier],
        "limits": {
            "questions": QUESTIONS,
            "question_chars": QUESTION_CHARS,
            "calls_per_hour": CALLS_PER_HOUR,
        },
    }


async def _issue_subject(request: Request, raw: str) -> IssueSubject:
    issue_id = path_id(raw, NO_SUCH_ISSUE)
    async with request.app.state.engine.connect() as conn:
        if await issue_for_triage(conn, issue_id, 0) is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return IssueSubject(issue_id)


@router.get("/api/issues/{issue_id}/conversation")
async def issue_conversation(request: Request, issue_id: str) -> JSONResponse:
    subject = await _issue_subject(request, issue_id)
    async with request.app.state.engine.connect() as conn:
        return JSONResponse(await _body(conn, subject))


@router.post("/api/issues/{issue_id}/conversation")
async def ask_issue(request: Request, issue_id: str, body: Question) -> JSONResponse:
    subject = await _issue_subject(request, issue_id)
    state = request.app.state
    asked = await ask_about_issue(
        state.engine,
        state.box,
        subject.issue_id,
        body.text,
        state.clock(),
        redactor=state.redactor,
        asking=state.asking,
    )
    if asked.refused is not None:
        raise HTTPException(status_code=_STATUS[asked.code or "refused"], detail=asked.refused)
    async with state.engine.connect() as conn:
        return JSONResponse(await _body(conn, subject))


@router.post("/api/issues/{issue_id}/conversation/restart")
async def restart_issue(request: Request, issue_id: str) -> JSONResponse:
    subject = await _issue_subject(request, issue_id)
    state = request.app.state
    await restart(state.engine, subject, state.clock())
    async with state.engine.connect() as conn:
        return JSONResponse(await _body(conn, subject))
