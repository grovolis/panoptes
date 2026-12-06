"""An assessment of one issue that the owner asked for from its page.

It is a pass's triage request holding that issue alone, sent while the owner waits: the same
gate, budget, privacy level, parser and verdict write, so that it obeys the spending cap, the
dry-run switch and Strict, and none of the safety rules has a second copy. It differs from a pass
in three ways: it is sent whatever would have kept a pass from sending it (a mute, a pin, the
triage level, learning), since the owner asked; it never queues an alert, since the owner is
looking at the issue; and an issue with nothing pending is sent with the reason "asked".

A program's preview (`preview_issue`) is the same request under the same claim, answered and never
saved: it records the call's cost, which the cap must count, and nothing else, so that a program
can learn what the model thinks without changing what the owner or a pass will find."""

import contextlib
import dataclasses
import functools
import logging
from dataclasses import dataclass
from typing import get_args

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import ErrorKind, error_sentence
from panoptes.model.factory import build_provider
from panoptes.model.spend import triage_gate
from panoptes.model.status import GATE_SENTENCES
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store import triage as store
from panoptes.store.maintenance import MAINTENANCE_LOOKBACK_MS, recent_events
from panoptes.store.model import LAST_ERROR, clear_last_error
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.triage import PendingIssue, Verdict
from panoptes.triage.actions import ACTION_REASON_LIMIT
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
    "Strict privacy has not yet numbered a private value this issue holds, and a preview numbers "
    "none, so nothing was sent. A pass that sends the issue, or the owner's assessment, numbers it."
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


@dataclass(frozen=True)
class Previewed:
    """The verdict a preview was given, or why there is none. `names` are the issue's host and
    stream, which the verdict may name in its words."""

    verdict: Verdict | None
    refused: str | None = None
    names: tuple[str, ...] = ()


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
        answer = await _ask(engine, box, issue_id, now_ms, redactor, preview=False)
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
) -> Previewed:
    """The verdict an assessment would write, written nowhere. The call is reserved and settled
    in the spend ledger as any other, under the same claim, gate and privacy level as the owner's
    assessment; nothing else is written: no verdict or event, no fact counted as used, no
    placeholder numbered or stamped, no provider error recorded or cleared, no request body."""
    if not assessing.claim(issue_id):
        return Previewed(None, ALREADY_ASSESSING)
    try:
        answer = await _ask(engine, box, issue_id, now_ms, redactor, preview=True)
    except Exception as exc:
        log_unexpected(logger, "an assessment previewed for a program", exc)
        return Previewed(None, UNEXPECTED)
    finally:
        assessing.release(issue_id)
    if isinstance(answer, str):
        return Previewed(None, answer)
    names = (answer.issue.source_name, answer.issue.stream_name or "")
    return Previewed(answer.verdict, names=tuple(name for name in names if name))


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
    preview: bool,
) -> _Answer | str:
    """The model's verdict on the issue, or the sentence that says why there is none. The call is
    reserved and settled in the spend ledger either way. Unless `preview`, it also counts the
    facts it carried as used, numbers and stamps Strict's placeholders, keeps the request body
    when the owner asked for that, and records or clears the provider's error, as a pass does."""
    async with engine.connect() as conn:
        issue = await store.issue_for_triage(conn, issue_id, now_ms - now_ms % _HOUR_MS)
        if issue is None:
            return NO_SUCH_ISSUE
        gate = await triage_gate(conn, box, now_ms)
        if not gate.available:
            return REFUSED.get(gate.reason or "", REFUSED["no_provider"])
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
    # Found during learning: there before anyone was watching, so it never alerts, as a pass
    # treats it once learning ends.
    baseline = issue.source_learning_until_ms > now_ms or _of_baseline(issue)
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
    provider = build_provider(gate.preset, gate.job, gate.key)
    sender = _Sender(engine, gate, provider, None, now_ms, _Count(), preview=preview)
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
        return REFUSED[kind] if kind in ("capped", "busy") else provider_refused(kind)
    if not preview:
        await _clear_error(engine)
    kept = _revealed(answer[issue.id], placeholders)
    verdict = _verdict(issue, "model", answer=kept, model=gate.model)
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
