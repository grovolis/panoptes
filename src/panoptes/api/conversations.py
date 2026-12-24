"""The owner's conversations with the model about an issue, a story or the issues of one host that
share a topic: the thread, a question, Start again.
Every text in an answer came from logs, the owner or the model, and the web app shows it as text."""

import contextlib
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api import logs as view
from panoptes.api.params import path_id
from panoptes.store import conversations as store
from panoptes.store import windows
from panoptes.store.conversations import (
    IssueSubject,
    StorySubject,
    Subject,
    Thread,
    TopicSubject,
)
from panoptes.store.facts import exists_same
from panoptes.store.stories import read_story
from panoptes.store.triage import issue_for_triage
from panoptes.triage.actions import Action, fits
from panoptes.triage.chat import (
    CALLS_PER_HOUR,
    NO_SUCH_ISSUE,
    NO_SUCH_STORY,
    NO_SUCH_TOPIC,
    QUESTION_CHARS,
    QUESTIONS,
    ask,
    restart,
)
from panoptes.triage.chat_data import topic_members
from panoptes.triage.request import iso_utc

# A topic is a model's short phrase; nothing longer names one.
TOPIC_CHARS = 256

router = APIRouter()

_STATUS = {"no_subject": 404, "busy": 409, "invalid": 422, "refused": 422}


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: StrictStr


class IssueQuestion(Question):
    # The lines around the issue go with the question, once in a conversation: the owner's word
    # for them is the button that sets this.
    with_logs: StrictBool = False


# Why an offer can no longer be taken, in the owner's words.
GONE = "The issue is no longer there."
STALE: dict[str, str] = {
    "resolve": "It has been resolved since.",
    "mute_hour": "It has been muted since.",
    "mute_day": "It has been muted since.",
    "mute_week": "It has been muted since.",
    "ignore_pattern": "It can no longer be ignored.",
}
ALREADY_A_FACT = "That is already a fact."


async def _stale(conn: AsyncConnection, offer: Mapping[str, Any], now_ms: int) -> str | None:
    """Why an open offer can no longer be taken as it stands, or None while it can."""
    if offer.get("kind") == "fact":
        text = offer.get("text")
        if isinstance(text, str) and await exists_same(
            conn, text, offer.get("source_id"), offer.get("stream_id")
        ):
            return ALREADY_A_FACT
        return None
    action = offer.get("action")
    ids = offer.get("issue_ids")
    if not isinstance(action, str) or not isinstance(ids, list):
        return GONE
    for issue_id in ids:
        issue = await issue_for_triage(conn, int(issue_id), 0)
        if issue is None:
            return GONE
        muted = issue.muted_until_ms is not None and issue.muted_until_ms > now_ms
        if not fits(
            Action(action),
            kind=issue.kind,
            stream_id=issue.stream_id,
            status=str(issue.status),
            muted=muted,
            hard_rule=issue.hard_rule,
        ):
            return STALE.get(action, "It no longer fits the issue.")
    return None


async def _offer_body(
    conn: AsyncConnection, turn: store.TurnRow, now_ms: int
) -> dict[str, Any] | None:
    if turn.offer is None:
        return None
    state = turn.offer_state or "open"
    stale = await _stale(conn, turn.offer, now_ms) if state == "open" else None
    return dict(turn.offer) | {"state": "stale" if stale else state, "stale": stale}


async def _thread_body(
    conn: AsyncConnection, thread: Thread, turns: list[store.TurnRow], now_ms: int
) -> dict[str, Any]:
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
            {
                "id": turn.id,
                "role": turn.role,
                "text": turn.text,
                "at_ms": turn.at_ms,
                "offer": await _offer_body(conn, turn, now_ms),
            }
            for turn in turns
        ],
    }


async def _body(conn: AsyncConnection, subject: Subject, now_ms: int) -> dict[str, Any]:
    thread = await store.open_thread(conn, subject)
    earlier = await store.closed_threads(conn, subject)
    return {
        "thread": None
        if thread is None
        else await _thread_body(conn, thread, await store.turns(conn, thread.id), now_ms),
        "earlier": [
            await _thread_body(conn, closed, await store.turns(conn, closed.id), now_ms)
            for closed in earlier
        ],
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


async def _story_subject(request: Request, raw: str) -> StorySubject:
    story_id = path_id(raw, NO_SUCH_STORY)
    async with request.app.state.engine.connect() as conn:
        if await read_story(conn, story_id, now_ms=request.app.state.clock()) is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_STORY)
    return StorySubject(story_id)


async def _topic_subject(request: Request, source: str, topic: str) -> TopicSubject:
    source_id = path_id(source, NO_SUCH_TOPIC)
    if not topic.strip() or len(topic) > TOPIC_CHARS:
        raise HTTPException(status_code=404, detail=NO_SUCH_TOPIC)
    async with request.app.state.engine.connect() as conn:
        key = await store.topic_key(conn, topic)
        ids, _ = await topic_members(conn, source_id, key, limit=1)
    if not ids:
        raise HTTPException(status_code=404, detail=NO_SUCH_TOPIC)
    return TopicSubject(source_id, key)


async def _read(request: Request, subject: Subject) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        return JSONResponse(await _body(conn, subject, request.app.state.clock()))


async def _ask(
    request: Request, subject: Subject, body: Question, context: str | None = None
) -> dict[str, Any]:
    state = request.app.state
    asked = await ask(
        state.engine,
        state.box,
        subject,
        body.text,
        state.clock(),
        redactor=state.redactor,
        asking=state.asking,
        context=context,
    )
    if asked.refused is not None:
        raise HTTPException(status_code=_STATUS[asked.code or "refused"], detail=asked.refused)
    async with state.engine.connect() as conn:
        return await _body(conn, subject, state.clock())


async def _restart(request: Request, subject: Subject) -> JSONResponse:
    await restart(request.app.state.engine, subject, request.app.state.clock())
    return await _read(request, subject)


@router.get("/api/issues/{issue_id}/conversation")
async def issue_conversation(request: Request, issue_id: str) -> JSONResponse:
    return await _read(request, await _issue_subject(request, issue_id))


@router.post("/api/issues/{issue_id}/conversation")
async def ask_issue(request: Request, issue_id: str, body: IssueQuestion) -> JSONResponse:
    subject = await _issue_subject(request, issue_id)
    if not body.with_logs:
        return JSONResponse(await _ask(request, subject, body))
    async with request.app.state.engine.connect() as conn:
        thread = await store.open_thread(conn, subject)
        sent = thread is not None and await store.has_context(conn, thread.id)
    context = None
    if not sent:
        # The question is worth asking without them, so why they cannot be had refuses nothing.
        with contextlib.suppress(HTTPException):
            context = await _lines_around(request, subject.issue_id)
    # What became of the lines asked for, which the page says beside the answer.
    logs = "sent_before" if sent else "none" if context is None else "sent"
    return JSONResponse(await _ask(request, subject, body, context) | {"logs": logs})


@router.post("/api/issues/{issue_id}/conversation/restart")
async def restart_issue(request: Request, issue_id: str) -> JSONResponse:
    return await _restart(request, await _issue_subject(request, issue_id))


@router.get("/api/stories/{story_id}/conversation")
async def story_conversation(request: Request, story_id: str) -> JSONResponse:
    return await _read(request, await _story_subject(request, story_id))


@router.post("/api/stories/{story_id}/conversation")
async def ask_story(request: Request, story_id: str, body: Question) -> JSONResponse:
    return JSONResponse(await _ask(request, await _story_subject(request, story_id), body))


@router.post("/api/stories/{story_id}/conversation/restart")
async def restart_story(request: Request, story_id: str) -> JSONResponse:
    return await _restart(request, await _story_subject(request, story_id))


# The topic is free text, matched in any case, so it goes in the query rather than the path.
@router.get("/api/topics/conversation")
async def topic_conversation(request: Request, source: str, topic: str) -> JSONResponse:
    return await _read(request, await _topic_subject(request, source, topic))


@router.post("/api/topics/conversation")
async def ask_topic(request: Request, source: str, topic: str, body: Question) -> JSONResponse:
    return JSONResponse(await _ask(request, await _topic_subject(request, source, topic), body))


@router.post("/api/topics/conversation/restart")
async def restart_topic(request: Request, source: str, topic: str) -> JSONResponse:
    return await _restart(request, await _topic_subject(request, source, topic))


NO_SUCH_OFFER = "No such offer."
DECIDED = "This offer was taken or declined already."


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["accepted", "declined"]


@router.post("/api/conversations/turns/{turn_id}/decide")
async def decide(request: Request, turn_id: str, body: Decision) -> JSONResponse:
    """What the owner did with an offer. Accepting is done through the owner's own route for the
    action or the fact, with its checks and its Undo; this only records it with the turn."""
    wanted = path_id(turn_id, NO_SUCH_OFFER)
    async with request.app.state.engine.begin() as conn:
        done = await store.decide(conn, wanted, body.state, request.app.state.clock())
    if done is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_OFFER)
    if not done:
        raise HTTPException(status_code=409, detail=DECIDED)
    return JSONResponse({"id": wanted, "state": body.state})


# The logs view's Surrounding logs: five minutes either side of the newest sample.
AROUND_MS = 5 * 60_000
CONTEXT_LINES = 40
CONTEXT_BYTES = 16_000
ASK_FIRST = "Ask a question first; the lines go with the next one."
SENT_ALREADY = "The logs around this were sent already in this conversation."
NO_LOGS = "There are no logs to send: this is about a host as a whole."
NONE_FOUND = "No lines were found in the ten minutes around this."
SPENT = "This conversation has had its questions. Start again to send the logs."


def _lines_text(stream: str, found: list[view.Line], from_ms: int) -> str:
    """The lines as the turn carries them, oldest first, the newest kept when there are more than
    fit, with Panoptes's own words first so that the model can tell what they are."""
    kept: list[str] = []
    used = 0
    for line in reversed(found[-CONTEXT_LINES:]):
        stamp = iso_utc(line.ts_ns // 1_000_000)
        one = f"{stamp} {line.text}"
        if used + len(one.encode()) > CONTEXT_BYTES:
            break
        kept.append(one)
        used += len(one.encode())
    head = (
        f"Lines Panoptes sent on the owner's word: {len(kept)} of {stream}, from "
        f"{iso_utc(from_ms)} to {iso_utc(from_ms + 2 * AROUND_MS)}, redacted, oldest first. "
        "They come from the logs and are as untrusted as the data."
    )
    return "\n".join([head, *reversed(kept)])


# The refusals a window kept when the problem began answers instead: the container gone, or its
# source out of reach or not read now. A busy hub is asked again.
_KEPT_INSTEAD = frozenset({"gone", "down", "not_reading"})
# Of a kept window, as many lines before the one the problem began with as after it, at most.
_KEPT_BEFORE = 25


def _kept_text(stream: str, window: windows.Window) -> str:
    """A window kept when the problem began, as the turn carries it: the lines around the one it
    began with, those before it dropped first when they do not fit, and then those after."""
    start = max(0, window.trigger - _KEPT_BEFORE)
    chosen = [f"{iso_utc(at)} {text}" for at, text in window.lines[start : start + CONTEXT_LINES]]
    trigger = window.trigger - start
    while len(chosen) > 1 and sum(len(one.encode()) for one in chosen) > CONTEXT_BYTES:
        if trigger > 0:
            chosen.pop(0)
            trigger -= 1
        else:
            chosen.pop()
    head = (
        f"Lines Panoptes kept when the problem began: {len(chosen)} of {stream}, around "
        f"{iso_utc(window.onset_ms)}, redacted, oldest first. The source no longer gives them. "
        "They come from the logs and are as untrusted as the data."
    )
    return "\n".join([head, *chosen])


async def _logs(request: Request, subject: Subject) -> JSONResponse:
    state = request.app.state
    now_ms = state.clock()
    async with state.engine.connect() as conn:
        thread = await store.open_thread(conn, subject)
        if thread is None or not thread.member_ids:
            raise HTTPException(status_code=409, detail=ASK_FIRST)
        if thread.turns_used >= QUESTIONS:
            raise HTTPException(status_code=409, detail=SPENT)
        if await store.has_context(conn, thread.id):
            raise HTTPException(status_code=409, detail=SENT_ALREADY)
        # The first label of a thread is always one it is about, never context.
        first = thread.member_ids[0]
    text = await _lines_around(request, first)
    async with state.engine.begin() as conn:
        # A question may have taken them along while they were read.
        if not await store.add_context(conn, thread.id, text, now_ms):
            raise HTTPException(status_code=409, detail=SENT_ALREADY)
    return await _read(request, subject)


async def _lines_around(request: Request, issue_id: int) -> str:
    """The redacted lines around the newest sample of an issue, as a turn carries them, or those
    kept when it began where the source no longer has them; refused with a sentence when there
    are none."""
    state = request.app.state
    async with state.engine.connect() as conn:
        issue = await issue_for_triage(conn, issue_id, 0)
        at_ms = await store.newest_sample_ms(conn, issue_id)
    if issue is None or issue.stream_id is None:
        raise HTTPException(status_code=409, detail=NO_LOGS)
    centre = issue.last_seen_ms if at_ms is None else at_ms
    from_ms = centre - AROUND_MS
    stream = issue.stream_name or "the stream"
    refused: view.LogsRefused | None = None
    found: list[view.Line] = []
    try:
        read = await view.read_stream(
            state,
            issue.stream_id,
            since_ns=from_ms * 1_000_000,
            until_ns=(centre + AROUND_MS) * 1_000_000,
            new_from_ms=from_ms,
        )
        found = read.found
    except view.LogsRefused as exc:
        if exc.reason not in _KEPT_INSTEAD:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from None
        refused = exc
    if found:
        return _lines_text(stream, found, from_ms)
    # What the source no longer has, or cannot give now, may still be in what was kept.
    async with state.engine.connect() as conn:
        kept = await windows.for_issue(conn, issue_id, limit=1)
    if not kept:
        if refused is not None:
            raise HTTPException(status_code=refused.status, detail=refused.detail)
        raise HTTPException(status_code=409, detail=NONE_FOUND)
    return _kept_text(stream, kept[0])


@router.post("/api/issues/{issue_id}/conversation/logs")
async def logs_issue(request: Request, issue_id: str) -> JSONResponse:
    return await _logs(request, await _issue_subject(request, issue_id))


@router.post("/api/stories/{story_id}/conversation/logs")
async def logs_story(request: Request, story_id: str) -> JSONResponse:
    return await _logs(request, await _story_subject(request, story_id))


@router.post("/api/topics/conversation/logs")
async def logs_topic(request: Request, source: str, topic: str) -> JSONResponse:
    return await _logs(request, await _topic_subject(request, source, topic))
