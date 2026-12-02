"""Make the digest that is due: with the digest's model when it may be asked, as a plain list
when it may not or fails, or as a one-line all-clear when there is nothing to report; store it,
and send it to the digest channels.

It runs on the hub's notifier before notices and deliveries, so that a digest made on a tick goes
out on it. Its model request is reserved against the monthly caps as triage's are, and the time
it may take, a retry included, is the request's time-out, so that it never holds up the sending
of alerts for longer. Whatever goes wrong with the model makes a list. Anything else that stops
the digest is tried again after 5, 15 and then every 60 minutes, with what the model wrote kept in
memory so that it is never asked twice for one period; the `digest_failed` notice is raised once
the failure has lasted an hour or three attempts, so that a passing hitch tells the owner nothing.
"""

import dataclasses
import functools
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.digest.content import (
    CATEGORIES,
    DigestInput,
    DigestItem,
    DigestWindow,
    digest_input,
)
from panoptes.digest.request import (
    MAX_EVENTS,
    MAX_WINDOWS,
    DigestSummary,
    InvalidSummary,
    build_digest_request,
    parse_summary,
)
from panoptes.digest.schedule import date_text, due_period
from panoptes.errors import log_unexpected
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
from panoptes.notify.message import Item, Message, Section
from panoptes.notify.notices import digest_failed
from panoptes.pipeline.maintenance import event_words
from panoptes.pipeline.redact import Redactor
from panoptes.store.digests import DigestKind, insert_digest, last_period_end
from panoptes.store.notify import (
    NotificationSettings,
    channels_for,
    create_notification,
    get_notification_settings,
)
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, build_hidden
from panoptes.triage.request import BuiltRequest, StreamRef

logger = logging.getLogger(__name__)

# A retry is not started with less time than this left of the request's time-out.
_MIN_RETRY_SECONDS = 1.0
MAX_LIST_ITEMS = 50
ALL_CLEAR_TEXT = "Nothing to report for this period."
_LABELS = {"new": "New", "worse": "Worse", "open": "Still open", "fixed": "Fixed"}
_IN_WORDS = {"new": "new", "worse": "worse", "open": "still open", "fixed": "fixed"}

# The sink takes no stream for the digest, and says so.
type DigestSink = Callable[[StreamRef | None, BuiltRequest], None]

_REASONS = {
    "no_provider": "No model provider is set up for the digest, so it was made as a list.",
    "no_key": "No key is stored for the digest's model provider, so it was made as a list.",
    "unreadable_key": (
        "The key for the digest's model provider cannot be opened with this hub's secret key, so "
        "the digest was made as a list."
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


# The wait after each failed attempt at one period's digest, by the number of failures so far;
# the last repeats.
RETRY_DELAYS_MS = (5 * 60_000, 15 * 60_000, 60 * 60_000)
# The failure is told once it has lasted this long or failed this often.
TELL_AFTER_MS = 60 * 60_000
TELL_AFTER_ATTEMPTS = 3


@dataclass
class _Made:
    content: DigestInput
    kind: DigestKind
    summary: DigestSummary | None
    reason: str | None


@dataclass
class _Attempts:
    period: tuple[int, int]
    made: _Made | None = None
    failures: int = 0
    first_failure_ms: int | None = None
    retry_at_ms: int = 0
    # The failure has lasted long enough, or been tried often enough, to be told.
    failing: bool = False
    told: bool = False


class DigestState:
    """What the digest step remembers between ticks about the period it is making: the content
    and the model's answer once it has them, and its failures. It lives with the notifier, so a
    restart starts the period afresh."""

    def __init__(self) -> None:
        self._attempts: _Attempts | None = None
        # A failure told for a period that a later digest time replaced before it was made. Kept
        # here rather than on the new period's attempts, whose own notice waits as before.
        self._failing_before = False

    def attempts(self, period: tuple[int, int]) -> _Attempts:
        if self._attempts is None or self._attempts.period != period:
            if self._attempts is not None:
                self._failing_before = self._failing_before or self._attempts.failing
            self._attempts = _Attempts(period)
        return self._attempts

    def clear(self) -> None:
        self._attempts = None
        self._failing_before = False

    @property
    def failing(self) -> bool:
        """Whether a digest has failed long or often enough to be told, and none has been made
        since, across a digest time that came while it was failing. The heartbeat is held back
        meanwhile."""
        return self._failing_before or (self._attempts is not None and self._attempts.failing)


async def make_digest(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    *,
    redactor: Redactor,
    dry_run_sink: DigestSink | None = None,
    state: DigestState | None = None,
    not_before_ms: int | None = None,
) -> DigestOutcome | None:
    """Make the digest due at `now_ms`; None when none is due, when it waits to be tried again
    after a failure, or when another maker stored it first. `state` carries what one failed
    attempt learned to the next; without it each call starts afresh. `not_before_ms`, the time
    the hub started, holds the first digest ever until a digest time after it."""
    state = state or DigestState()
    async with engine.connect() as conn:
        settings = await get_notification_settings(conn)
        period = due_period(
            now_ms, settings, await last_period_end(conn), not_before_ms=not_before_ms
        )
    if period is None:
        state.clear()
        return None
    attempts = state.attempts(period)
    if now_ms < attempts.retry_at_ms:
        return None
    try:
        if attempts.made is None:
            attempts.made = await _make(engine, box, now_ms, period, redactor, dry_run_sink)
        made = attempts.made
        outcome = await _store(
            engine,
            now_ms,
            settings,
            made.content,
            made.kind,
            made.summary,
            made.reason,
            notify=made.kind != "all_clear" or settings.all_clear,
        )
    except Exception as exc:
        await _failed(engine, attempts, exc, now_ms)
        return DigestOutcome("failed", None)
    state.clear()
    return outcome


async def _failed(engine: AsyncEngine, attempts: _Attempts, exc: Exception, now_ms: int) -> None:
    attempts.failures += 1
    if attempts.first_failure_ms is None:
        attempts.first_failure_ms = now_ms
    # The first failure of a period is the news; the retries of one that persists are not.
    level = logging.ERROR if attempts.failures == 1 else logging.WARNING
    log_unexpected(logger, "the digest", exc, level=level)
    delay = RETRY_DELAYS_MS[min(attempts.failures, len(RETRY_DELAYS_MS)) - 1]
    attempts.retry_at_ms = now_ms + delay
    lasting = now_ms - attempts.first_failure_ms >= TELL_AFTER_MS
    if lasting or attempts.failures >= TELL_AFTER_ATTEMPTS:
        attempts.failing = True
    if attempts.told or not attempts.failing:
        return
    sentence = (
        f"An unexpected error ({type(exc).__name__}) stopped it; it is tried again 5 minutes "
        "later, then 15 minutes after that, and then every hour, and the hub's log says where it "
        "happened."
    )
    try:
        async with engine.begin() as conn:
            await digest_failed(conn, attempts.period[1], sentence, now_ms)
        attempts.told = True
    except Exception as failed:
        logger.error("The digest's failure could not be told: %s.", type(failed).__name__)


async def _make(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    period: tuple[int, int],
    redactor: Redactor,
    sink: DigestSink | None,
) -> _Made:
    async with engine.connect() as conn:
        content = await digest_input(conn, *period)
    if content.empty:
        return _Made(content, "all_clear", None, None)
    async with engine.connect() as conn:
        gate = await digest_gate(conn, box, now_ms)
    summary, reason = await _summarise(engine, gate, content, redactor, sink, now_ms)
    return _Made(content, "list" if summary is None else "summary", summary, reason)


# --- the model ---------------------------------------------------------------------------------


async def _build(
    engine: AsyncEngine, gate: Gate, content: DigestInput, redactor: Redactor, now_ms: int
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
    return await build_hidden(engine, build, now_ms=now_ms)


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
        built, placeholders = await _build(engine, gate, content, redactor, now_ms)
        if dry_run and sink is not None:
            sink(None, built)
            return None, "dry_run"
        return await _ask(engine, gate, built, placeholders, now_ms)
    except TooManyPlaceholders:
        return None, "placeholders"
    except Exception as exc:
        log_unexpected(logger, "the digest's request", exc)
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
            learning=content.learning,
        )
        if digest_id is None:
            return None
        notification_id = None
        if notify:
            link = None if settings.base_url is None else f"{settings.base_url}/digests/{digest_id}"
            date = date_text(content.end_ms, settings.digest_timezone)
            message = digest_message(kind, date, content, summary, reason, link, settings.base_url)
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


FOOTER = "Sent because this channel takes the digest. Change it in Settings, Notifications."


def _joined(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count:,} times"


def _item(item: DigestItem, base_url: str | None) -> Item:
    """A problem as the web app's digest page shows it: where it is, how often it was seen (not
    for an observation, which has no count, or for none in the period) and whether it keeps
    coming back or was there since learning."""
    where = item.source if item.stream is None else f"{item.stream} on {item.source}"
    # A log issue still open from before may not have been seen in the period at all.
    seen = [] if item.kind == "observation" or not item.count else [f"Seen {_times(item.count)}"]
    if item.flapping:
        seen.append("Keeps coming back")
    if item.known_since_learning:
        seen.append("There since learning")
    link = None if base_url is None else f"{base_url}/issues/{item.issue_id}"
    return Item(item.summary or item.title, where, " · ".join(seen), link)


def _totals(items: Sequence[DigestItem]) -> dict[str, int]:
    totals: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
    for item in items:
        totals[item.category] += 1
    return totals


def _headline(content: DigestInput) -> str:
    totals = _totals(content.items)
    parts = [f"{count:,} {_IN_WORDS[c]}" for c, count in totals.items() if count]
    if not parts and content.maintenance:
        # Maintenance alone still makes a digest; its headline says what there is.
        count = len(content.maintenance)
        return f"{count:,} maintenance {'window' if count == 1 else 'windows'}"
    return _joined(parts)


def _window_line(window: DigestWindow) -> str:
    """The window's changes in Panoptes's words, then how many issues followed them and how many
    stopped. The names in it are untrusted, so it goes in an untrusted section whole."""
    words = [event_words(e.kind, e.detail, e.host) for e in window.events[:MAX_EVENTS]]
    if len(window.events) > MAX_EVENTS:
        more = len(window.events) - MAX_EVENTS
        words.append(f"{more:,} more {'change' if more == 1 else 'changes'}")
    followed = "issue" if window.began == 1 else "issues"
    return f"{'; '.join(words)}. {window.began:,} {followed} followed, {window.stopped:,} stopped."


def _maintenance_sections(content: DigestInput) -> list[Section]:
    sections = [Section(None, _window_line(w), True) for w in content.maintenance[:MAX_WINDOWS]]
    if len(content.maintenance) > MAX_WINDOWS:
        more = len(content.maintenance) - MAX_WINDOWS
        windows = "window" if more == 1 else "windows"
        sections.append(Section(None, f"And {more:,} more maintenance {windows}.", False))
    return sections


def _counts(content: DigestInput) -> tuple[tuple[str, ...], ...]:
    if not content.counts:
        # A table of nothing under a header row says nothing; the note, if any, is a section.
        return ()
    rows: list[tuple[str, ...]] = [("Source", *(_LABELS[c] for c in CATEGORIES))]
    for source, streams in content.counts.items():
        totals: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
        for by_category in streams.values():
            for category, count in by_category.items():
                totals[category] = totals.get(category, 0) + count
        rows.append((source, *(f"{totals[c]:,}" for c in CATEGORIES)))
    note = _not_listed(content)
    return (*rows, (note,)) if note else tuple(rows)


def _not_listed(content: DigestInput) -> str | None:
    hidden = [
        f"{count:,} {what}"
        for count, what in (
            (len(content.items) - MAX_LIST_ITEMS, f"past the first {MAX_LIST_ITEMS}"),
            (content.muted, "muted"),
            (content.ignored, "ignored"),
            (content.learning, "found while learning"),
        )
        if count > 0
    ]
    return f"Not listed: {_joined(hidden)}." if hidden else None


def _suggestions_line(content: DigestInput) -> list[Section]:
    n = content.suggestions
    if n <= 0:
        return []
    what = "1 new suggestion" if n == 1 else f"{n:,} new suggestions"
    return [Section(None, f"{what} on the Learning page.", False)]


def digest_message(
    kind: DigestKind,
    date: str,
    content: DigestInput,
    summary: DigestSummary | None,
    reason: str | None,
    link: str | None,
    base_url: str | None,
) -> Message:
    """The digest as a notification: the state in a few words, the model's three texts or why
    there are none, the problems by category, linked to their pages when the hub's address is
    set, and the counts by source. Every title, summary and name in it is untrusted."""
    if kind == "all_clear":
        # A problem muted, ignored or found while learning may still be going on, so the
        # all-clear says it is there.
        note = _not_listed(content)
        quiet = [Section(None, ALL_CLEAR_TEXT, False)]
        if note:
            quiet.append(Section(None, note, False))
        quiet.extend(_suggestions_line(content))
        return Message(f"All clear for {date}", tuple(quiet), link, footer=FOOTER)
    # The windows lead whatever wrote the rest: a model may leave them out, and the owner must
    # still see them.
    sections: list[Section] = _maintenance_sections(content)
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
    items = tuple(
        (_LABELS[category], tuple(_item(item, base_url) for item in group))
        for category in CATEGORIES
        if (group := [item for item in listed if item.category == category])
    )
    if not content.counts and (note := _not_listed(content)):
        sections.append(Section(None, note, False))
    sections.extend(_suggestions_line(content))
    return Message(
        f"Digest for {date}",
        tuple(sections),
        link,
        headline=_headline(content),
        items=items,
        counts=_counts(content),
        footer=FOOTER,
    )
