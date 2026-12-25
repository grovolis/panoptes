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
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.digest.content import (
    DigestDrop,
    DigestInput,
    DigestUpgrade,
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
from panoptes.learning.forgetting import _cut
from panoptes.learning.upgrades import changed_words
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
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.notify.message import Item, LaneRow, Message, Section
from panoptes.notify.notices import digest_failed
from panoptes.pipeline.maintenance import event_words
from panoptes.pipeline.redact import Redactor
from panoptes.store import spikes as spike_store
from panoptes.store import spot_checks
from panoptes.store.digests import DigestKind, insert_digest, last_period_end
from panoptes.store.folds import fold_label
from panoptes.store.lanes import HOUR_MS, MAX_LANE_HOURS, lane_cells
from panoptes.store.notify import (
    NotificationSettings,
    channels_for,
    create_notification,
    get_notification_settings,
)
from panoptes.store.spikes import NamedSpike
from panoptes.store.spot_checks import SpotCheck
from panoptes.store.views import (
    Need,
    can_wait_issue_ids,
    need_issue_ids,
    read_lanes,
    read_needs,
    source_states,
)
from panoptes.triage.privacy import Placeholders, TooManyPlaceholders, build_hidden
from panoptes.triage.request import BuiltRequest, StreamRef

logger = logging.getLogger(__name__)

# A retry is not started with less time than this left of the request's time-out.
_MIN_RETRY_SECONDS = 1.0
MAX_NEED_ROWS = 5
MAX_ALSO = 3
MAX_LANE_ROWS = 12
# Said only when nothing else would be, since a channel refuses a message with no body.
ALL_CLEAR_TEXT = "Nothing to report for this period."
LINK_TEXT = "Open the full digest"
# A need's reason in words, as the web app's Today writes them (`today/model.ts`).
_SEEN = {
    "unreachable": "Unreachable",
    "hard_rule": "Serious",
    "urgent": "Urgent",
    "worse": "Worse",
    "returned": "Returned",
    "new": "New",
    "untriaged": "Not assessed yet",
    "unread": "Not read",
    "silent": "Silent",
}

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


@dataclass(frozen=True)
class DigestGlance:
    """The dashboard as it stood at the end of the period: its needs, at most `MAX_NEED_ROWS` of
    them, and their total; a strip of `hours` for each enabled source, at most `MAX_LANE_ROWS`,
    and how many more there are.

    The two sets of issue ids decide what the message says can wait: an item is listed there only
    when it is in `can_wait_ids` and not in `need_ids`. Five rows cannot say which issues are
    needs, since a fold has no issue id and needs past the fifth are not there, so a glance built
    by hand without the sets says nothing can wait."""

    needs: Sequence[Need]
    total: int
    lanes: Sequence[LaneRow]
    more_lanes: int
    hours: int
    need_ids: frozenset[int] = frozenset()
    can_wait_ids: frozenset[int] = frozenset()


@dataclass
class _Made:
    content: DigestInput
    glance: DigestGlance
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
            made.glance,
            made.kind,
            made.summary,
            made.reason,
            # Needs at the period's end make it more than an all-clear, whatever it reported.
            notify=made.kind != "all_clear" or settings.all_clear or made.glance.total > 0,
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
        glance = await _glance(conn, content)
    if content.empty:
        return _Made(content, glance, "all_clear", None, None)
    async with engine.connect() as conn:
        gate = await digest_gate(conn, box, now_ms)
    summary, reason = await _summarise(engine, gate, content, redactor, sink, now_ms)
    return _Made(content, glance, "list" if summary is None else "summary", summary, reason)


def _period_hours(content: DigestInput) -> int:
    return max(1, round((content.end_ms - content.start_ms) / HOUR_MS))


async def _glance(conn: AsyncConnection, content: DigestInput) -> DigestGlance:
    """What the dashboard showed at the period's end, read by the dashboard's own readers so that
    the message and the dashboard never disagree."""
    end_ms = content.end_ms
    hours = min(_period_hours(content), MAX_LANE_HOURS)
    needs, total = await read_needs(conn, now_ms=end_ms, limit=MAX_NEED_ROWS)
    # The dashboard shades a lane over all its 72 hours whatever width shows it, so the strip is
    # shaded over the same hours and then cut to the period, or a host would look busier here.
    lanes = await read_lanes(conn, now_ms=end_ms, hours=MAX_LANE_HOURS)
    names = {s.id: s.name for s in await source_states(conn, now_ms=end_ms) if s.enabled}
    rows = [
        LaneRow(names[lane.source_id], lane_cells(lane)[-hours:])
        for lane in lanes.lanes
        if lane.source_id in names
    ]
    return DigestGlance(
        needs=tuple(needs),
        total=total,
        lanes=tuple(rows[:MAX_LANE_ROWS]),
        more_lanes=max(0, len(rows) - MAX_LANE_ROWS),
        hours=hours,
        need_ids=frozenset(await need_issue_ids(conn, now_ms=end_ms)),
        can_wait_ids=frozenset(await can_wait_issue_ids(conn, now_ms=end_ms)),
    )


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
    return sent.size_bytes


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
    glance: DigestGlance,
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
            # The week's spot check rides the first digest of the week that is sent anyway, and
            # is marked as told in the digest's own transaction, so that it is told once.
            week = spot_checks.week_of(now_ms, digest_zone_or_utc(settings))
            spots = await spot_checks.untold(conn, week)
            await spot_checks.mark_told(conn, [spot.id for spot in spots], now_ms)
            busier = await spike_store.in_period(conn, content.start_ms, content.end_ms)
            message = digest_message(
                kind,
                date,
                content,
                glance,
                reason,
                link,
                settings.base_url,
                spots=spots,
                spikes=busier,
            )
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


def _need_you(n: int) -> str:
    return "1 needs you" if n == 1 else f"{n:,} need you"


def _period_words(content: DigestInput) -> str:
    minutes = round((content.end_ms - content.start_ms) / 60_000)
    if minutes < 60:
        return "last minute" if minutes <= 1 else f"last {minutes} minutes"
    hours = _period_hours(content)
    if hours == 1:
        return "last hour"
    if hours < 48:
        return f"last {hours} hours"
    # Half a day rounds up, as a reader would.
    return f"last {(hours + 12) // 24} days"


def _need(need: Need, base_url: str | None) -> Item:
    """A need as Today shows it: what it is, where, why in its words, and the page Today links it
    to (the blocks of web/src/today/model.ts): the issue's, a fold's issues on its source, or else
    the source's."""
    title = fold_label(need.fold, need.folded) if need.fold else need.summary or need.title
    source = need.source.name
    where = source if need.stream is None else f"{need.stream.name} on {source}"
    link = None
    if base_url is not None and need.issue_id is not None:
        link = f"{base_url}/issues/{need.issue_id}"
    elif base_url is not None and need.fold is not None:
        link = f"{base_url}/issues?source={need.source.id}"
    elif base_url is not None:
        link = f"{base_url}/hosts/{need.source.id}"
    return Item(title, where, _SEEN.get(need.reason, need.reason.capitalize()), link)


def _also(labels: list[str]) -> str | None:
    """The topics of what can wait, each once whatever its case, in rank order."""
    kept: dict[str, str] = {}
    for label in labels:
        kept.setdefault(label.casefold(), label)
    if not kept:
        return None
    shown = list(kept.values())[:MAX_ALSO]
    more = len(kept) - len(shown)
    return f"Also: {', '.join(shown)}{f', and {more:,} more' if more else ''}."


def _window_line(window: DigestWindow) -> str:
    """The window's changes in Panoptes's words, then how many issues followed them and how many
    stopped. The names in it are untrusted, so it is an untrusted note whole."""
    words = [event_words(e.kind, e.detail, e.host) for e in window.events[:MAX_EVENTS]]
    if len(window.events) > MAX_EVENTS:
        more = len(window.events) - MAX_EVENTS
        words.append(f"{more:,} more {'change' if more == 1 else 'changes'}")
    followed = "issue" if window.began == 1 else "issues"
    return f"{'; '.join(words)}. {window.began:,} {followed} followed, {window.stopped:,} stopped."


def _drop_line(drop: DigestDrop) -> str:
    began = "issue" if drop.began == 1 else "issues"
    return f"{drop.title}. {drop.began:,} {began} began with it, {drop.stopped:,} stopped."


def _lane_notes(content: DigestInput) -> tuple[str, ...]:
    notes = [f"◆ {_drop_line(d)}" for d in content.drops[:MAX_WINDOWS]]
    notes += [f"◆ {_window_line(w)}" for w in content.maintenance[:MAX_WINDOWS]]
    if len(content.maintenance) > MAX_WINDOWS:
        more = len(content.maintenance) - MAX_WINDOWS
        notes.append(f"And {more:,} more maintenance {'window' if more == 1 else 'windows'}.")
    return tuple(notes)


def _not_listed(content: DigestInput) -> str | None:
    hidden = [
        f"{count:,} {what}"
        for count, what in (
            (content.muted, "muted"),
            (content.ignored, "ignored"),
        )
        if count > 0
    ]
    return f"Not listed: {_joined(hidden)}." if hidden else None


def _axis(hours: int) -> tuple[str, str, str]:
    # Under two hours a middle would say "0 h ago" beside "now".
    middle = f"{hours // 2} h ago" if hours >= 2 else ""
    return f"{hours} h ago", middle, "now"


def _upgrade_sentence(upgrades: Sequence[DigestUpgrade]) -> str:
    changed = changed_words(sum(u.new for u in upgrades), sum(u.gone for u in upgrades))
    if len(upgrades) == 1:
        [only] = upgrades
        return (
            f"After the upgrade of {_cut(only.stream)} on {_cut(only.host)}, {changed};"
            " see the Tuning page."
        )
    return f"After the upgrades of {len(upgrades):,} streams, {changed}; see the Tuning page."


ALONE_BEGINS = (
    "From tonight Panoptes makes the changes that are safe to make by itself and lists each on"
    " the Tuning page, where you can undo any of them or turn this off."
)


def _plural(n: int, one: str) -> str:
    return f"{n:,} {one}" if n == 1 else f"{n:,} {one}s"


def _alone_line(content: DigestInput) -> list[Section]:
    """What Panoptes did without the owner in the period, in counts and its own words."""
    done = content.alone
    parts = [
        words
        for n, words in (
            (done.applied, f"made {_plural(done.applied, 'change')}"),
            (done.trials, f"began {_plural(done.trials, 'trial')}"),
            (done.kept, f"kept {_plural(done.kept, 'trial')}"),
            (
                done.taken_back,
                f"took {_plural(done.taken_back, 'trial')} back because the service got worse",
            ),
        )
        if n
    ]
    if not parts:
        return []
    said = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    text = f"Without you, Panoptes {said}. Each is on the Tuning page, where you can undo it."
    return [Section(None, text, False)]


def _suggestions_line(content: DigestInput) -> list[Section]:
    n = content.suggestions
    if content.upgrades:
        text = _upgrade_sentence(content.upgrades)
        if n > 0:
            others = "1 other new suggestion" if n == 1 else f"{n:,} other new suggestions"
            text += f" It has {others} too."
        # The names are from the host's own containers, so the sentence is untrusted whole.
        return [Section(None, text, True)]
    if n <= 0:
        return []
    what = "1 new suggestion" if n == 1 else f"{n:,} new suggestions"
    return [Section(None, f"{what} on the Tuning page.", False)]


SPIKES_LABEL = "Busier than usual"
# The busiest named, the rest counted.
MAX_SPIKES = 5


def _spikes_section(found: Sequence[NamedSpike]) -> list[Section]:
    """The streams that logged far more than usual in the period, the busiest first. Their names
    are the watched systems', so the section is untrusted text."""
    if not found:
        return []
    said = []
    for named in found[:MAX_SPIKES]:
        spike, where = named.spike, f"{named.stream} on {named.source}"
        if spike.usual > 0:
            said.append(
                f"{where} logged {spike.times_usual:,} times its usual hour "
                f"({spike.lines:,} lines against about {spike.usual:,})"
            )
        else:
            said.append(
                f"{where} logged {spike.lines:,} lines in an hour, where it usually logs next to "
                "none"
            )
    text = "; ".join(said)
    more = len(found) - MAX_SPIKES
    text += f", and {more:,} more." if more > 0 else "."
    return [Section(SPIKES_LABEL, text, True)]


SPOTS_LABEL = "To check"


def _spots_section(spots: Sequence[SpotCheck]) -> list[Section]:
    """The week's spot check: what Panoptes kept from the owner as noise, named so that they can
    say whether each silence was right. The titles and names are from logs, so the whole section
    is untrusted text."""
    if not spots:
        return []
    named = "; ".join(
        f"{_cut(spot.title)} ({spot.stream + ' on ' if spot.stream else ''}{spot.source})"
        for spot in spots
    )
    text = (
        f"Kept from you as noise this week: {named}. Say whether each was right on the Tuning"
        " page, under Learning."
    )
    return [Section(SPOTS_LABEL, text, True)]


def digest_message(
    kind: DigestKind,
    date: str,
    content: DigestInput,
    glance: DigestGlance,
    reason: str | None,
    link: str | None,
    base_url: str | None,
    *,
    spots: Sequence[SpotCheck] = (),
    spikes: Sequence[NamedSpike] = (),
) -> Message:
    """The digest as a notification: what needs the owner as the dashboard had it at the period's
    end, under each source's strip of hours, then a line for what can wait and a count of what
    was cleared. The model's texts are the web page's. Every title, topic and name is untrusted.

    An all-clear is decided by what the period reported, for what is stored; a need at the
    period's end, such as a source out of reach with no issue yet, still makes it a digest."""
    waiting = [
        item
        for item in content.items
        if item.category != "fixed"
        and any(member in glance.can_wait_ids for member in item.members)
        and not any(member in glance.need_ids for member in item.members)
    ]
    cleared = sum(item.category == "fixed" for item in content.items)
    total = glance.total
    if total:
        title = f"Digest for {date}: {_need_you(total)}"
    elif kind == "all_clear":
        title = f"All clear for {date}"
    else:
        title = f"Digest for {date}: nothing needs you"
    small = [
        words
        for count, words in (
            (len(waiting), f"{len(waiting):,} can wait"),
            (cleared, f"{cleared:,} cleared"),
        )
        if count
    ]
    sections: list[Section] = []
    # A fold stands for as many needs as it holds.
    shown = sum(need.folded for need in glance.needs)
    if total > shown:
        sections.append(Section(None, f"And {total - shown:,} more that need you.", False))
    also = _also([item.topic or item.title for item in waiting])
    if also:
        sections.append(Section(None, also, True))
    if cleared:
        sections.append(Section(None, f"Cleared: {cleared:,}.", False))
    note = _not_listed(content)
    if note:
        sections.append(Section(None, note, False))
    if kind == "list" and (sentence := reason_sentence(reason)):
        sections.append(Section(None, sentence, False))
    sections.extend(_suggestions_line(content))
    if content.alone_begins:
        sections.append(Section(None, ALONE_BEGINS, False))
    sections.extend(_alone_line(content))
    sections.extend(_spikes_section(spikes))
    notes = _lane_notes(content)
    if not (total or small or notes or sections):
        sections.append(Section(None, ALL_CLEAR_TEXT, False))
    # Last, and after the all-clear is decided: a check is no news of the watched systems.
    sections.extend(_spots_section(spots))
    return Message(
        title,
        tuple(sections),
        link,
        headline=f"{_need_you(total)}." if total else "Nothing needs you.",
        footer=FOOTER,
        lanes=tuple(glance.lanes),
        lanes_axis=_axis(glance.hours) if glance.lanes else None,
        needs=tuple(_need(need, base_url) for need in glance.needs),
        link_text=LINK_TEXT,
        kicker=f"{date} · {_period_words(content)}",
        subline=" · ".join(small) or None,
        lane_notes=notes,
        more_lanes=glance.more_lanes,
    )
