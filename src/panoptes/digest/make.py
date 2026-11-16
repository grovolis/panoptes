"""Make the digest that is due: with the digest's model when it may be asked, as a plain list
when it may not or fails, or as a one-line all-clear when there is nothing to report; store it,
and send it to the digest channels.

It runs on the hub's notifier before notices and deliveries, so that a digest made on a tick goes
out on it. Its model request is reserved against the monthly caps as triage's are, and the time
it may take, a retry included, is the request's time-out, so that it never holds up the sending
of alerts for longer. Whatever goes wrong with the model makes a list; anything else that stops
the digest raises the `digest_failed` notice, and the digest is tried again on the next tick.
"""

import dataclasses
import functools
import json
import logging
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.digest.content import CATEGORIES, DigestInput, DigestItem, digest_input
from panoptes.digest.request import (
    DigestSummary,
    InvalidSummary,
    build_digest_request,
    parse_summary,
)
from panoptes.digest.schedule import date_text, due_period
from panoptes.model.base import (
    ErrorKind,
    ModelReply,
    ModelRequest,
    Provider,
    ProviderError,
    Usage,
    error_sentence,
)
from panoptes.model.factory import build_provider
from panoptes.model.spend import Budget, Gate, digest_gate
from panoptes.notify.message import Message, Section
from panoptes.notify.notices import digest_failed
from panoptes.pipeline.redact import Redactor
from panoptes.store.digests import DigestKind, insert_digest, last_period_end
from panoptes.store.notify import (
    NotificationSettings,
    channels_for,
    create_notification,
    get_notification_settings,
)
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, prepare_placeholders
from panoptes.triage.request import BuiltRequest, StreamRef

logger = logging.getLogger(__name__)

# A retry is not started with less time than this left of the request's time-out.
_MIN_RETRY_SECONDS = 1.0
MAX_LIST_ITEMS = 50
ALL_CLEAR_TEXT = "Nothing was new, worse, still open or fixed since the last digest."
_LABELS = {"new": "New", "worse": "Worse", "open": "Still open", "fixed": "Fixed"}
_IN_WORDS = {"new": "new", "worse": "worse", "open": "still open", "fixed": "fixed"}

# The sink takes no stream for the digest, and says so.
type DigestSink = Callable[[StreamRef | None, BuiltRequest], None]

_REASONS = {
    "no_provider": "No model is set for the digest, so it was made as a list.",
    "no_key": "No key is stored for the digest's provider, so it was made as a list.",
    "unreadable_key": (
        "The key for the digest's provider cannot be opened with this hub's secret key, so the "
        "digest was made as a list."
    ),
    "needs_price": (
        "The digest's model has no price and there is no token cap, so the digest was made as a "
        "list."
    ),
    "capped": "The monthly spending cap was reached, so the digest was made as a list.",
    "dry_run": "Dry run is on, so the digest was not sent to the model and was made as a list.",
    "invalid_answer": (
        "The model's answer could not be used, twice, so the digest was made as a list."
    ),
    "busy": "The record of spending was busy, so the digest was made as a list.",
    "placeholders": (
        "There were too many addresses and hostnames to hide, so the digest was made as a list."
    ),
    "error": (
        "Asking the model failed unexpectedly, so the digest was made as a list; the hub's log "
        "says where."
    ),
}
_PROVIDER = "provider:"


def reason_sentence(reason: str | None) -> str | None:
    """Why a digest was made without the model, for the owner; None for one written by it."""
    if reason is None:
        return None
    if reason.startswith(_PROVIDER):
        kind = reason.removeprefix(_PROVIDER)
        try:
            sentence = error_sentence(kind)  # type: ignore[arg-type]
        except KeyError:
            return "The model provider failed, so the digest was made as a list."
        return f"{sentence.removesuffix('.')}, so the digest was made as a list."
    return _REASONS.get(reason, "The digest was made as a list.")


@dataclass(frozen=True)
class DigestOutcome:
    kind: Literal["summary", "list", "all_clear", "failed"]
    digest_id: int | None
    # Why it was made without the model, as `reason_sentence` reads it.
    reason: str | None = None
    notification_id: int | None = None


async def make_digest(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    *,
    redactor: Redactor,
    dry_run_sink: DigestSink | None = None,
) -> DigestOutcome | None:
    """Make the digest due at `now_ms`; None when none is due or another maker stored it
    first."""
    async with engine.connect() as conn:
        settings = await get_notification_settings(conn)
        period = due_period(now_ms, settings, await last_period_end(conn))
    if period is None:
        return None
    try:
        return await _make(engine, box, now_ms, period, settings, redactor, dry_run_sink)
    except Exception as exc:
        sentence = _unexpected(exc, "the digest")
        try:
            async with engine.begin() as conn:
                await digest_failed(conn, period[1], sentence, now_ms)
        except Exception as failed:
            logger.error("The digest's failure could not be told: %s.", type(failed).__name__)
        return DigestOutcome("failed", None)


async def _make(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    period: tuple[int, int],
    settings: NotificationSettings,
    redactor: Redactor,
    sink: DigestSink | None,
) -> DigestOutcome | None:
    async with engine.connect() as conn:
        content = await digest_input(conn, *period)
    if content.empty:
        return await _store(
            engine, now_ms, settings, content, "all_clear", None, None, notify=settings.all_clear
        )
    async with engine.connect() as conn:
        gate = await digest_gate(conn, box, now_ms)
    summary, reason = await _summarise(engine, gate, content, redactor, sink, now_ms)
    kind: DigestKind = "list" if summary is None else "summary"
    return await _store(engine, now_ms, settings, content, kind, summary, reason, notify=True)


# --- the model ---------------------------------------------------------------------------------


class _Gathered:
    """A `hide` that hides nothing and keeps what it was given, for numbering."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.names: list[str] = []

    def __call__(self, text: str) -> str:
        self.texts.append(text)
        return text

    def name(self, text: str) -> str:
        self.names.append(text)
        return text


async def _build(
    engine: AsyncEngine, gate: Gate, content: DigestInput, redactor: Redactor
) -> tuple[BuiltRequest, Placeholders | None]:
    """The request, and under Strict its placeholders, numbered and committed before it is built
    again to be sent."""
    if gate.model is None:
        raise ValueError("The gate names no model.")
    settings = gate.settings
    build = functools.partial(
        build_digest_request,
        content,
        model=gate.model,
        max_tokens=settings.digest_max_tokens,
        effort=settings.digest_effort,
        timeout_s=float(settings.timeout_seconds),
        redactor=redactor,
    )
    if settings.privacy != "strict":
        return build(), None
    seen = _Gathered()
    build(hide=seen, hide_name=seen.name)
    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(conn, seen.texts, seen.names)
    return build(hide=placeholders.hide, hide_name=placeholders.hide_name), placeholders


async def _summarise(
    engine: AsyncEngine,
    gate: Gate,
    content: DigestInput,
    redactor: Redactor,
    sink: DigestSink | None,
    now_ms: int,
) -> tuple[DigestSummary | None, str | None]:
    """The model's summary, or None with the reason there is none."""
    dry_run = gate.reason == "dry_run" and sink is not None
    if not gate.available and not dry_run:
        return None, gate.reason
    try:
        built, placeholders = await _build(engine, gate, content, redactor)
        if dry_run and sink is not None:
            sink(None, built)
            return None, "dry_run"
        return await _ask(engine, gate, built, placeholders, now_ms)
    except TooManyPlaceholders:
        return None, "placeholders"
    except Exception as exc:
        _unexpected(exc, "the digest's request")
        return None, "error"


def _request_bytes(built: BuiltRequest) -> int:
    sent = built.request
    return (
        len(sent.fixed.encode()) + len(sent.data.encode()) + len(json.dumps(sent.schema).encode())
    )


async def _ask(
    engine: AsyncEngine,
    gate: Gate,
    built: BuiltRequest,
    placeholders: Placeholders | None,
    now_ms: int,
) -> tuple[DigestSummary | None, str | None]:
    if gate.preset is None or gate.job is None:
        raise ValueError("The gate names no provider.")
    provider = build_provider(gate.preset, gate.job, gate.key)
    budget = Budget()
    deadline = time.monotonic() + built.request.timeout_s
    try:
        for attempt in range(2):
            left = deadline - time.monotonic()
            if attempt and left < _MIN_RETRY_SECONDS:
                break
            request = dataclasses.replace(built.request, timeout_s=max(left, _MIN_RETRY_SECONDS))
            answer = await _attempt(engine, gate, provider, budget, built, request, now_ms)
            if isinstance(answer, str):
                return None, answer
            if answer is not None and placeholders is not None:
                return answer.mapped(placeholders.reveal), None
            if answer is not None:
                return answer, None
    finally:
        await provider.aclose()
    return None, "invalid_answer"


async def _attempt(
    engine: AsyncEngine,
    gate: Gate,
    provider: Provider,
    budget: Budget,
    built: BuiltRequest,
    request: ModelRequest,
    now_ms: int,
) -> DigestSummary | str | None:
    """The summary; None for an answer that cannot be used; or the reason to stop asking."""
    try:
        async with engine.connect() as conn:
            call_id = await budget.reserve(
                conn,
                job="digest",
                gate=gate,
                request_bytes=_request_bytes(built),
                max_tokens=request.max_tokens,
                stream_id=None,
                run_id=None,
                now_ms=now_ms,
            )
    except OperationalError:
        return "busy"
    if call_id is None:
        return "capped"
    body = request.data if gate.settings.keep_request_bodies else None
    try:
        reply = await provider.complete(request)
    except ProviderError as error:
        await _settle(engine, budget, call_id, error.kind, error.usage, body)
        return f"{_PROVIDER}{error.kind}"
    except Exception:
        await _settle(engine, budget, call_id, "error", None, body)
        raise
    summary = _read(reply)
    outcome = reply.stop if reply.stop != "done" else ("ok" if summary is not None else "invalid")
    await _settle(engine, budget, call_id, outcome, reply.usage, body)
    return summary


def _read(reply: ModelReply) -> DigestSummary | None:
    if reply.stop != "done":
        return None
    try:
        return parse_summary(reply.text)
    except InvalidSummary:
        return None


async def _settle(
    engine: AsyncEngine,
    budget: Budget,
    call_id: int,
    outcome: ErrorKind | str,
    usage: Usage | None,
    body: str | None,
) -> None:
    for attempt in range(2):
        try:
            async with engine.connect() as conn:
                await budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)
            return
        except OperationalError:
            if attempt:
                # The reservation stays as the call's cost, which is never less than it was.
                logger.warning("A call to the model could not be settled; its reservation stays.")


# --- storing and sending -----------------------------------------------------------------------


async def _store(
    engine: AsyncEngine,
    now_ms: int,
    settings: NotificationSettings,
    content: DigestInput,
    kind: DigestKind,
    summary: DigestSummary | None,
    reason: str | None,
    *,
    notify: bool,
) -> DigestOutcome | None:
    period = (content.start_ms, content.end_ms)
    async with engine.begin() as conn:
        digest_id = await insert_digest(
            conn,
            period=period,
            created_ms=now_ms,
            kind=kind,
            reason=reason,
            summary=None if summary is None else summary.to_json(),
            items=[item.to_json() for item in content.items],
            counts=content.counts,
            muted=content.muted,
            ignored=content.ignored,
        )
        if digest_id is None:
            return None
        notification_id = None
        if notify:
            link = None if settings.base_url is None else f"{settings.base_url}/digests/{digest_id}"
            date = date_text(content.end_ms, settings.digest_timezone)
            message = digest_message(kind, date, content, summary, reason, link)
            notification_id = await create_notification(
                conn,
                "digest",
                message,
                now_ms=now_ms,
                channels=await channels_for(conn, "digest"),
                digest_id=digest_id,
                dedupe_key=f"digest:{content.end_ms}",
            )
    return DigestOutcome(kind, digest_id, reason, notification_id)


def _line(item: DigestItem) -> str:
    line = f"{item.stream or item.source}: {item.summary or item.title}"
    if item.flapping:
        line += " (keeps coming back)"
    elif item.known_since_learning:
        line += " (there since Panoptes was installed)"
    return line


def _by_source(content: DigestInput) -> list[Section]:
    lines = []
    for source, streams in content.counts.items():
        totals: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
        for by_category in streams.values():
            for category, count in by_category.items():
                totals[category] = totals.get(category, 0) + count
        parts = [f"{count} {_IN_WORDS[c]}" for c, count in totals.items() if count]
        lines.append(f"{source}: {', '.join(parts)}")
    sections = [Section(None if n else "By source", line, True) for n, line in enumerate(lines)]
    hidden = []
    if content.muted:
        hidden.append(f"{content.muted} muted")
    if content.ignored:
        hidden.append(f"{content.ignored} ignored")
    if hidden:
        sections.append(Section(None, f"Not listed: {' and '.join(hidden)}.", False))
    return sections


def digest_message(
    kind: DigestKind,
    date: str,
    content: DigestInput,
    summary: DigestSummary | None,
    reason: str | None,
    link: str | None,
) -> Message:
    """The digest as a notification. Every title, summary and name in it is untrusted, so each
    goes in a section of its own that is escaped for the channel."""
    if kind == "all_clear":
        return Message(f"All clear for {date}", (Section(None, ALL_CLEAR_TEXT, False),), link)
    sections: list[Section] = []
    if summary is not None:
        for label, text in (
            ("What broke", summary.broke),
            ("Still broken", summary.still_broken),
            ("Can wait", summary.can_wait),
        ):
            if text:
                sections.append(Section(label, text, True))
    else:
        sentence = reason_sentence(reason)
        if sentence is not None:
            sections.append(Section(None, sentence, False))
        listed = content.items[:MAX_LIST_ITEMS]
        for category in CATEGORIES:
            lines = [_line(item) for item in listed if item.category == category]
            sections += [
                Section(_LABELS[category] if n == 0 else None, line, True)
                for n, line in enumerate(lines)
            ]
        if len(content.items) > MAX_LIST_ITEMS:
            more = len(content.items) - MAX_LIST_ITEMS
            sections.append(Section(None, f"And {more} more.", False))
    sections += _by_source(content)
    return Message(f"Digest for {date}", tuple(sections), link)


def _unexpected(exc: Exception, where: str) -> str:
    # Any message might quote a log line, a reply or an address, so only the type and the place
    # are kept.
    frames = traceback.extract_tb(exc.__traceback__)
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
    logger.error("Working on %s failed with %s at %s.", where, type(exc).__name__, place)
    return (
        f"An unexpected error ({type(exc).__name__}) stopped it; it is tried again shortly, and "
        "the hub's log says where it happened."
    )
