"""A short conversation the owner has with the model about an issue.

A thread's data section is built when it begins from what triage would send about the same issue
(`build_request`, with more samples), so that no safety rule has a second copy, and it is kept as it
was sent: the thread does not change under the owner as the issue moves on. Each question sends the
data again with every turn before it, through the same gate, budget and spending cap as triage, so
dry run stops it and the cap counts it. The model has no tools; its reply is text, read as hostile
input as a verdict is, and nothing it says changes anything.

Under Strict the data is hidden when the thread begins, and the placeholders it handed out are kept
with the thread, so that a reply naming one reads as meant; the turns are hidden again for every
question with the same numbering, since the owner's own words and the model's revealed replies may
name a host."""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import THINKING_TOKENS, ModelRequest, ProviderError, Turn, Usage
from panoptes.model.factory import build_provider
from panoptes.model.spend import Budget, Gate, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import conversations as store
from panoptes.store import triage as triage_store
from panoptes.store.conversations import IssueSubject, StorySubject, Subject, TopicSubject
from panoptes.triage.assess import REFUSED, UNUSABLE, provider_refused
from panoptes.triage.chat_data import TOO_LARGE, build_data, members_of
from panoptes.triage.chat_offers import checked_offer, labels
from panoptes.triage.chat_prompt import FIXED, REPLY_LIMIT, SCHEMA
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, build_hidden
from panoptes.triage.request import (
    REQUEST_BYTES,
    hidden_with_names,
    redact_for_model,
)
from panoptes.triage.response import too_deep

logger = logging.getLogger(__name__)

JOB = "chat"
# A conversation, not a session: a new thread starts fresh.
QUESTIONS = 12
QUESTION_CHARS = 2_000
# Across the hub: one owner, typing.
CALLS_PER_HOUR = 30
CHAT_SAMPLES = 10
# A reply is at most about 1 500 characters.
REPLY_TOKENS = 1_024
_PARAGRAPHS = 6
_MAX_ANSWER = 64 * 1024
# Long enough for any turn, so that hiding never cuts one.
_TURN_BYTES = 1_000_000

NO_SUCH_ISSUE = "No such issue."
NO_SUCH_STORY = "No such story."
NO_SUCH_TOPIC = "No issue of this host has this topic."
NOTHING_TO_ASK: dict[type, str] = {
    IssueSubject: NO_SUCH_ISSUE,
    StorySubject: NO_SUCH_STORY,
    TopicSubject: NO_SUCH_TOPIC,
}
EMPTY = "Write a question first."
TOO_LONG = f"A question can be at most {QUESTION_CHARS:,} characters."
ANSWERING = "A question about this is already being answered."
NO_MORE = f"This conversation has had its {QUESTIONS} questions. Start again to ask more."
HOURLY = (
    f"{CALLS_PER_HOUR} questions were sent to the model in the last hour, the most allowed. "
    "Ask again later."
)
GROWN = "This conversation has grown too long to send. Start again to ask more."
STRICT_SINCE = (
    "Strict privacy was turned on after this conversation began. Start again, so that nothing "
    "it hides is sent."
)
TOO_MANY_PLACEHOLDERS = (
    "Strict privacy has numbered as many private values as it keeps, so nothing was sent."
)
DECLINED = "The model declined to answer. Nothing was kept."
CUT_OFF = "The model's answer was cut off. Ask again, or ask for a shorter answer."
UNEXPECTED = "The question could not be sent. Try again in a moment."

Code = Literal["no_subject", "busy", "invalid", "refused"]


@dataclass(frozen=True)
class Asked:
    """None when the answer was kept; otherwise why not, in a fixed sentence, and its kind."""

    refused: str | None = None
    code: Code | None = None


class Asking:
    """The subjects with a question in flight, so that a second press sends nothing."""

    def __init__(self) -> None:
        self._subjects: set[Subject] = set()

    def claim(self, subject: Subject) -> bool:
        if subject in self._subjects:
            return False
        self._subjects.add(subject)
        return True

    def release(self, subject: Subject) -> None:
        self._subjects.discard(subject)


def question_problem(text: str) -> str | None:
    if not text.strip():
        return EMPTY
    if len(text) > QUESTION_CHARS:
        return TOO_LONG
    return None


async def ask(
    engine: AsyncEngine,
    box: SecretBox,
    subject: Subject,
    text: str,
    now_ms: int,
    *,
    redactor: Redactor,
    asking: Asking,
    context: str | None = None,
) -> Asked:
    """Ask the model a question about the subject. `context` is lines the owner sends with it,
    kept in the thread before the question, and only when the question is answered."""
    problem = question_problem(text)
    if problem is not None:
        return Asked(problem, "invalid")
    if not asking.claim(subject):
        return Asked(ANSWERING, "busy")
    try:
        return await _ask(engine, box, subject, text, now_ms, redactor, context)
    except Exception as exc:
        # By its type alone: the message could quote a log line, a question or a reply.
        log_unexpected(logger, "a question the owner asked the model", exc)
        return Asked(UNEXPECTED, "refused")
    finally:
        asking.release(subject)


async def questions_left(
    conn: AsyncConnection, box: SecretBox, subject: Subject, now_ms: int
) -> int:
    """How many more questions the subject's conversation can be asked now: none without a model,
    past a limit, or in a thread begun under another privacy level."""
    gate = await triage_gate(conn, box, now_ms)
    if not gate.available or gate.model is None:
        return 0
    if await store.calls_in_hour(conn, JOB, now_ms) >= CALLS_PER_HOUR:
        return 0
    thread = await store.open_thread(conn, subject)
    if thread is None:
        return QUESTIONS
    if gate.settings.privacy == "strict" and thread.privacy != "strict":
        return 0
    return max(QUESTIONS - thread.turns_used, 0)


async def restart(engine: AsyncEngine, subject: Subject, now_ms: int) -> bool:
    """Close the subject's open thread, kept and read-only; whether there was one."""
    async with engine.begin() as conn:
        return await store.close(conn, subject, now_ms)


@dataclass(frozen=True)
class _Data:
    text: str
    members: tuple[int, ...]
    hidden: Mapping[str, tuple[str, str]]


async def _ask(
    engine: AsyncEngine,
    box: SecretBox,
    subject: Subject,
    question_typed: str,
    now_ms: int,
    redactor: Redactor,
    context: str | None,
) -> Asked:
    async with engine.connect() as conn:
        found = await members_of(conn, subject, now_ms)
        if found is None:
            return Asked(NOTHING_TO_ASK[type(subject)], "no_subject")
        gate = await triage_gate(conn, box, now_ms)
        thread = await store.open_thread(conn, subject)
        before = [] if thread is None else await store.turns(conn, thread.id)
        names = await triage_store.source_names(conn)
        in_hour = await store.calls_in_hour(conn, JOB, now_ms)
    if not gate.available:
        return Asked(REFUSED.get(gate.reason or "", REFUSED["no_provider"]), "refused")
    if gate.model is None or gate.preset is None or gate.job is None:
        return Asked(REFUSED["no_provider"], "refused")
    strict = gate.settings.privacy == "strict"
    if thread is not None:
        if thread.turns_used >= QUESTIONS:
            return Asked(NO_MORE, "refused")
        if strict and thread.privacy != "strict":
            return Asked(STRICT_SINCE, "refused")
    if in_hour >= CALLS_PER_HOUR:
        return Asked(HOURLY, "refused")
    question = redact_for_model(question_typed.strip(), redactor)
    try:
        if thread is None:
            made = await build_data(engine, gate, subject, found, now_ms, redactor, strict=strict)
            if isinstance(made, str):
                return Asked(made, "refused")
            data = _Data(made.text, made.members, made.hidden)
        else:
            data = _Data(thread.data, thread.member_ids, thread.hidden)
        lines = [] if context is None else [context]
        texts = [turn.text for turn in before] + lines + [question]
        speakers: list[Literal["owner", "model"]] = [
            "model" if turn.role == "model" else "owner" for turn in before
        ] + ["owner"] * (len(lines) + 1)
        sent, reveal = await _turns(
            engine, texts, names, redactor, data.hidden if strict or data.hidden else None, now_ms
        )
    except TooManyPlaceholders:
        return Asked(TOO_MANY_PLACEHOLDERS, "refused")
    request = ModelRequest(
        model=str(gate.model),
        fixed=FIXED,
        data=data.text,
        schema=SCHEMA,
        max_tokens=REPLY_TOKENS + THINKING_TOKENS,
        timeout_s=float(gate.settings.timeout_seconds),
        effort="medium",
        turns=tuple(Turn(speaker, words) for speaker, words in zip(speakers, sent, strict=True)),
    )
    if len(data.text.encode()) + sum(len(t.encode()) for t in sent) > REQUEST_BYTES:
        return Asked(GROWN if thread is not None else TOO_LARGE, "refused")
    answered = await _send(engine, gate, request, now_ms)
    if isinstance(answered, _Refused):
        if answered.cost and thread is not None:
            async with engine.begin() as conn:
                await store.add_cost(conn, thread.id, answered.cost)
        return Asked(answered.sentence, "refused")
    answer = clean_reply(reveal.reveal(answered.parsed.reply))
    if not answer:
        return Asked(UNUSABLE, "refused")
    async with engine.connect() as conn:
        hour_ms = now_ms - now_ms % 3_600_000
        current = {
            issue_id: issue
            for issue_id in data.members
            if (issue := await triage_store.issue_for_triage(conn, issue_id, hour_ms)) is not None
        }
    offer = checked_offer(
        answered.parsed.offer,
        labelled=labels(data.text, data.members),
        issues=current,
        group_thread=not isinstance(subject, IssueSubject),
        reveal=reveal,
        redactor=redactor,
        now_ms=now_ms,
    )
    async with engine.begin() as conn:
        if thread is None:
            thread_id = await store.start(
                conn,
                subject,
                member_ids=data.members,
                data=data.text,
                privacy="strict" if strict else "standard",
                hidden=data.hidden,
                model=str(gate.model),
                now_ms=now_ms,
            )
        else:
            thread_id = thread.id
        if context is not None:
            await store.add_context(conn, thread_id, context, now_ms)
        await store.add_exchange(
            conn,
            thread_id,
            question=question,
            answer=answer,
            call_id=answered.call_id,
            offer=offer,
            now_ms=now_ms,
        )
        await store.add_cost(conn, thread_id, answered.cost)
    return Asked()


async def _turns(
    engine: AsyncEngine,
    texts: Sequence[str],
    names: Sequence[str],
    redactor: Redactor,
    hidden: Mapping[str, tuple[str, str]] | None,
    now_ms: int,
) -> tuple[list[str], Placeholders]:
    """The turns as they are sent, and what reveals the reply: under Strict (`hidden` given, the
    data's placeholders) hidden with the hub's numbering, which the data used too."""

    def build(
        hide: Callable[[str], str] = lambda value: value,
        hide_name: Callable[[str], str] | None = None,
    ) -> list[str]:
        return [
            hidden_with_names(
                text,
                names,
                lambda value: redact_for_model(value, redactor),
                hide,
                hide_name,
                _TURN_BYTES,
            )
            for text in texts
        ]

    if hidden is None:
        return build(), Placeholders.revealing({})
    sent, placeholders = await build_hidden(engine, build, now_ms=now_ms)
    return sent, Placeholders.revealing({**hidden, **placeholders.used})


@dataclass(frozen=True)
class _Answered:
    parsed: Parsed
    call_id: int
    cost: int


@dataclass(frozen=True)
class _Refused:
    sentence: str
    cost: int = 0


async def _send(
    engine: AsyncEngine, gate: Gate, request: ModelRequest, now_ms: int
) -> _Answered | _Refused:
    if gate.preset is None or gate.job is None:
        raise ValueError("The gate is closed.")
    budget = Budget()
    try:
        async with engine.connect() as conn:
            call_id = await budget.reserve(
                conn,
                job=JOB,
                gate=gate,
                request_bytes=request.size_bytes,
                max_tokens=request.max_tokens,
                stream_id=None,
                run_id=None,
                now_ms=now_ms,
            )
    except OperationalError:
        return _Refused(REFUSED["busy"])
    if call_id is None:
        return _Refused(REFUSED["capped"])
    body = request.data if gate.settings.keep_request_bodies else None
    provider = build_provider(gate.preset, gate.job, gate.key)
    outcome, usage = "error", None
    found: Parsed | None = None
    refusal = UNUSABLE
    try:
        try:
            reply = await provider.complete(request)
        except ProviderError as error:
            outcome, usage = error.kind, error.usage
            refusal = provider_refused(error.kind)
        else:
            usage = reply.usage
            if reply.stop == "refused":
                outcome, refusal = "refused", DECLINED
            elif reply.stop == "truncated":
                outcome, refusal = "truncated", CUT_OFF
            else:
                try:
                    found = parse_reply(reply.text)
                    outcome = "ok"
                except ValueError:
                    outcome = "invalid"
    finally:
        # Shielded, so that an owner who leaves still has what was reserved settled.
        await asyncio.shield(_settle(engine, budget, call_id, outcome, usage, body))
        with contextlib.suppress(Exception):
            await provider.aclose()
    async with engine.connect() as conn:
        cost = await store.call_cost(conn, call_id)
    if found is None:
        return _Refused(refusal, cost)
    return _Answered(found, call_id, cost)


async def _settle(
    engine: AsyncEngine,
    budget: Budget,
    call_id: int,
    outcome: str,
    usage: Usage | None,
    body: str | None,
) -> None:
    for attempt in range(2):
        try:
            async with engine.connect() as conn:
                await budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)
        except OperationalError:
            if attempt == 0:
                continue
            logger.warning("A call to the model could not be settled; its reservation stays.")
        return


@dataclass(frozen=True)
class Parsed:
    reply: str
    # As the model gave it, checked only once the issues are read again.
    offer: object = None


def parse_reply(text: str) -> Parsed:
    """The reply's words and its offer, as the model gave them; `ValueError` for anything but
    the schema. A server without structured output may leave the offer out, which is no offer."""
    if len(text) > _MAX_ANSWER or too_deep(text, 3):
        raise ValueError("Not a conversation's answer.")
    document = json.loads(text)
    if not isinstance(document, dict) or set(document) not in ({"reply"}, {"reply", "offer"}):
        raise ValueError("Not a conversation's answer.")
    reply = document["reply"]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Not a conversation's answer.")
    return Parsed(reply, document.get("offer"))


_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]")
# Every control character but the tab, read as a space, and the line feed, which marks a
# paragraph; the marks that reverse the direction of text; and surrogates.
_REMOVED = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_BREAK = re.compile(r"\r\n?|[\u2028\u2029\x85]")
_PARAGRAPH = re.compile(r"\n\s*\n")


def clean_reply(text: str) -> str:
    """A reply safe to keep and show: plain paragraphs, at most six, each one line, the whole
    cut between words to `REPLY_LIMIT` characters. Escaping is the display's job."""
    text = _BREAK.sub("\n", _ANSI.sub("", text))
    text = _REMOVED.sub("", text)
    paragraphs = [" ".join(part.split()) for part in _PARAGRAPH.split(text)]
    kept = "\n\n".join([part for part in paragraphs if part][:_PARAGRAPHS])
    if len(kept) <= REPLY_LIMIT:
        return kept
    cut = kept[:REPLY_LIMIT].rsplit(" ", 1)[0].rstrip()
    return cut + "…"
