"""An assessment of one issue that the owner asked for from its page.

It is a pass's triage request holding that issue alone, sent while the owner waits: the same
gate, budget, privacy level, parser and verdict write, so that it obeys the spending cap, the
dry-run switch and Strict, and none of the safety rules has a second copy. It differs from a pass
in three ways: it is sent whatever would have kept a pass from sending it (a mute, a pin, the
triage level), since the owner asked; it never queues an alert, since the owner is
looking at the issue; and an issue with nothing pending is sent with the reason "asked".

A program's preview (`preview_issue`) is the same request under the same claim, answered and never
saved: it records the call's cost, which the cap must count, and nothing else, so that a program
can learn what the model thinks without changing what the owner or a pass will find."""

import contextlib
import dataclasses
import functools
import logging
from collections import deque
from dataclasses import dataclass
from typing import Literal, get_args

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import ErrorKind, error_sentence
from panoptes.model.factory import build_provider
from panoptes.model.spend import Gate, spend_state, triage_gate
from panoptes.model.status import GATE_SENTENCES
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store import linked as linked_store
from panoptes.store import precedents
from panoptes.store import spikes as spike_store
from panoptes.store import triage as store
from panoptes.store.maintenance import MAINTENANCE_LOOKBACK_MS, recent_events
from panoptes.store.model import LAST_ERROR, clear_last_error
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.triage import PendingIssue, Verdict
from panoptes.triage.actions import ACTION_REASON_LIMIT, fits
from panoptes.triage.phase import (
    _REASONS,
    CHANGES_PER_STREAM,
    Reason,
    _attempt,
    _Count,
    _of_baseline,
    _rate,
    _Request,
    _Sender,
    _Unusable,
    _verdict,
    given_by,
)
from panoptes.triage.privacy import (
    Placeholders,
    TooManyPlaceholders,
    UnpreparedValue,
    build_hidden,
    known_placeholders,
)
from panoptes.triage.privacy import prepare_placeholders as _prepare
from panoptes.triage.request import (
    REQUEST_BYTES,
    BuiltRequest,
    Change,
    Sample,
    SpikeRef,
    StreamRef,
    TriageGroup,
    build_request,
)
from panoptes.triage.response import (
    CAUSE_LIMIT,
    NEXT_STEP_LIMIT,
    SUMMARY_LIMIT,
    GroupVerdict,
    revealed_topic,
    tidy,
)

logger = logging.getLogger(__name__)

_HOUR_MS = 3_600_000

NO_SUCH_ISSUE = "No such issue."
ALREADY_ASSESSING = "This issue is already being assessed."
UNUSABLE = "The model's answer could not be used. Nothing was changed."
UNEXPECTED = "The assessment could not be made. Try again in a moment."
TOO_LARGE = "This issue's request is too large to send, even with one sample."
UNPREPARED = (
    "Strict privacy has not yet numbered a private value this request would carry, and a preview "
    "numbers none, so nothing was sent. A pass that sends the issue, or the owner's assessment, "
    "numbers it."
)
# A program's previews across the hub in a rolling hour, so that one steered into asking again and
# again spends a bounded amount.
PREVIEWS_PER_HOUR = 10
TOO_MANY_PREVIEWS = (
    "Ten assessments were previewed in the last hour, the most allowed, so nothing was sent; "
    "ask again later."
)
KEPT_FOR_TRIAGE = (
    "This month's spending on the model has reached 80 % of its cap, and the rest is kept for "
    "the passes, so nothing was sent."
)
TOO_MANY_PLACEHOLDERS = (
    "Strict privacy has numbered as many private values as it keeps, so nothing was sent."
)
# Keyed by the gate's reason, and by the kinds a refused reservation records.
REFUSED: dict[str, str] = {
    **{str(reason): sentence for reason, sentence in GATE_SENTENCES.items()},
    "no_provider": "No model provider is set up, so nothing was sent.",
    "no_key": "The model provider's key is not set, so nothing was sent.",
    "capped": "The monthly spending cap was reached, so nothing was sent.",
    "dry_run": "Dry run is on, so nothing was sent to the model.",
    "busy": "The record of spending was busy, so nothing was sent. Try again in a moment.",
}


def provider_refused(kind: str) -> str:
    """The model provider's failure in its own fixed sentence, never its kind's code."""
    sentence = _ERROR_SENTENCES.get(kind, "The model provider could not be used.")
    return f"{sentence} Nothing was changed."


_ERROR_SENTENCES: dict[str, str] = {kind: error_sentence(kind) for kind in get_args(ErrorKind)}


class Previews:
    """The previews admitted in the last hour, across every grant, kept in memory: a restart
    forgets them, which costs at most one more hour's allowance."""

    def __init__(self) -> None:
        self._admitted: deque[int] = deque()

    def admitted(self, now_ms: int) -> int:
        while self._admitted and not 0 <= now_ms - self._admitted[0] < _HOUR_MS:
            self._admitted.popleft()
        # A time ahead of now is one from before the clock was put back, and holds nothing.
        while self._admitted and self._admitted[-1] > now_ms:
            self._admitted.pop()
        return len(self._admitted)

    def admit(self, now_ms: int) -> bool:
        if self.admitted(now_ms) >= PREVIEWS_PER_HOUR:
            return False
        self._admitted.append(now_ms)
        return True

    def give_back(self, now_ms: int) -> None:
        """For a preview admitted at `now_ms` that sent nothing, so it costs no allowance."""
        with contextlib.suppress(ValueError):
            self._admitted.remove(now_ms)


class Assessing:
    """The issues being assessed now, so that a second click sends nothing."""

    def __init__(self) -> None:
        self._ids: set[int] = set()

    def claim(self, issue_id: int) -> bool:
        if issue_id in self._ids:
            return False
        self._ids.add(issue_id)
        return True

    def release(self, issue_id: int) -> None:
        self._ids.discard(issue_id)


@dataclass(frozen=True)
class Assessed:
    # None when a verdict was written, or a pass's verdict written meanwhile stands.
    refused: str | None


# Why a preview was refused, as a program can act on it: `cannot` when this hub cannot make it as
# things stand, however soon it is asked again; `spent` when the share of the cap a preview may use
# is used; `busy` when asking again shortly may get past it.
PreviewRefusal = Literal["no_issue", "cannot", "spent", "busy"]


@dataclass(frozen=True)
class Previewed:
    """The verdict a preview was given, or why there is none (`refused`, with its `code`).
    `names` holds the issue's host's name, which the verdict may run into other words; the
    stream's is hidden only as a word of its own, as every stream's is already."""

    verdict: Verdict | None
    refused: str | None = None
    code: PreviewRefusal | None = None
    names: tuple[str, ...] = ()
    # Whether the issue's page would offer the verdict's action now, so a preview never suggests
    # what the owner could not press, such as an ignore of a hard rule.
    action_fits: bool = False


@dataclass(frozen=True)
class _Answer:
    issue: PendingIssue
    verdict: Verdict
    reason: Reason
    baseline: bool


async def assess_issue(
    engine: AsyncEngine,
    box: SecretBox,
    issue_id: int,
    now_ms: int,
    *,
    redactor: Redactor,
    assessing: Assessing,
) -> Assessed:
    if not assessing.claim(issue_id):
        return Assessed(ALREADY_ASSESSING)
    try:
        answer = await _ask(engine, box, issue_id, now_ms, redactor)
        if isinstance(answer, str):
            return Assessed(answer)
        await _save(engine, answer, now_ms)
        return Assessed(None)
    except Exception as exc:
        # By its type alone, as a pass logs one: the message could quote a log line or a reply.
        log_unexpected(logger, "an assessment the owner asked for", exc)
        return Assessed(UNEXPECTED)
    finally:
        assessing.release(issue_id)


async def preview_issue(
    engine: AsyncEngine,
    box: SecretBox,
    issue_id: int,
    now_ms: int,
    *,
    redactor: Redactor,
    assessing: Assessing,
    previews: Previews,
) -> Previewed:
    """The verdict an assessment would write, written nowhere. The call is reserved and settled
    in the spend ledger as any other, under the same claim, gate and privacy level as the owner's
    assessment; nothing else is written: no verdict or event, no fact counted as used, no
    placeholder numbered or stamped, no provider error recorded or cleared, no request body.
    Unlike the owner's, it is held to `PREVIEWS_PER_HOUR` across the hub and to 80 % of each
    monthly cap, so that a program can never spend what the passes need."""
    if not assessing.claim(issue_id):
        return _refused(ALREADY_ASSESSING)
    try:
        answer = await _ask(engine, box, issue_id, now_ms, redactor, previews=previews)
    except Exception as exc:
        log_unexpected(logger, "an assessment previewed for a program", exc)
        return _refused(UNEXPECTED)
    finally:
        assessing.release(issue_id)
    if isinstance(answer, str):
        return _refused(answer)
    issue = answer.issue
    action = answer.verdict.action
    shown = fits(
        action,
        kind=issue.kind,
        stream_id=issue.stream_id,
        status=str(issue.status),
        muted=issue.muted_until_ms is not None and issue.muted_until_ms > now_ms,
        hard_rule=issue.hard_rule,
    )
    return Previewed(answer.verdict, names=(issue.source_name,), action_fits=shown)


def _refused(sentence: str) -> Previewed:
    if sentence == NO_SUCH_ISSUE:
        return Previewed(None, sentence, "no_issue")
    if sentence == KEPT_FOR_TRIAGE:
        return Previewed(None, sentence, "spent")
    return Previewed(None, sentence, "cannot" if sentence in _CANNOT else "busy")


# Refusals that asking again will not get past until the owner changes something. A refused key
# or request is the provider's word on the hub's settings, which only the owner can change.
_CANNOT = frozenset(
    {
        TOO_LARGE,
        TOO_MANY_PLACEHOLDERS,
        UNPREPARED,
        provider_refused("auth"),
        provider_refused("refused_request"),
        *(sentence for reason, sentence in REFUSED.items() if reason not in ("capped", "busy")),
    }
)


def _reason(issue: PendingIssue, baseline: bool) -> Reason:
    if issue.hard_rule:
        return "hard_rule"
    if baseline:
        return "baseline"
    return _REASONS.get(issue.status, "asked")


async def _ask(
    engine: AsyncEngine,
    box: SecretBox,
    issue_id: int,
    now_ms: int,
    redactor: Redactor,
    *,
    previews: Previews | None = None,
) -> _Answer | str:
    """The model's verdict on the issue, or the sentence that says why there is none. The call is
    reserved and settled in the spend ledger either way. Unless `preview`, it also counts the
    facts it carried as used, numbers and stamps Strict's placeholders, keeps the request body
    when the owner asked for that, and records or clears the provider's error, as a pass does.
    A preview (`previews` given) is also refused from 80 % of either cap and past the hourly
    allowance, which it takes only once nothing but sending is left, and gives back if nothing
    was sent."""
    preview = previews is not None
    async with engine.connect() as conn:
        issue = await store.issue_for_triage(conn, issue_id, now_ms - now_ms % _HOUR_MS)
        if issue is None:
            return NO_SUCH_ISSUE
        gate = await triage_gate(conn, box, now_ms)
        if not gate.available:
            if preview and gate.reason == "capped":
                return KEPT_FOR_TRIAGE
            return REFUSED.get(gate.reason or "", REFUSED["no_provider"])
        if preview and (await spend_state(conn, gate.settings, now_ms)).state != "ok":
            return KEPT_FOR_TRIAGE
        settings = await get_pipeline_settings(conn)
        samples = (await store.recent_samples(conn, [issue.id], settings.triage_samples)).get(
            issue.id, []
        )
        changes: list[Change] = []
        if issue.stream_id is not None:
            found = await store.recent_changes(conn, {issue.stream_id}, CHANGES_PER_STREAM)
            changes = found.get(issue.stream_id, [])
        topics = await store.open_topics(conn)
        names = await store.source_names(conn)
        maintenance = await recent_events(conn, since_ms=now_ms - MAINTENANCE_LOOKBACK_MS)
        carried = facts_store.chosen(
            await facts_store.all_facts(conn), issue.source_id, issue.stream_id
        )
        before = (await precedents.told(conn, [issue.id], now_ms)).get(issue.id)
        nearby = (await linked_store.nearby_changes(conn, [issue.id])).get(issue.id, [])
        spike = (await spike_store.for_issues(conn, [issue.id])).get(issue.id)
    # Found by its source's first read: there before anyone was watching, so it never alerts, as
    # a pass treats it.
    baseline = _of_baseline(issue)
    reason = _reason(issue, baseline)

    def group(lean: bool) -> TriageGroup:
        kept = [Sample(s.at_ms, s.text) for s in samples[-1:]] if lean else list(samples)
        return TriageGroup(
            issue_id=issue.id,
            kind=issue.kind,
            title=issue.title,
            level=issue.level,
            count=issue.count,
            first_seen_ms=issue.first_seen_ms,
            last_seen_ms=issue.last_seen_ms,
            rate_vs_baseline=_rate(issue),
            reason=reason,
            samples=kept,
            changes=changes,
            before=before,
            nearby=() if lean else nearby,
            spike=None if spike is None else SpikeRef(spike.lines, spike.usual, spike.times_usual),
        )

    if gate.model is None or gate.preset is None or gate.job is None:
        return REFUSED["no_provider"]
    stream = StreamRef(issue.source_name, issue.stream_name, issue.image)
    fact_ids = tuple(fact.id for fact in carried)
    # A preview numbers no value Strict has not numbered already: the table is the hub's own
    # record for triage, and a program's question is no reason to add to it.
    prepare = known_placeholders if preview else _prepare

    async def make(lean: bool) -> tuple[BuiltRequest, Placeholders | None]:
        build = functools.partial(
            build_request,
            stream,
            [group(lean)],
            about=gate.settings.about_setup,
            model=str(gate.model),
            timeout_s=float(gate.settings.timeout_seconds),
            redactor=redactor,
            topics=topics,
            hide_names=names,
            maintenance=maintenance,
            facts=[fact.text for fact in carried],
        )
        if gate.settings.privacy != "strict":
            made, placeholders = build(), None
        else:
            made, placeholders = await build_hidden(engine, build, prepare, now_ms=now_ms)
        return dataclasses.replace(made, fact_ids=fact_ids), placeholders

    try:
        built, placeholders = await make(lean=False)
        if built.data_bytes > REQUEST_BYTES:
            built, placeholders = await make(lean=True)
    except TooManyPlaceholders:
        return TOO_MANY_PLACEHOLDERS
    except UnpreparedValue:
        if not preview:
            raise
        return UNPREPARED
    if built.data_bytes > REQUEST_BYTES:
        return TOO_LARGE
    request = _Request(stream, [issue], {issue.id} if baseline else set())
    request.built, request.placeholders = built, placeholders
    # Taken here, with no wait between the count and the taking, so that previews asked at once
    # cannot all see room, and so that every refusal above costs nothing.
    if previews is not None and not previews.admit(now_ms):
        return TOO_MANY_PREVIEWS
    count = _Count()
    try:
        return await _send(engine, gate, request, issue, reason, baseline, now_ms, count, preview)
    finally:
        # A preview refused at the reservation, or failing before it, sent nothing.
        if previews is not None and not count.calls:
            previews.give_back(now_ms)


async def _send(
    engine: AsyncEngine,
    gate: Gate,
    request: _Request,
    issue: PendingIssue,
    reason: Reason,
    baseline: bool,
    now_ms: int,
    count: _Count,
    preview: bool,
) -> _Answer | str:
    if gate.preset is None or gate.job is None or request.built is None:
        raise ValueError("The gate is closed or the request was not built.")
    placeholders = request.placeholders
    provider = build_provider(gate.preset, gate.job, gate.key)
    sender = _Sender(engine, gate, provider, None, now_ms, count, preview=preview)
    try:
        answer = None
        for _ in range(2):
            try:
                answer = await _attempt(sender, request)
            except _Unusable:
                continue
            break
        else:
            if not preview:
                await _clear_error(engine)
            return UNUSABLE
    finally:
        with contextlib.suppress(Exception):
            await provider.aclose()
    if answer is None:
        kind = sender.last_error or "error"
        if not preview:
            async with engine.begin() as conn:
                await set_setting(conn, LAST_ERROR, {"kind": kind, "at_ms": now_ms})
        elif kind == "capped":
            # Refused at its share of the cap, short of the cap the sentence for the owner names.
            return KEPT_FOR_TRIAGE
        return REFUSED[kind] if kind in ("capped", "busy") else provider_refused(kind)
    if not preview:
        await _clear_error(engine)
    kept = _revealed(answer[issue.id], placeholders)
    verdict = _verdict(
        issue, "model", answer=kept, model=gate.model, given=given_by(request.built, issue.id)
    )
    return _Answer(issue, verdict, reason, baseline)


async def _save(engine: AsyncEngine, answer: _Answer, now_ms: int) -> None:
    """Write the verdict as a pass would, but never queue an alert: the owner is looking."""
    for attempt in range(2):
        try:
            async with engine.begin() as conn:
                # None when a pass settled the issue meanwhile: its verdict stands.
                await store.write_verdict(
                    conn,
                    answer.issue.id,
                    str(answer.issue.status),
                    answer.verdict,
                    reason=answer.reason,
                    baseline=answer.baseline,
                    now_ms=now_ms,
                    queue_alert=False,
                )
        except OperationalError:
            # A pass holding the writer: the answer is paid for, so it is worth one more try.
            if attempt == 1:
                raise
            continue
        break


async def _clear_error(engine: AsyncEngine) -> None:
    # The provider answered, so whatever trouble it had is over, as after a pass.
    async with engine.begin() as conn:
        await clear_last_error(conn)


def _revealed(answer: GroupVerdict, placeholders: Placeholders | None) -> GroupVerdict:
    if placeholders is None:
        return answer
    reveal = placeholders.reveal
    return GroupVerdict(
        answer.severity,
        tidy(reveal(answer.summary), SUMMARY_LIMIT),
        tidy(reveal(answer.cause), CAUSE_LIMIT),
        tidy(reveal(answer.next_step), NEXT_STEP_LIMIT),
        answer.action,
        tidy(reveal(answer.action_reason), ACTION_REASON_LIMIT),
        revealed_topic(reveal(answer.topic)),
    )
