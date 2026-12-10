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
from typing import Any, Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import THINKING_TOKENS, ModelRequest, ProviderError, Turn, Usage
from panoptes.model.factory import build_provider
from panoptes.model.spend import Budget, Gate, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import conversations as store
from panoptes.store import facts as facts_store
from panoptes.store import precedents
from panoptes.store import triage as triage_store
from panoptes.store.conversations import IssueSubject, Subject
from panoptes.store.maintenance import MAINTENANCE_LOOKBACK_MS, recent_events
from panoptes.triage.actions import Action
from panoptes.triage.assess import REFUSED, UNUSABLE, provider_refused
from panoptes.triage.chat_prompt import FIXED, REPLY_LIMIT, SCHEMA
from panoptes.triage.phase import _rate
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, build_hidden
from panoptes.triage.request import (
    REQUEST_BYTES,
    SAMPLE_BYTES,
    Sample,
    StreamRef,
    TriageGroup,
    build_request,
    hidden_with_names,
    iso_utc,
    redact_for_model,
)
from panoptes.triage.response import CAUSE_LIMIT, NEXT_STEP_LIMIT, SUMMARY_LIMIT, too_deep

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
TOO_LARGE = "This issue's data is too large to send, even with one sample."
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


async def ask_about_issue(
    engine: AsyncEngine,
    box: SecretBox,
    issue_id: int,
    text: str,
    now_ms: int,
    *,
    redactor: Redactor,
    asking: Asking,
) -> Asked:
    problem = question_problem(text)
    if problem is not None:
        return Asked(problem, "invalid")
    subject = IssueSubject(issue_id)
    if not asking.claim(subject):
        return Asked(ANSWERING, "busy")
    try:
        return await _ask(engine, box, subject, text, now_ms, redactor)
    except Exception as exc:
        # By its type alone: the message could quote a log line, a question or a reply.
        log_unexpected(logger, "a question the owner asked the model", exc)
        return Asked(UNEXPECTED, "refused")
    finally:
        asking.release(subject)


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
    subject: IssueSubject,
    question_typed: str,
    now_ms: int,
    redactor: Redactor,
) -> Asked:
    async with engine.connect() as conn:
        hour_ms = now_ms - now_ms % 3_600_000
        if await triage_store.issue_for_triage(conn, subject.issue_id, hour_ms) is None:
            return Asked(NO_SUCH_ISSUE, "no_subject")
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
            made = await _issue_data(engine, gate, subject.issue_id, now_ms, redactor, strict)
            if isinstance(made, str):
                return Asked(made, "refused")
            data = made
        else:
            data = _Data(thread.data, thread.member_ids, thread.hidden)
        texts = [turn.text for turn in before] + [question]
        speakers: list[Literal["owner", "model"]] = [
            "model" if turn.role == "model" else "owner" for turn in before
        ] + ["owner"]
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
    answer = clean_reply(reveal.reveal(answered.text))
    if not answer:
        return Asked(UNUSABLE, "refused")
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
        await store.add_exchange(
            conn,
            thread_id,
            question=question,
            answer=answer,
            call_id=answered.call_id,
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


async def _issue_data(
    engine: AsyncEngine,
    gate: Gate,
    issue_id: int,
    now_ms: int,
    redactor: Redactor,
    strict: bool,
) -> _Data | str:
    hour_ms = now_ms - now_ms % 3_600_000
    async with engine.connect() as conn:
        issue = await triage_store.issue_for_triage(conn, issue_id, hour_ms)
        if issue is None:
            return NO_SUCH_ISSUE
        samples = (await triage_store.recent_samples(conn, [issue.id], CHAT_SAMPLES)).get(
            issue.id, []
        )
        changes = []
        if issue.stream_id is not None:
            found = await triage_store.recent_changes(conn, {issue.stream_id}, 10)
            changes = found.get(issue.stream_id, [])
        topics = await triage_store.open_topics(conn)
        names = await triage_store.source_names(conn)
        maintenance = await recent_events(conn, since_ms=now_ms - MAINTENANCE_LOOKBACK_MS)
        carried = facts_store.chosen(
            await facts_store.all_facts(conn), issue.source_id, issue.stream_id
        )
        before = (await precedents.told(conn, [issue.id], now_ms)).get(issue.id)
        verdict = await store.held(conn, issue.id)
        happened = await store.history(conn, issue.id)
    stream = StreamRef(issue.source_name, issue.stream_name, issue.image)
    every_name = {issue.source_name, *names}

    def build(
        lean: bool,
        hide: Callable[[str], str] = lambda value: value,
        hide_name: Callable[[str], str] | None = None,
    ) -> str:
        kept = [Sample(s.at_ms, s.text) for s in samples[-1:]] if lean else list(samples)
        group = TriageGroup(
            issue_id=issue.id,
            kind=issue.kind,
            title=issue.title,
            level=issue.level,
            count=issue.count,
            first_seen_ms=issue.first_seen_ms,
            last_seen_ms=issue.last_seen_ms,
            rate_vs_baseline=_rate(issue),
            reason="asked",
            samples=kept,
            changes=changes,
            before=before,
        )
        built = build_request(
            stream,
            [group],
            about=gate.settings.about_setup,
            model=str(gate.model),
            timeout_s=float(gate.settings.timeout_seconds),
            redactor=redactor,
            hide=hide,
            hide_name=hide_name,
            topics=topics,
            hide_names=names,
            maintenance=maintenance,
            facts=[fact.text for fact in carried],
        )
        document: dict[str, Any] = json.loads(built.request.data)

        def words(value: str, limit: int) -> str:
            return hidden_with_names(
                value,
                every_name,
                lambda text: redact_for_model(text, redactor),
                hide,
                hide_name,
                min(limit * 4, SAMPLE_BYTES),
            )

        if verdict is not None:
            document["verdict"] = {
                "severity": verdict.severity,
                "action": verdict.action if verdict.action in set(Action) else None,
                "summary": words(verdict.summary, SUMMARY_LIMIT),
                "cause": words(verdict.cause, CAUSE_LIMIT),
                "next_step": words(verdict.next_step, NEXT_STEP_LIMIT),
            }
        document["history"] = [_happened(event) for event in happened]
        return json.dumps(document, ensure_ascii=False, allow_nan=False)

    async def made(lean: bool) -> tuple[str, Mapping[str, tuple[str, str]]]:
        if not strict:
            return build(lean), {}
        text, placeholders = await build_hidden(
            engine,
            lambda **kw: build(lean, **kw),
            now_ms=now_ms,
        )
        return text, placeholders.used

    text, hidden = await made(lean=False)
    if len(text.encode()) > REQUEST_BYTES:
        text, hidden = await made(lean=True)
    if len(text.encode()) > REQUEST_BYTES:
        return TOO_LARGE
    return _Data(text, (issue.id,), hidden)


def _happened(event: store.Happened) -> dict[str, Any]:
    told: dict[str, Any] = {"what": event.type, "at": iso_utc(event.at_ms)}
    if event.by is not None:
        told["by"] = event.by
    if event.severity is not None:
        told["severity"] = event.severity
    if event.gave_reason:
        told["the_owner_gave_a_reason"] = True
    return told


@dataclass(frozen=True)
class _Answered:
    text: str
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
    found: str | None = None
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


def parse_reply(text: str) -> str:
    """The reply's words, as the model gave them; `ValueError` for anything but the schema."""
    if len(text) > _MAX_ANSWER or too_deep(text, 3):
        raise ValueError("Not a conversation's answer.")
    document = json.loads(text)
    if not isinstance(document, dict) or set(document) != {"reply"}:
        raise ValueError("Not a conversation's answer.")
    reply = document["reply"]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Not a conversation's answer.")
    return reply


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
