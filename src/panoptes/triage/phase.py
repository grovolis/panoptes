"""The triage step of a pass: every issue waiting for a verdict is settled, by one model request
for each stream or, where no model may be asked, as milestone 2 settled it.

What decides without a model goes first: a mute, a pin to ignore, the silent observation, a
routine's missed run. What a source's first read found is sent like the rest, ranked after it, and
none of it alerts: it goes in the first look. Hard rules alert whatever happens, with a
template's words when no model writes them. The rest is sent in order of how much it matters,
within the pass's limit on groups, one request per stream so that one stream's text cannot sway the
verdict on another's, or more than one when a stream's would be larger than a provider takes. The
one way text crosses streams is the topics the model gave the hub's open issues, which every
request carries: short phrases a model wrote, redacted and hidden again, and treated as untrusted
as the rest. Requests built in one pass do not see each other's topics, so a problem first seen on
several streams at once can be named more than one way. The facts of a stream's host and of the hub
go with every request about them too, but each was approved by the owner before it was sent.

Like the rest of a pass, the step never raises: each failure is a sentence in its errors. Those
sentences are Panoptes's own, never a provider's message, a key or text from a log.
"""

import asyncio
import dataclasses
import functools
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.errors import log_unexpected
from panoptes.model.base import ModelReply, Provider, ProviderError, Usage

# Named here, so that the tidy-up makes its provider as triage does and a test stands in for both.
from panoptes.model.factory import build_provider as build_provider
from panoptes.model.spend import Budget, Gate, cost_micro, reservation_micro, triage_gate
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.select import BAD_PATTERNS
from panoptes.pipeline.types import Level
from panoptes.store import facts as facts_store
from panoptes.store import linked as linked_store
from panoptes.store import precedents
from panoptes.store import routines as routine_store
from panoptes.store import spikes as spike_store
from panoptes.store import triage as store
from panoptes.store.facts import Fact
from panoptes.store.maintenance import MAINTENANCE_LOOKBACK_MS, EventRef, recent_events
from panoptes.store.model import LAST_ERROR, clear_last_error
from panoptes.store.settings import PipelineSettings, set_setting
from panoptes.store.triage import PendingIssue, Verdict
from panoptes.triage.actions import ACTION_REASON_LIMIT, Action
from panoptes.triage.privacy import (
    Placeholders,
    TooManyPlaceholders,
    build_hidden,
    prepare_placeholders,
)
from panoptes.triage.request import (
    REQUEST_BYTES,
    Before,
    BuiltRequest,
    Change,
    Nearby,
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
    InvalidVerdicts,
    parse_verdicts,
    revealed_topic,
    tidy,
)
from panoptes.triage.severity import Severity, base_severity, pinned, stream_pin_over
from panoptes.triage.templates import hard_rule_summary

logger = logging.getLogger(__name__)

MAX_IN_FLIGHT = 4
# The changes of a stream that go with its request, the latest ones.
CHANGES_PER_STREAM = 10
FALLBACK_NOTE = "The assessment failed, so this was put in the digest."
PINNED_NOTE = "It is pinned to ignore, so it was not sent to the model."
BELOW_LEVEL_NOTE = "Its level is below the one sent to the model, so it was put in the digest."
REUSED_NOTE = "The model judged it the same way the last two times, so it was not asked again."
# A problem that came back is the same problem: what the model said of it twice in a row stands.
# One that got worse goes to the model, since a rate far above its usual is news, and so does a
# hard rule and one whose lines now read badly. A flapping one is reused like any other: the
# severity's own rules still raise it for flapping, as they would the model's verdict.
_REUSABLE = frozenset({Status.RETURNED, Status.UNTRIAGED})
CAPPED = "The monthly spending cap was reached, so this run went on without the model."
BUSY = "The record of spending was busy, so this run went on without the model."
TOO_MANY_PLACEHOLDERS = (
    "There were too many addresses and hostnames to hide, so one stream's problems were not sent "
    "to the model and are not assessed yet."
)
TOO_LARGE = (
    "One problem was too large to send to the model even with a single sample, so it is not "
    "assessed yet."
)
TAKEN_OVER = "Another run took over, so this run sent nothing to the model."
TAKEN_OVER_AFTER = "Another run took over while this run was assessing issues."
_HOUR_MS = 3_600_000
_SILENT = "obs:silent"
_MISSED = f"obs:{routine_store.MISSED}:"

Reason = Literal[
    "new", "worse", "returned", "untriaged", "baseline", "hard_rule", "asked", "topic", "retry"
]
# Given no stream for a request that is not one stream's, such as the topic tidy-up's.
DryRunSink = Callable[[StreamRef | None, BuiltRequest], None]
# Renew the pass's lease; whether it is still the pass's own.
Renew = Callable[[], Awaitable[bool]]


def provider_sentence(kind: str) -> str:
    return f"The model provider could not be reached ({kind}), so this run went on without it."


@dataclass(frozen=True)
class TriageTally:
    triaged: int
    digest_items: int
    alerts: int
    cost_micro: int
    errors: tuple[str, ...]
    # The calls made, so that the run can be named on them once its row is written.
    calls: tuple[int, ...] = ()
    # The topics this pass wrote that no issue not resolved held before it, in any case, in
    # order of their words, which the tidy-up asks about.
    new_topics: tuple[str, ...] = ()


@dataclass
class _Count:
    triaged: int = 0
    digest_items: int = 0
    alerts: int = 0
    cost_micro: int = 0
    errors: list[str] = field(default_factory=list)
    calls: list[int] = field(default_factory=list)
    # Every topic written, of an issue that can share one.
    topics: list[str] = field(default_factory=list)

    def tally(self, before: Collection[str] | None = None) -> TriageTally:
        """`before` is the open topics in lower case before the pass wrote any, None when they
        could not be read, when no topic is counted as new."""
        new: dict[str, str] = {}
        if before is not None:
            for topic in self.topics:
                if topic and topic.lower() not in before:
                    new.setdefault(topic.lower(), topic)
        return TriageTally(
            self.triaged,
            self.digest_items,
            self.alerts,
            self.cost_micro,
            tuple(self.errors),
            tuple(self.calls),
            tuple(new[key] for key in sorted(new)),
        )


class _Class(Enum):
    """Why an issue is sent, in the order in which the limit on groups takes them."""

    HARD_RULE = auto()
    WORSE = auto()
    RETURNED = auto()
    NEW = auto()
    UNTRIAGED = auto()
    BASELINE = auto()


_BY_STATUS = {
    Status.WORSE: _Class.WORSE,
    Status.RETURNED: _Class.RETURNED,
    Status.NEW: _Class.NEW,
    Status.UNTRIAGED: _Class.UNTRIAGED,
}


@dataclass(frozen=True)
class _Write:
    issue: PendingIssue
    verdict: Verdict
    baseline: bool


@dataclass
class _Request:
    stream: StreamRef
    issues: list[PendingIssue]
    baseline: set[int]
    sighted: set[int] = field(default_factory=set)
    recheck: set[int] = field(default_factory=set)
    retry: set[int] = field(default_factory=set)
    built: BuiltRequest | None = None
    placeholders: Placeholders | None = None
    # Each group with its newest sample alone and no lines around it, for a group that does not
    # fit in a request otherwise.
    lean: bool = False


@dataclass
class _Plan:
    """What the pass does with each pending issue."""

    # Settled as untriaged, as in milestone 2: new and returned ones become untriaged.
    settle: list[int] = field(default_factory=list)
    writes: list[_Write] = field(default_factory=list)
    # Grouped into requests once chosen, in the order the limit took them.
    chosen: list[PendingIssue] = field(default_factory=list)
    baseline: set[int] = field(default_factory=set)
    # Below the triage level and chosen only as first sightings, so that a pass that does not
    # send them puts them in the digest as it does every other issue below the level.
    sighted: set[int] = field(default_factory=set)
    # Open issues assessed before topics were asked for, sent again only for their topic, and
    # left as they are when no answer comes.
    recheck: set[int] = field(default_factory=set)
    # Open issues whose earlier answer could not be read, sent once more as whole triage.
    retry: set[int] = field(default_factory=set)


class _Outcome(Enum):
    ANSWERED = auto()
    FAILED = auto()
    UNSENT = auto()
    # The pass lost its lease: the issues stay as they are for the pass that holds it.
    LEFT = auto()


@dataclass
class _Sender:
    """The requests of one pass on their way to the model. The first provider error or refused
    reservation stops the sending; what is already in flight finishes."""

    engine: AsyncEngine
    gate: Gate
    provider: Provider
    run_id: int | None
    now_ms: int
    count: _Count
    renew: Renew | None = None
    budget: Budget = field(default_factory=Budget)
    stopped: bool = False
    left: bool = False
    last_error: str | None = None
    # An assessment's preview, which keeps nothing of a call but its cost: no request body, and
    # no fact counted as used, since nothing the answer says is kept either.
    preview: bool = False

    def stop(self, kind: str | None, sentence: str) -> None:
        """Send nothing more. `kind` is what `model.last_error` records, None when the model is
        not at fault."""
        if self.stopped:
            return
        self.stopped = True
        self.count.errors.append(sentence)
        self.last_error = kind

    async def still_held(self) -> bool:
        # Renewed before each send, since a pass of slow requests can outlast one lease.
        if self.renew is not None and not self.left and not await self.renew():
            self.left = True
            self.stop(None, TAKEN_OVER_AFTER)
        return not self.left


async def triage_pass(
    engine: AsyncEngine,
    box: SecretBox,
    *,
    now_ms: int,
    run_id: int | None,
    settings: PipelineSettings,
    redactor: Redactor,
    dry_run_sink: DryRunSink | None = None,
    dry_run: bool = False,
    renew: Renew | None = None,
) -> TriageTally:
    count = _Count()
    before: set[str] | None = None
    # Apart from triage, which runs without it: with no record of what was open, no topic
    # counts as new and the tidy-up asks about none.
    try:
        async with engine.connect() as conn:
            before = {topic.lower() for topic in await store.open_topics(conn, limit=None)}
    except Exception as exc:
        log_unexpected(logger, "reading the topics open before triage", exc)
    try:
        await _triage(
            engine, box, now_ms, run_id, settings, redactor, dry_run_sink, dry_run, renew, count
        )
    except Exception as exc:
        count.errors.append(f"The issues found could not be settled. {_unexpected(exc, 'triage')}")
    return count.tally(before)


async def _triage(
    engine: AsyncEngine,
    box: SecretBox,
    now_ms: int,
    run_id: int | None,
    settings: PipelineSettings,
    redactor: Redactor,
    sink: DryRunSink | None,
    force_dry_run: bool,
    renew: Renew | None,
    count: _Count,
) -> None:
    async with engine.connect() as conn:
        gate = await triage_gate(conn, box, now_ms, dry_run=force_dry_run)
        pending = await store.pending_issues(conn, now_ms - now_ms % _HOUR_MS)
        reads_badly = await _reads_badly(conn, pending, settings)
        reusable = await _reusable(conn, pending)
        alerting = await routine_store.alerting_misses(conn, [issue.key for issue in pending])
        # Only a pass that sends takes them: one that cannot leaves them as they are.
        untopiced = (
            await store.topic_less_issues(
                conn, now_ms - now_ms % _HOUR_MS, now_ms, settings.triage_max_groups
            )
            if gate.available
            else []
        )
        retrying = (
            await store.retry_issues(
                conn, now_ms - now_ms % _HOUR_MS, now_ms, settings.triage_max_groups
            )
            if gate.available
            else []
        )
    if not pending and not untopiced and not retrying:
        return
    sending = gate.available
    dry_run = gate.reason == "dry_run" and sink is not None
    plan = _plan(
        pending,
        now_ms,
        settings,
        reads_badly,
        asking=sending or dry_run,
        alerting=alerting,
        reusable=reusable,
    )
    if sending:
        _add_room(plan, retrying, plan.retry, settings.triage_max_groups)
        _add_room(plan, untopiced, plan.recheck, settings.triage_max_groups)
    if not sending and not dry_run:
        # As milestone 2 did, but a hard rule still alerts.
        for issue in plan.chosen:
            _fall_back(plan, issue, fallback=False)
        plan.chosen = []
    async with engine.connect() as conn:
        samples = await store.recent_samples(
            conn,
            [w.issue.id for w in plan.writes] + [i.id for i in plan.chosen],
            settings.triage_samples,
        )
        changes = await store.recent_changes(
            conn,
            {i.stream_id for i in plan.chosen if i.stream_id is not None},
            CHANGES_PER_STREAM,
        )
        topics = await store.open_topics(conn)
        names = await store.source_names(conn)
        maintenance = await recent_events(conn, since_ms=now_ms - MAINTENANCE_LOOKBACK_MS)
        facts = await facts_store.all_facts(conn)
        before = await precedents.told(conn, [i.id for i in plan.chosen], now_ms)
        nearby = await linked_store.nearby_changes(conn, [i.id for i in plan.chosen])
        spiking = {
            issue_id: SpikeRef(spike.lines, spike.usual, spike.times_usual)
            for issue_id, spike in (
                await spike_store.for_issues(conn, [i.id for i in plan.chosen])
            ).items()
        }
    writes = [_worded(w, samples) for w in plan.writes]
    await _settle(engine, plan.settle, writes, now_ms, count)
    if not plan.chosen:
        return
    requests = await _build(
        engine,
        gate,
        plan,
        samples,
        changes,
        topics,
        names,
        redactor,
        now_ms,
        count,
        dry_run,
        maintenance,
        facts,
        before,
        nearby,
        spiking,
    )
    if dry_run:
        for request in requests:
            if request.built is not None and sink is not None:
                try:
                    sink(request.stream, request.built)
                except Exception as exc:
                    count.errors.append(
                        f"A dry run's request could not be kept. {_unexpected(exc, 'a dry run')}"
                    )
        # Settled as when no model may be asked: nothing was.
        await _settle_unsent(engine, requests, plan.baseline, samples, now_ms, count)
        return
    if renew is not None and not await renew():
        count.errors.append(TAKEN_OVER)
        return
    stopped = await _send_all(engine, gate, requests, samples, run_id, now_ms, count, renew)
    if plan.sighted:
        try:
            async with engine.begin() as conn:
                await store.settle_routine(conn, plan.sighted, now_ms)
        except Exception as exc:
            count.errors.append(f"Routine lines could not be settled. {_unexpected(exc, 'it')}")
    if stopped:
        return
    if renew is not None and not await renew():
        count.errors.append(TAKEN_OVER_AFTER)


def _plan(
    pending: Sequence[PendingIssue],
    now_ms: int,
    settings: PipelineSettings,
    reads_badly: Collection[int] = frozenset(),
    *,
    asking: bool = True,
    alerting: Collection[str] = frozenset(),
    reusable: Mapping[int, store.Reusable] | None = None,
) -> _Plan:
    """`asking` is whether the model may be asked, without which a first sighting is judged by
    its level like any other issue."""
    plan = _Plan()
    limit = settings.triage_max_groups
    ranked: list[tuple[_Class, PendingIssue]] = []
    for issue in pending:
        if (issue.muted_until_ms or 0) > now_ms:
            # A muted worse issue stays worse, so that it is triaged once it is unmuted.
            plan.settle.append(issue.id)
        elif _pinned_ignore(issue):
            plan.writes.append(_Write(issue, _verdict(issue, "owner", note=PINNED_NOTE), False))
        elif issue.kind == "observation" and issue.key == _SILENT:
            plan.writes.append(_Write(issue, _verdict(issue, "rule"), False))
        elif issue.kind == "observation" and issue.key.startswith(_MISSED):
            missed = Severity.ALERT if issue.key in alerting else Severity.DIGEST
            plan.writes.append(_Write(issue, _verdict(issue, "rule", missed=missed), False))
        elif _below_level(issue, settings, sightings=asking) and issue.id not in reads_badly:
            plan.writes.append(_below_level_write(issue))
        elif issue.hard_rule:
            ranked.append((_Class.HARD_RULE, issue))
        elif (earlier := (reusable or {}).get(issue.id)) is not None:
            plan.writes.append(_reused(issue, earlier))
        elif _of_baseline(issue):
            ranked.append((_Class.BASELINE, issue))
        else:
            ranked.append((_BY_STATUS[issue.status], issue))
    ranked.sort(key=lambda pair: (pair[0].value, pair[1].first_seen_ms, pair[1].id))
    for place, (kind, issue) in enumerate(ranked):
        if place >= limit:
            _fall_back(plan, issue, fallback=False)
            continue
        plan.chosen.append(issue)
        if kind is _Class.BASELINE:
            plan.baseline.add(issue.id)
        if _below_level(issue, settings, sightings=False) and issue.id not in reads_badly:
            plan.sighted.add(issue.id)
    return plan


def _add_room(plan: _Plan, issues: Sequence[PendingIssue], marked: set[int], limit: int) -> None:
    """Open issues sent again (a retry, or a topic), in whatever room the issues already chosen
    left under the limit on groups."""
    room = limit - len(plan.chosen)
    taken = {issue.id for issue in plan.chosen}
    for issue in issues:
        if room <= 0:
            return
        if issue.id in taken:
            continue
        plan.chosen.append(issue)
        marked.add(issue.id)
        # One sent again is still of the baseline, or its verdict would alert by itself.
        if _of_baseline(issue):
            plan.baseline.add(issue.id)
        room -= 1


async def _reusable(
    conn: AsyncConnection, pending: Sequence[PendingIssue]
) -> dict[int, store.Reusable]:
    """The pending issues whose last verdict may stand without asking the model again."""
    eligible = [
        issue.id
        for issue in pending
        if issue.status in _REUSABLE
        and issue.kind == "log"
        and not issue.hard_rule
        and not BAD_PATTERNS.search(issue.title)
    ]
    if not eligible:
        return {}
    found = await store.reusable_verdicts(conn, eligible)
    if not found:
        return {}
    samples = await store.recent_samples(conn, list(found), _EVERY_SAMPLE)
    # Words that read badly in a line of this episode are news, whatever was said before.
    return {
        issue_id: earlier
        for issue_id, earlier in found.items()
        if not any(BAD_PATTERNS.search(sample.text) for sample in samples.get(issue_id, []))
    }


def _reused(issue: PendingIssue, earlier: store.Reusable) -> _Write:
    answer = GroupVerdict(
        severity=earlier.severity,
        summary=earlier.summary,
        cause=earlier.cause,
        next_step=earlier.next_step,
        action=Action(earlier.action) if earlier.action in _ACTIONS else Action.NONE,
        action_reason=earlier.action_reason,
        topic=earlier.topic,
    )
    verdict = _verdict(issue, "reused", note=REUSED_NOTE, answer=answer, model=earlier.model)
    return _Write(issue, verdict, _of_baseline(issue))


_ACTIONS = frozenset(str(action) for action in Action)


def _below_level_write(issue: PendingIssue) -> _Write:
    verdict = _verdict(issue, "rule", note=BELOW_LEVEL_NOTE, below_level=True)
    return _Write(issue, verdict, _of_baseline(issue))


# More than an issue keeps, so that every stored sample is read.
_EVERY_SAMPLE = 1_000


async def _reads_badly(
    conn: AsyncConnection, pending: Sequence[PendingIssue], settings: PipelineSettings
) -> set[int]:
    """The issues below the triage level whose samples read badly. The title is cut short, so
    the words that made an event a candidate may be only in its text."""
    below = [issue.id for issue in pending if _below_level(issue, settings, sightings=False)]
    if not below:
        return set()
    found = await store.recent_samples(conn, below, _EVERY_SAMPLE)
    return {
        issue_id
        for issue_id, samples in found.items()
        if any(BAD_PATTERNS.search(sample.text) for sample in samples)
    }


def _of_baseline(issue: PendingIssue) -> bool:
    """Whether an issue its source's first read found is in its pending status because of
    something that happened by the end of that read, so that it was there before Panoptes
    watched and is told in the first look rather than alerted. One that got worse or came back
    after that is a real change. A new or untriaged issue is judged by the start of its episode,
    which is its first sighting unless it came back, so that a return left untriaged past the
    limit on groups is still a return. While the first read has not ended, as when the source
    was lost part of the way through it, what it found is all baseline."""
    if not issue.baseline:
        return False
    if issue.source_first_read_ms is None:
        return True
    since = issue.escalated_ms if issue.status is Status.WORSE else issue.episode_started_ms
    return since is not None and since <= issue.source_first_read_ms


def _below_level(
    issue: PendingIssue, settings: PipelineSettings, *, sightings: bool = True
) -> bool:
    """Whether a log issue is counted in the digest without being sent. An observation is never
    below the level, nor is an issue with no level or one that reads badly whatever its level
    says, both of which were made issues by their words."""
    if issue.kind != "log" or issue.level is None:
        return False
    # One that got worse is coming far above its usual rate, which its level does not say; a
    # routine line's surge is what makes it news (`runner._surges`).
    if issue.status is Status.WORSE:
        return False
    if Level[issue.level.upper()] >= settings.triage_min_level:
        return False
    if BAD_PATTERNS.search(issue.title):
        return False
    # Under first sightings a new pattern is sent whatever its level, and so is one left waiting
    # past the limit on groups.
    first_sighting = issue.status in (Status.NEW, Status.UNTRIAGED) and not issue.baseline
    return not (sightings and settings.triage_first_sightings and first_sighting)


def _pinned_ignore(issue: PendingIssue) -> bool:
    # The issue's own pin beats its stream's.
    return (issue.pin or issue.stream_pin) == Severity.IGNORE


def _fall_back(plan: _Plan, issue: PendingIssue, *, fallback: bool, retried: bool = False) -> None:
    if fallback:
        verdict = dataclasses.replace(
            _verdict(issue, "fallback", note=FALLBACK_NOTE), retried=retried
        )
        plan.writes.append(_Write(issue, verdict, issue.id in plan.baseline))
    elif issue.hard_rule:
        plan.writes.append(_Write(issue, _verdict(issue, "template"), issue.id in plan.baseline))
    else:
        plan.settle.append(issue.id)


def _base(
    issue: PendingIssue,
    model: Severity | None,
    below_level: bool,
    missed: Severity | None = None,
) -> Severity:
    return base_severity(
        model=model,
        hard_rule=issue.hard_rule,
        silent=issue.kind == "observation" and issue.key == _SILENT,
        flapping=issue.flapping,
        below_triage_level=below_level,
        missed=missed,
    )


def _verdict(
    issue: PendingIssue,
    by: str,
    *,
    note: str | None = None,
    answer: GroupVerdict | None = None,
    model: str | None = None,
    below_level: bool = False,
    missed: Severity | None = None,
    given: Mapping[str, int] | None = None,
) -> Verdict:
    """A verdict whose words are filled in later, from the samples, unless a model wrote them."""
    model_severity = None if answer is None else answer.severity
    base = _base(issue, model_severity, below_level, missed)
    return Verdict(
        severity=pinned(
            issue.pin,
            stream_pin_over(
                issue.stream_pin,
                issue.stream_pin_origin,
                kind=issue.kind,
                hard_rule=issue.hard_rule,
                escalated=issue.escalated_ms is not None,
            ),
            base,
        ),
        model_severity=model_severity,
        summary="" if answer is None else answer.summary,
        cause="" if answer is None else answer.cause,
        next_step="" if answer is None else answer.next_step,
        by=by,
        note=note,
        model=model,
        base=base,
        action=None if answer is None else answer.action,
        action_reason="" if answer is None else answer.action_reason,
        topic=None if answer is None else answer.topic,
        given=given,
    )


def given_by(built: BuiltRequest | None, issue_id: int) -> dict[str, int] | None:
    """What a request gave the model to judge an issue by, beyond the problem itself."""
    if built is None:
        return None
    return {"episodes": built.episodes.get(issue_id, 0), "facts": len(built.fact_ids)}


def _worded(write: _Write, samples: dict[int, list[Sample]]) -> _Write:
    """A verdict no model wrote, in Panoptes's own words."""
    if write.verdict.summary:
        return write
    issue = write.issue
    if issue.kind == "observation":
        found = samples.get(issue.id, [])
        detail = found[-1].text if found else ""
        summary, cause, next_step = hard_rule_summary(issue.key, issue.title, detail)
    else:
        summary, cause, next_step = tidy(issue.title, SUMMARY_LIMIT), "", ""
    verdict = write.verdict
    worded = Verdict(
        severity=verdict.severity,
        model_severity=verdict.model_severity,
        summary=summary,
        cause=cause,
        next_step=next_step,
        by=verdict.by,
        note=verdict.note,
        model=verdict.model,
        base=verdict.base,
        retried=verdict.retried,
    )
    return _Write(issue, worded, write.baseline)


async def _settle(
    engine: AsyncEngine,
    settle: Sequence[int],
    writes: Sequence[_Write],
    now_ms: int,
    count: _Count,
) -> None:
    if not settle and not writes:
        return
    async with engine.begin() as conn:
        if settle:
            await store.settle_untriaged(conn, settle)
        kept = []
        for write in writes:
            written = await store.write_verdict(
                conn,
                write.issue.id,
                str(write.issue.status),
                write.verdict,
                reason=str(write.issue.status),
                baseline=write.baseline,
                now_ms=now_ms,
            )
            if written is not None:
                kept.append((write, written))
    # Counted from what was written, which reads the pins and the mute as they are then.
    for write, written in kept:
        if write.verdict.topic and _can_share_topic(write.issue):
            count.topics.append(store.topic_text(write.verdict.topic))
        if write.verdict.by == "model":
            count.triaged += 1
        if written.severity is Severity.DIGEST:
            count.digest_items += 1
        if written.alert:
            count.alerts += 1


# --- requests ----------------------------------------------------------------------------------


_REASONS: dict[Status, Reason] = {
    Status.NEW: "new",
    Status.WORSE: "worse",
    Status.RETURNED: "returned",
    Status.UNTRIAGED: "untriaged",
}


def _reason(
    issue: PendingIssue, baseline: bool, recheck: bool = False, retry: bool = False
) -> Reason:
    if retry:
        return "retry"
    if recheck:
        return "topic"
    if issue.hard_rule:
        return "hard_rule"
    if baseline:
        return "baseline"
    return _REASONS[issue.status]


def _rate(issue: PendingIssue) -> float | None:
    usual = issue.baseline_per_hour
    if usual is None or usual <= 0:
        return None
    return issue.this_hour / usual


def _groups(
    request: _Request,
    samples: dict[int, list[Sample]],
    changes: dict[int, list[Change]],
    before: Mapping[int, Before],
    nearby: Mapping[int, Sequence[Nearby]],
    spiking: Mapping[int, SpikeRef],
) -> list[TriageGroup]:
    def kept(issue: PendingIssue) -> list[Sample]:
        found = samples.get(issue.id, [])
        if request.lean:
            return [Sample(sample.at_ms, sample.text) for sample in found[-1:]]
        return found

    return [
        TriageGroup(
            issue_id=issue.id,
            kind=issue.kind,
            title=issue.title,
            level=issue.level,
            count=issue.count,
            first_seen_ms=issue.first_seen_ms,
            last_seen_ms=issue.last_seen_ms,
            rate_vs_baseline=_rate(issue),
            reason=_reason(
                issue,
                issue.id in request.baseline,
                issue.id in request.recheck,
                issue.id in request.retry,
            ),
            samples=kept(issue),
            changes=[] if issue.stream_id is None else changes.get(issue.stream_id, []),
            before=before.get(issue.id),
            # A lean request keeps to what the problem itself logged.
            nearby=() if request.lean else nearby.get(issue.id, ()),
            spike=spiking.get(issue.id),
        )
        for issue in request.issues
    ]


def _requests(plan: _Plan) -> list[_Request]:
    by_stream: dict[tuple[int, int | None], _Request] = {}
    for issue in plan.chosen:
        where = (issue.source_id, issue.stream_id)
        if where not in by_stream:
            stream = StreamRef(issue.source_name, issue.stream_name, issue.image)
            by_stream[where] = _Request(
                stream, [], plan.baseline, plan.sighted, plan.recheck, plan.retry
            )
        by_stream[where].issues.append(issue)
    return list(by_stream.values())


async def _build(
    engine: AsyncEngine,
    gate: Gate,
    plan: _Plan,
    samples: dict[int, list[Sample]],
    changes: dict[int, list[Change]],
    topics: list[str],
    names: list[str],
    redactor: Redactor,
    now_ms: int,
    count: _Count,
    dry_run: bool,
    maintenance: Sequence[EventRef],
    facts: Sequence[Fact] = (),
    before: Mapping[int, Before] | None = None,
    nearby: Mapping[int, Sequence[Nearby]] | None = None,
    spiking: Mapping[int, SpikeRef] | None = None,
) -> list[_Request]:
    """The requests of the pass, built before any is sent, each within `REQUEST_BYTES`. Under
    Strict the private values of each are numbered first, in a transaction of its own, so that
    one request past the limit on placeholders costs only itself."""
    settings = gate.settings
    if gate.model is None:
        raise ValueError("The gate names no model.")
    model = gate.model

    async def make(request: _Request) -> None:
        first = request.issues[0]
        carried = facts_store.chosen(facts, first.source_id, first.stream_id)
        build = functools.partial(
            build_request,
            request.stream,
            _groups(request, samples, changes, before or {}, nearby or {}, spiking or {}),
            about=settings.about_setup,
            model=model,
            timeout_s=float(settings.timeout_seconds),
            redactor=redactor,
            topics=topics,
            hide_names=names,
            maintenance=maintenance,
            facts=[fact.text for fact in carried],
        )
        if settings.privacy != "strict":
            made = build()
        else:
            # Named here, so that a test can stand in for the numbering of one pass.
            made, request.placeholders = await build_hidden(
                engine, build, prepare_placeholders, now_ms=now_ms
            )
        request.built = dataclasses.replace(made, fact_ids=tuple(fact.id for fact in carried))

    built: list[_Request] = []
    unsent: list[_Request] = []
    unbuilt = too_large = False
    waiting = _requests(plan)
    while waiting:
        request = waiting.pop(0)
        try:
            await make(request)
        except TooManyPlaceholders:
            unbuilt = True
        except Exception as exc:
            # One stream's request costs only itself.
            count.errors.append(
                f"One stream's issues could not be assessed. {_unexpected(exc, 'a triage request')}"
            )
        made = request.built
        if made is None:
            unsent.append(request)
            continue
        if made.data_bytes <= REQUEST_BYTES:
            built.append(request)
            continue
        request.built = request.placeholders = None
        if len(request.issues) > 1:
            waiting[:0] = _split(request, made)
        elif not request.lean:
            request.lean = True
            waiting.insert(0, request)
        else:
            too_large = True
            unsent.append(request)
    if unbuilt:
        count.errors.append(TOO_MANY_PLACEHOLDERS)
    if too_large:
        count.errors.append(TOO_LARGE)
    if unsent:
        await _settle_unsent(engine, unsent, plan.baseline, samples, now_ms, count, tried=True)
    return built


def _split(request: _Request, made: BuiltRequest) -> list[_Request]:
    """A stream's request too large to send, as requests that each fit, by the size of each
    group in it."""
    # A list's items are apart by a comma and a space.
    room = REQUEST_BYTES - (
        made.data_bytes - sum(made.group_bytes) - 2 * (len(made.group_bytes) - 1)
    )
    parts: list[list[PendingIssue]] = []
    used = 0
    for issue, size in zip(request.issues, made.group_bytes, strict=True):
        if parts and used + 2 + size <= room:
            parts[-1].append(issue)
            used += 2 + size
        else:
            parts.append([issue])
            used = size
    return [
        _Request(
            request.stream,
            part,
            request.baseline,
            request.sighted,
            request.recheck,
            request.retry,
            lean=request.lean,
        )
        for part in parts
    ]


async def _settle_unsent(
    engine: AsyncEngine,
    requests: Sequence[_Request],
    baseline: set[int],
    samples: dict[int, list[Sample]],
    now_ms: int,
    count: _Count,
    *,
    fallback: bool = False,
    tried: bool = False,
) -> None:
    """`tried` is whether the requests were built or answered and still gave no verdicts, after
    which an issue sent only for its topic is not sent again."""
    plan = _Plan(baseline=baseline)
    given_up: list[int] = []
    for request in requests:
        for issue in request.issues:
            if issue.id in request.recheck:
                # Its verdict stands. Unsent, it is asked for its topic on a later pass; tried,
                # it has none, rather than cost a request on every pass.
                if tried or fallback:
                    given_up.append(issue.id)
                continue
            if issue.id in request.retry:
                # Its one retry is spent only by a request that was made: an outage leaves it
                # for a later pass.
                if tried or fallback:
                    _fall_back(plan, issue, fallback=True, retried=True)
                    given_up.append(issue.id)
                continue
            if issue.id in request.sighted and not fallback:
                plan.writes.append(_below_level_write(issue))
            else:
                _fall_back(plan, issue, fallback=fallback)
    await _settle(engine, plan.settle, [_worded(w, samples) for w in plan.writes], now_ms, count)
    if given_up:
        async with engine.begin() as conn:
            await store.give_up_topics(conn, given_up)


# --- sending -----------------------------------------------------------------------------------


async def _send_all(
    engine: AsyncEngine,
    gate: Gate,
    requests: Sequence[_Request],
    samples: dict[int, list[Sample]],
    run_id: int | None,
    now_ms: int,
    count: _Count,
    renew: Renew | None,
) -> bool:
    """Send the requests and settle what they come to; whether the pass lost its lease."""
    if gate.preset is None or gate.job is None:
        raise ValueError("The gate names no provider.")
    if not requests:
        return False
    baseline = requests[0].baseline
    try:
        provider = build_provider(gate.preset, gate.job, gate.key)
    except Exception as exc:
        count.errors.append(
            f"The model provider could not be set up. {_unexpected(exc, 'the provider')}"
        )
        await _settle_unsent(engine, requests, baseline, samples, now_ms, count)
        return False
    sender = _Sender(engine, gate, provider, run_id, now_ms, count, renew)
    slots = asyncio.Semaphore(MAX_IN_FLIGHT)
    unsent: list[_Request] = []
    failed: list[_Request] = []
    answered = 0

    async def one(request: _Request) -> None:
        nonlocal answered
        async with slots:
            outcome = await _send(sender, request, samples)
        if outcome is _Outcome.UNSENT:
            unsent.append(request)
        elif outcome is _Outcome.FAILED:
            failed.append(request)
        # A failed request is one the provider answered, if not with verdicts.
        if outcome in (_Outcome.ANSWERED, _Outcome.FAILED):
            answered += 1

    try:
        await asyncio.gather(*(one(request) for request in requests))
    finally:
        await provider.aclose()
    await _settle_unsent(engine, unsent, baseline, samples, now_ms, count)
    await _settle_unsent(engine, failed, baseline, samples, now_ms, count, fallback=True)
    if sender.last_error is not None:
        async with engine.begin() as conn:
            await set_setting(conn, LAST_ERROR, {"kind": sender.last_error, "at_ms": now_ms})
    elif answered:
        # Only a provider that answered shows the trouble is over; a pass that sent nothing
        # knows no more than the last one did.
        async with engine.begin() as conn:
            await clear_last_error(conn)
    return sender.left


async def _send(sender: _Sender, request: _Request, samples: dict[int, list[Sample]]) -> _Outcome:
    """Send one stream's request, and again once if its answer cannot be used, and keep its
    verdicts. Whatever goes wrong here is this request's alone."""
    try:
        for _ in range(2):
            if not sender.stopped:
                await sender.still_held()
            if sender.left:
                return _Outcome.LEFT
            if sender.stopped:
                return _Outcome.UNSENT
            try:
                answer = await _attempt(sender, request)
            except _Unusable:
                continue
            if answer is None:
                return _Outcome.UNSENT
            await _keep(sender, request, answer)
            return _Outcome.ANSWERED
        return _Outcome.FAILED
    except Exception as exc:
        sender.count.errors.append(
            f"One stream's issues could not be assessed. {_unexpected(exc, 'a triage request')}"
        )
        return _Outcome.UNSENT


# What a preview may bring the month's spend to, of each cap: the rest is kept for the passes.
PREVIEW_SHARE = (4, 5)


class _Unusable(Exception):
    """The answer is not a valid set of verdicts, or the model stopped before giving one."""


async def _attempt(sender: _Sender, request: _Request) -> dict[int, GroupVerdict] | None:
    """The verdicts, or None when nothing more is to be sent. Raises `_Unusable` for an answer
    that cannot be used."""
    built = request.built
    if built is None:
        raise ValueError("The request was not built.")
    sent = built.request
    request_bytes = sent.size_bytes
    gate = sender.gate
    stream_id = request.issues[0].stream_id
    try:
        async with sender.engine.connect() as conn:
            call_id = await sender.budget.reserve(
                conn,
                job="triage",
                gate=gate,
                request_bytes=request_bytes,
                max_tokens=sent.max_tokens,
                stream_id=stream_id,
                run_id=sender.run_id,
                now_ms=sender.now_ms,
                share=PREVIEW_SHARE if sender.preview else (1, 1),
            )
    except OperationalError:
        sender.stop("busy", BUSY)
        return None
    if call_id is None:
        sender.stop("capped", CAPPED)
        return None
    sender.count.calls.append(call_id)
    reserved = reservation_micro(request_bytes, sent.max_tokens, gate.price)
    body = sent.data if gate.settings.keep_request_bodies and not sender.preview else None
    try:
        reply = await sender.provider.complete(sent)
    except ProviderError as error:
        await _settle_call(sender, call_id, error.kind, error.usage, body, reserved)
        sender.stop(error.kind, provider_sentence(error.kind))
        return None
    except Exception:
        await _settle_call(sender, call_id, "error", None, body, reserved)
        raise
    answer = _read(reply, built)
    outcome = reply.stop if reply.stop != "done" else ("ok" if answer is not None else "invalid")
    await _settle_call(sender, call_id, outcome, reply.usage, body, reserved)
    # After the settling, so that a failure here can never leave a call reserved.
    if not sender.preview:
        await _mark_facts_used(sender, built.fact_ids)
    if answer is None:
        raise _Unusable
    return answer


def _read(reply: ModelReply, built: BuiltRequest) -> dict[int, GroupVerdict] | None:
    if reply.stop != "done":
        return None
    try:
        return parse_verdicts(reply.text, built.ids)
    except InvalidVerdicts as exc:
        # The parser's sentence is Panoptes's own and quotes nothing of the answer.
        logger.debug("A triage answer was not used: %s", exc)
        return None


async def _mark_facts_used(sender: _Sender, fact_ids: Collection[int]) -> None:
    """A fact counts as used once a provider has answered a request that carried it, whatever the
    answer, so that one judged unused was really never read."""
    if not fact_ids:
        return
    try:
        async with sender.engine.begin() as conn:
            await facts_store.mark_used(conn, fact_ids, sender.now_ms)
    except OperationalError:
        # The answer is paid for and still worth keeping; the fact is at worst offered for
        # removal as unused sooner than it should be.
        logger.warning("The facts a request carried could not be marked as sent.")


async def _settle_call(
    sender: _Sender,
    call_id: int,
    outcome: str,
    usage: Usage | None,
    body: str | None,
    reserved: int,
) -> None:
    for attempt in range(2):
        try:
            async with sender.engine.connect() as conn:
                await sender.budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)
        except OperationalError:
            if attempt == 0:
                continue
            # The reservation stays as the call's cost, which is never less than it was.
            logger.warning("A call to the model could not be settled; its reservation stays.")
            sender.count.cost_micro += reserved
            return
        break
    if usage is None:
        sender.count.cost_micro += reserved
    else:
        sender.count.cost_micro += cost_micro(usage, sender.gate.price)[0]


async def _keep(sender: _Sender, request: _Request, answers: dict[int, GroupVerdict]) -> None:
    """Write one stream's verdicts in one transaction, with the private values put back."""
    reveal = request.placeholders.reveal if request.placeholders is not None else None
    writes = []
    topics: dict[int, str] = {}
    for issue in request.issues:
        answer = answers[issue.id]
        if reveal is not None:
            answer = GroupVerdict(
                answer.severity,
                tidy(reveal(answer.summary), SUMMARY_LIMIT),
                tidy(reveal(answer.cause), CAUSE_LIMIT),
                tidy(reveal(answer.next_step), NEXT_STEP_LIMIT),
                answer.action,
                tidy(reveal(answer.action_reason), ACTION_REASON_LIMIT),
                revealed_topic(reveal(answer.topic)),
            )
        if issue.id in request.recheck:
            # Sent only for its topic: the verdict it has stands, so nothing it says changes
            # the issue's severity, its place in the digest or whether it alerts.
            topics[issue.id] = answer.topic
            continue
        verdict = _verdict(
            issue,
            "model",
            answer=answer,
            model=sender.gate.model,
            given=given_by(request.built, issue.id),
        )
        writes.append(_Write(issue, verdict, issue.id in request.baseline))
    await _settle(sender.engine, [], writes, sender.now_ms, sender.count)
    if topics:
        by_id = {issue.id: issue for issue in request.issues}
        written = []
        async with sender.engine.begin() as conn:
            for issue_id, topic in topics.items():
                if await store.keep_topic(conn, issue_id, topic):
                    written.append(issue_id)
        sender.count.topics += [
            store.topic_text(topics[issue_id])
            for issue_id in written
            if topics[issue_id] and _can_share_topic(by_id[issue_id])
        ]


def _can_share_topic(issue: PendingIssue) -> bool:
    # An observation of a source as a whole keeps its topic to itself, as `source_wide` says.
    whole = issue.kind == "observation" and issue.stream_id is None
    return not (whole and issue.key.startswith("obs:"))


def _unexpected(exc: Exception, where: str) -> str:
    log_unexpected(logger, where, exc)
    return (
        f"An unexpected error ({type(exc).__name__}) stopped it; it is tried again on the next "
        "run, and the hub's log says where it happened."
    )
