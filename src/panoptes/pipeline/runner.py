"""One pass of the pipeline: every enabled source's streams, from their logs and state to the issues
remembered about them.

Sources and streams are taken one at a time, and each stream is written in its own transaction, so
that one that fails costs only itself. A pass never raises: every failure becomes a plain sentence
in the summary, and the pass is recorded whatever happened.

Only one pass runs at a time, in one process or several: a pass first takes a lease in the
database, renews it after each stream and gives it up at the end, and a pass that finds the lease
held does nothing. Should a lease run out mid-pass, a stream's transaction still commits only if
its checkpoint is where the pass read it from, so two passes never count a line twice.

Only redacted text is stored, and an error that might carry log text is reported by its type
alone.
"""

import asyncio
import functools
import logging
import math
import time
import traceback
import uuid
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, tzinfo
from itertools import chain
from pathlib import Path
from typing import NamedTuple, Protocol

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes import process
from panoptes.crypto import SecretBox
from panoptes.notify.alerts import digest_zone_or_utc, plan_alerts
from panoptes.pipeline.bursts import WHOLE, Gather
from panoptes.pipeline.clusters import Templates
from panoptes.pipeline.drops import EARLY_MS
from panoptes.pipeline.fingerprint import fingerprint, template, title_of
from panoptes.pipeline.ignore import RuleUse, ignored_by
from panoptes.pipeline.lifecycle import (
    RHYTHM_SEVERITIES,
    Policy,
    Status,
    Transition,
    baseline,
    observe,
    quiet,
    quiet_wait_ms,
)
from panoptes.pipeline.maintenance import (
    GRACE_MS,
    RESTARTS,
    Changed,
    Started,
    came_back_restarted,
    detect_events,
)
from panoptes.pipeline.normalise import TRUNCATED, batch_events
from panoptes.pipeline.observations import (
    Observation,
    StreamSnapshot,
    docker_observations,
    stream_changes,
)
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.routines import overrun_after_ms
from panoptes.pipeline.select import is_candidate
from panoptes.pipeline.spikes import MIN_LINES, grew, judge
from panoptes.pipeline.types import Level, LogEvent
from panoptes.pipeline.windows import AFTER, BEFORE, Tails, cut
from panoptes.sources.base import (
    ChecksUnreadable,
    ConnectionLost,
    HasFacts,
    InvalidCheckpoint,
    LogBatch,
    PositionLost,
    Source,
    SourceUnreachable,
    StreamInfo,
    UsesSettings,
)
from panoptes.store import bursts as burst_store
from panoptes.store import drops, fixes, maintenance, quiet_hours, spells, stories
from panoptes.store import pipeline as store
from panoptes.store import routines as routine_store
from panoptes.store import spikes as spike_store
from panoptes.store import windows as window_store
from panoptes.store.model import link_calls
from panoptes.store.notify import get_notification_settings
from panoptes.store.pipeline import (
    OVERFLOW,
    STEADY_HOURS,
    IgnoreRules,
    IssueKey,
    PatternCount,
    StoredSource,
)
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import PipelineSettings, get_pipeline_settings
from panoptes.triage.phase import TAKEN_OVER as TRIAGE_TAKEN_OVER
from panoptes.triage.phase import TAKEN_OVER_AFTER as TRIAGE_TAKEN_OVER_AFTER
from panoptes.triage.phase import DryRunSink, TriageTally, triage_pass
from panoptes.triage.request import Sample
from panoptes.triage.story_pass import StoryTally, story_pass
from panoptes.triage.tidy import TAKEN_OVER as TIDY_TAKEN_OVER
from panoptes.triage.tidy import TidyTally, tidy_pass

logger = logging.getLogger(__name__)

_MINUTE_MS = 60_000
_HOUR_MS = 60 * _MINUTE_MS
_BASELINE_MS = 7 * 24 * _HOUR_MS
# The longest a source's first read lasts after a pass first reached it.
_FIRST_READ_LIMIT_MS = _HOUR_MS
_STEADY_BUSY_HOURS = math.ceil(0.9 * STEADY_HOURS)
_TITLE_CHARS = 300
# What one stored sample may hold. An event is up to fifty lines of the line limit, which is far
# more than anyone reads or a model should be sent.
_SAMPLE_BYTES = 8_192
_CONTEXT_LINE_BYTES = 1_024
# What a spike keeps of a pattern that grew: enough to tell it, as a title does.
_EXAMPLE_BYTES = 300
# How far back the window of a sample's context may reach for the start of the lines with no
# level before it, such as a key block of a few hundred lines logged a line at a time.
_CONTEXT_LOOKBACK_EVENTS = 1_024
_CONTEXT_LOOKBACK_CHARS = 262_144
_NEW = frozenset({Transition.CREATED, Transition.RETURNED})
# What a maintenance window can explain: an issue that began, came back or got worse in it.
_BEGAN = frozenset({Transition.CREATED, Transition.RETURNED, Transition.ESCALATED})
# What a stream's recorded change says as maintenance, for a container already known.
_CHANGE_KINDS = {
    "created": "container_recreated",
    "image_changed": "container_upgraded",
    "updated": "ha_updated",
}
TOO_SLOW = "This pattern took too long on a log line and was passed over."
UNUSABLE = "This pattern cannot be used and is passed over."
_ALREADY_READ = "Another run already read this stream, so this run left it alone."
_IN_PROGRESS = "Another run is in progress."
_TAKEN_OVER = "Another run took over, so this run stopped early."
# How long what stopped by the end of a window or of quiet hours must have been quiet to resolve.
_EARLY_WAIT_MS = {"maintenance": GRACE_MS, "quiet_hours": quiet_hours.QUIET_STOPPED_MS}
_NO_ALERTS = "Another run took over, so this run planned no alerts."
_UNREACHABLE = "unreachable"
_UNREACHABLE_KEY = f"obs:{_UNREACHABLE}"
# Long enough for the slowest stream; renewed after each one.
_LEASE_MS = 15 * _MINUTE_MS

# Called with a source's id and the source, after its streams were listed in a pass.
ListedHook = Callable[[int, Source], Awaitable[None]]


@dataclass(frozen=True)
class RunSummary:
    # None when the run could not be recorded; the reason is the last of the errors.
    run_id: int | None
    started_ms: int
    finished_ms: int
    events_read: int
    candidates: int
    patterns: int
    known_or_ignored: int
    new_issues: int
    truncated_streams: int
    errors: tuple[str, ...]
    # Distinct problems past a stream's cap on new issues, counted but not made issues.
    problems_not_recorded: int = 0
    # Bursts of patterns past a stream's daily cap on them, counted but not written.
    bursts_not_recorded: int = 0
    # What triage did: issues the model gave a verdict, what it cost in millionths of a dollar,
    # and the digest items and alerts the verdicts made.
    triaged: int = 0
    model_cost_micro: int = 0
    digest_items: int = 0
    alerts: int = 0
    # Whether the pass ran to its end still holding the run lease: not cut short by an error and
    # not taken over. Only such a pass tells the outside monitor the hub is up.
    completed: bool = False
    # Candidate lines, where `known_or_ignored` counts patterns: those an ignore rule took, and
    # those of patterns that raised nothing new (muted, unchanged, or older than a resolve).
    ignored_events: int = 0
    known_events: int = 0


class PassFunction(Protocol):
    """What runs one pass for the schedule: `run_once` with what the hub adds to it. `requested`
    is true for a pass asked for between the schedule's, and must reach `run_once`."""

    def __call__(
        self, engine: AsyncEngine, sources: Mapping[int, Source], /, *, requested: bool = False
    ) -> Awaitable[RunSummary]: ...


@dataclass
class _Tally:
    events_read: int = 0
    candidates: int = 0
    patterns: int = 0
    known_or_ignored: int = 0
    ignored_events: int = 0
    known_events: int = 0
    new_issues: int = 0
    truncated_streams: int = 0
    # Issues left alone because the clock is behind the time they were last seen.
    clock_behind: int = 0
    problems_not_recorded: int = 0
    bursts_not_recorded: int = 0
    errors: list[str] = field(default_factory=list)
    # The issues that began in the pass, for the rule of stories to judge once all are read.
    began: list[int] = field(default_factory=list)
    triage: TriageTally | None = None
    tidy: TidyTally | None = None
    # The stories an issue joined or formed in the pass, and what wording them did.
    grew: set[int] = field(default_factory=set)
    story: StoryTally | None = None

    def _steps(self) -> tuple[TriageTally | TidyTally | StoryTally, ...]:
        return tuple(step for step in (self.triage, self.tidy, self.story) if step is not None)

    def cost_micro(self) -> int:
        return sum(step.cost_micro for step in self._steps())

    def calls(self) -> tuple[int, ...]:
        return tuple(call for step in self._steps() for call in step.calls)

    def add(self, other: _Tally) -> None:
        self.events_read += other.events_read
        self.candidates += other.candidates
        self.patterns += other.patterns
        self.known_or_ignored += other.known_or_ignored
        self.ignored_events += other.ignored_events
        self.known_events += other.known_events
        self.new_issues += other.new_issues
        self.truncated_streams += other.truncated_streams
        self.clock_behind += other.clock_behind
        self.problems_not_recorded += other.problems_not_recorded
        self.bursts_not_recorded += other.bursts_not_recorded
        self.errors += other.errors
        self.began += other.began


@dataclass
class _Seen:
    """What a source's streams said this pass that may be maintenance, kept until all of them
    are read, since a restart of Docker is told only from all its containers together."""

    started: list[Started] = field(default_factory=list)
    changed: list[Changed] = field(default_factory=list)


@dataclass(frozen=True)
class _Run:
    engine: AsyncEngine
    settings: PipelineSettings
    policy: Policy
    redactor: Redactor
    now_ms: int
    lease: _Lease
    on_listed: ListedHook | None = None
    # A pass asked for between the schedule's, which may not count a check clear.
    requested: bool = False
    # The quiet hours open at the pass's start, read once rather than for each issue, and again
    # when a stream's first listing brings restored ones.
    quiet_open: list[quiet_hours.Open] = field(default_factory=list, compare=False)
    zone: tzinfo = UTC
    # Only the worker thread of one stream at a time touches it.
    rule_use: RuleUse = field(default_factory=RuleUse, compare=False)
    # For each source, filled as its streams are committed.
    seen: dict[int, _Seen] = field(default_factory=dict, compare=False)
    # The tail of each stream's last batch, which the hub keeps from pass to pass.
    tails: Tails = field(default_factory=Tails, compare=False)


@dataclass(frozen=True)
class _Lease:
    holder: str
    started_ms: int
    clock: float
    owner: Mapping[str, object]

    def expiry(self) -> int:
        return self.started_ms + int((time.monotonic() - self.clock) * 1000) + _LEASE_MS


class _Pick(NamedTuple):
    at_ms: int
    text: str
    # The event's place in its batch, which its context lines are read around.
    position: int = -1


@dataclass
class _Group:
    """The candidates of one fingerprint in one batch, holding only the samples it may keep."""

    title: str
    first: list[_Pick]
    recent: deque[_Pick]
    level: Level | None = None
    count: int = 0
    latest_ms: int = 0
    # The time of its first line in the batch, which is when its issue began if it begins now.
    earliest_ms: int | None = None
    hours: Counter[int] = field(default_factory=Counter)
    # The context lines of the kept samples, by their place in the batch.
    context: dict[int, tuple[str, ...]] = field(default_factory=dict)
    # Its first event in the batch, raw, with those before and after it, for the window kept if
    # its issue begins now.
    trigger: LogEvent | None = None
    before: tuple[LogEvent, ...] = ()
    after: list[LogEvent] = field(default_factory=list)

    def add(self, pick: _Pick, level: Level | None, keep_first: int) -> None:
        self.count += 1
        self.latest_ms = max(self.latest_ms, pick.at_ms)
        if self.earliest_ms is None or pick.at_ms < self.earliest_ms:
            self.earliest_ms = pick.at_ms
        self.hours[_hour(pick.at_ms)] += 1
        if level is not None and (self.level is None or level > self.level):
            self.level = level
        if len(self.first) < keep_first:
            self.first.append(pick)
        self.recent.append(pick)

    def samples(self) -> tuple[list[Sample], list[Sample]]:
        def kept(pick: _Pick) -> Sample:
            return Sample(pick.at_ms, pick.text, self.context.get(pick.position, ()))

        return [kept(p) for p in self.first], [kept(p) for p in self.recent]


class _AlreadyRead(Exception):
    """Another run moved the stream's checkpoint on while this one was reading it."""


class _TakenOver(Exception):
    """The run's lease ran out and another run holds it now."""


def _hour(ms: int) -> int:
    return ms - ms % _HOUR_MS


async def run_once(
    engine: AsyncEngine,
    sources: Mapping[int, Source],
    *,
    box: SecretBox,
    now_ms: int | None = None,
    on_listed: ListedHook | None = None,
    dry_run_sink: DryRunSink | None = None,
    dry_run: bool = False,
    requested: bool = False,
    tails: Tails | None = None,
) -> RunSummary:
    """One pass. `on_listed` runs for each source whose streams it listed, inside the pass's
    guard: whatever it raises is one of the pass's errors. `box` opens the provider's key,
    `dry_run_sink` is handed each request a dry run would have sent, and `dry_run` makes this pass
    one whatever the stored setting says. `requested` marks a pass asked for between the
    schedule's, which opens, worsens and escalates issues as any pass does but never counts a
    check clear, so that it cannot resolve one, and drop the alert held for it, early. `tails` is
    what the hub keeps of each stream's last batch for the windows of issues that begin."""
    started_ms = now_ms if now_ms is not None else time.time_ns() // 1_000_000
    clock = time.monotonic()
    lease = _Lease(uuid.uuid4().hex, started_ms, clock, process.identity())
    tally = _Tally()
    try:
        async with engine.begin() as conn:
            taken = await store.take_lease(
                conn, lease.holder, started_ms, lease.expiry(), lease.owner
            )
    except Exception as exc:
        tally.errors.append(f"The run could not start. {_sentence(exc, 'the run lease')}")
        return _summary(None, started_ms, started_ms, tally)
    if not taken:
        tally.errors.append(_IN_PROGRESS)
        return _summary(None, started_ms, started_ms, tally)
    completed = False
    try:
        run = None
        try:
            run = await _run_sources(
                engine, sources, lease, tally, on_listed, box, requested, tails
            )
        except _TakenOver:
            tally.errors.append(_TAKEN_OVER)
        except Exception as exc:
            tally.errors.append(f"The run stopped early. {_sentence(exc, 'the run')}")
        if run is not None:
            await _tell_stories(engine, tally, started_ms)
            # A pass cut short, by an error or by losing its lease, leaves its issues new for the
            # next pass to settle.
            tally.triage = await triage_pass(
                engine,
                box,
                now_ms=started_ms,
                # The run's row is written after, so that it counts what triage did.
                run_id=None,
                settings=run.settings,
                redactor=run.redactor,
                dry_run_sink=dry_run_sink,
                dry_run=dry_run,
                renew=functools.partial(_still_held, run),
            )
            tally.errors += tally.triage.errors
            # Before the alerts, so that one problem named two ways in this pass is one message.
            tally.tidy = await tidy_pass(
                engine,
                box,
                now_ms=started_ms,
                run_id=None,
                new_topics=tally.triage.new_topics,
                redactor=run.redactor,
                dry_run_sink=dry_run_sink,
                dry_run=dry_run,
                renew=functools.partial(_still_held, run),
            )
            tally.errors += tally.tidy.errors
            # The time of planning, so that an alert's time, the cool-down and the hourly cap
            # stay true after a long pass.
            planned_ms = started_ms + int((time.monotonic() - clock) * 1000)
            completed = await _plan_alerts(engine, run, planned_ms, tally)
            if completed:
                # After the alerts, so that no alert waits on a story's words.
                tally.story = await story_pass(
                    engine,
                    box,
                    now_ms=started_ms,
                    run_id=None,
                    grew=tally.grew,
                    redactor=run.redactor,
                    dry_run_sink=dry_run_sink,
                    dry_run=dry_run,
                    renew=functools.partial(_still_held, run),
                )
                tally.errors += tally.story.errors
        if tally.clock_behind:
            tally.errors.append(_clock_sentence(tally.clock_behind))
        finished_ms = started_ms + int((time.monotonic() - clock) * 1000)
        run_id = await _record_run(engine, started_ms, finished_ms, tally)
    finally:
        await _release(engine, lease)
    return _summary(
        run_id, started_ms, finished_ms, tally, completed=completed and run_id is not None
    )


async def _tell_stories(engine: AsyncEngine, tally: _Tally, now_ms: int) -> None:
    """Judge what began in the pass once every source is read, since the rule groups issues across
    hosts, and say which stories are over. A failure costs the pass its stories and nothing else."""
    try:
        # The names each issue holds are found in a thread, and before the write transaction
        # opens, as a batch's text is, since a cascade can bring many issues at once.
        async with engine.connect() as conn:
            wanted = set(tally.began) | set(await stories.first_pass_ids(conn, now_ms=now_ms))
            texts = await stories.read_texts(conn, wanted, now_ms=now_ms)
        named = await asyncio.to_thread(stories.name_hosts, texts)
        async with engine.begin() as conn:
            await drops.follow(conn, now_ms)
            tally.grew = await stories.first_pass(conn, now_ms=now_ms, named=named)
            tally.grew |= await stories.judge_began(conn, tally.began, now_ms=now_ms, named=named)
            await stories.settle(conn, now_ms=now_ms)
    except Exception as exc:
        tally.errors.append(f"Stories were not told. {_sentence(exc, 'the stories')}")


async def _plan_alerts(engine: AsyncEngine, run: _Run, now_ms: int, tally: _Tally) -> bool:
    """Plan the pass's alerts, after triage so that one stream's are one message however many
    requests triage made of it, and only while the pass still holds its lease, since the pass
    that took it over plans what is queued. Answers whether the lease was still held."""
    try:
        held = await _still_held(run)
    except Exception as exc:
        tally.errors.append(f"Alerts were not planned. {_sentence(exc, 'the run lease')}")
        return False
    if not held:
        told = (TRIAGE_TAKEN_OVER, TRIAGE_TAKEN_OVER_AFTER, TIDY_TAKEN_OVER)
        if not any(sentence in told for sentence in tally.errors):
            tally.errors.append(_NO_ALERTS)
        return False
    # Quiet hours are judged by the pass's start, when the pipeline judged what had stopped, so
    # that hours ending while it ran let out nothing it had no chance to resolve.
    tally.errors += (await plan_alerts(engine, now_ms, quiet_ms=run.now_ms)).errors
    return True


async def _still_held(run: _Run) -> bool:
    try:
        await _renew(run)
    except _TakenOver:
        return False
    return True


async def _release(engine: AsyncEngine, lease: _Lease) -> None:
    try:
        async with engine.begin() as conn:
            await store.release_lease(conn, lease.holder)
    except Exception as exc:
        # The lease runs out on its own; until then the next run reports one in progress.
        logger.warning(
            "The run lease could not be given up (%s); runs wait until it runs out in %d minutes.",
            type(exc).__name__,
            _LEASE_MS // _MINUTE_MS,
        )


async def reclaim_predecessor_lease(engine: AsyncEngine) -> bool:
    """Free a lease held by a process that has ended on this host, since this boot and in this
    pid namespace, such as the hub this one replaces after it was killed, so that runs need not
    wait for it to run out."""
    mine = process.identity()
    async with engine.begin() as conn:
        reclaimed = await store.reclaim_lease(
            conn, lambda owner: process.same_place(owner, mine), process.has_gone
        )
    if reclaimed:
        logger.warning("The run lease of a process that has ended was taken back.")
    return reclaimed


def _summary(
    run_id: int | None,
    started_ms: int,
    finished_ms: int,
    tally: _Tally,
    *,
    completed: bool = False,
) -> RunSummary:
    triaged = tally.triage
    return RunSummary(
        run_id=run_id,
        started_ms=started_ms,
        finished_ms=finished_ms,
        events_read=tally.events_read,
        candidates=tally.candidates,
        patterns=tally.patterns,
        known_or_ignored=tally.known_or_ignored,
        new_issues=tally.new_issues,
        truncated_streams=tally.truncated_streams,
        errors=tuple(tally.errors),
        problems_not_recorded=tally.problems_not_recorded,
        bursts_not_recorded=tally.bursts_not_recorded,
        triaged=0 if triaged is None else triaged.triaged,
        model_cost_micro=tally.cost_micro(),
        digest_items=0 if triaged is None else triaged.digest_items,
        alerts=0 if triaged is None else triaged.alerts,
        completed=completed,
        ignored_events=tally.ignored_events,
        known_events=tally.known_events,
    )


def _clock_sentence(count: int) -> str:
    if count == 1:
        what = "1 issue was last seen, so it was left as it was"
    else:
        what = f"{count} issues were last seen, so they were left as they were"
    return f"On this run the clock was behind the time {what}; check the system clock."


async def _run_sources(
    engine: AsyncEngine,
    sources: Mapping[int, Source],
    lease: _Lease,
    tally: _Tally,
    on_listed: ListedHook | None,
    box: SecretBox,
    requested: bool = False,
    tails: Tails | None = None,
) -> _Run:
    async with engine.connect() as conn:
        settings = await get_pipeline_settings(conn)
        stored = await store.enabled_sources(conn, sources.keys())
        held = await held_secrets(conn, box)
        zone = digest_zone_or_utc(await get_notification_settings(conn))
        quiet_open = await quiet_hours.open_now(conn, lease.started_ms, zone)
    policy = Policy(
        escalation_multiple=settings.escalation_multiple,
        escalation_min_count=settings.escalation_min_count,
        resolve_after_ms=settings.resolve_after_hours * _HOUR_MS,
    )
    run = _Run(
        engine,
        settings,
        policy,
        Redactor(literals=held.whole, token_literals=held.parts),
        lease.started_ms,
        lease,
        on_listed,
        requested,
        quiet_open=quiet_open,
        zone=zone,
        tails=Tails() if tails is None else tails,
    )
    for source in stored:
        await _run_source(run, source, sources[source.id], tally)
    return run


async def _record_run(
    engine: AsyncEngine, started_ms: int, finished_ms: int, tally: _Tally
) -> int | None:
    counts = store.RunCounts(
        started_ms=started_ms,
        finished_ms=finished_ms,
        events_read=tally.events_read,
        candidates=tally.candidates,
        patterns=tally.patterns,
        known_or_ignored=tally.known_or_ignored,
        new_issues=tally.new_issues,
        truncated_streams=tally.truncated_streams,
        error="\n".join(tally.errors) or None,
        ignored_events=tally.ignored_events,
        known_events=tally.known_events,
    )
    triaged = tally.triage
    if triaged is not None:
        counts = replace(
            counts,
            triaged=triaged.triaged,
            model_cost_micro=tally.cost_micro(),
            digest_items=triaged.digest_items,
            alerts=triaged.alerts,
        )
    try:
        async with engine.begin() as conn:
            run_id = await store.insert_run(conn, counts)
            if tally.calls():
                await link_calls(conn, tally.calls(), run_id)
            return run_id
    except Exception as exc:
        tally.errors.append(f"This run could not be recorded. {_sentence(exc, 'the run row')}")
        return None


def _sentence(exc: Exception, where: str) -> str:
    if isinstance(exc, SourceUnreachable):
        return str(exc)
    # Any other message might quote a log line, so only the type and the place are kept.
    frames = traceback.extract_tb(exc.__traceback__)
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
    logger.error("Working on %s failed with %s at %s.", where, type(exc).__name__, place)
    return (
        f"An unexpected error ({type(exc).__name__}) stopped it; it is tried again on the next "
        "run, and the hub's log says where it happened."
    )


# --- sources -----------------------------------------------------------------------------------

SOURCE_REMOVED = "This source was removed while it was being read."


class _SourceGone(Exception):
    """The source's row was deleted during the pass, as removing or revoking it does: whatever
    failed after that failed for that reason, so the source's pass ends with one sentence."""


async def _gone(run: _Run, source: StoredSource) -> bool:
    try:
        async with run.engine.connect() as conn:
            return not await store.source_exists(conn, source.id)
    except Exception:
        # Unknown, so the failure is reported as it is.
        return False


async def _failure(run: _Run, source: StoredSource, exc: Exception, where: str) -> str:
    """The sentence for a failure while working on the source, asked only once the source is
    known to be still there, so that an owner's removal is not logged as a fault."""
    if await _gone(run, source):
        raise _SourceGone from None
    return _sentence(exc, where)


async def _guarded(
    run: _Run, source: StoredSource, tally: _Tally, where: str, step: Awaitable[None]
) -> None:
    try:
        await step
    except _SourceGone:
        raise
    except Exception as exc:
        tally.errors.append(f"{source.name}: {await _failure(run, source, exc, where)}")


async def _run_source(run: _Run, source: StoredSource, src: Source, tally: _Tally) -> None:
    before = len(tally.errors)
    try:
        await _read_source(run, source, src, tally)
    except _SourceGone:
        pass
    else:
        # A failure that needed no sentence of its own, such as a checkpoint gone with its
        # stream, can still be the removal's.
        if len(tally.errors) == before or not await _gone(run, source):
            return
    del tally.errors[before:]
    tally.errors.append(f"{source.name}: {SOURCE_REMOVED}")


async def _read_source(run: _Run, source: StoredSource, src: Source, tally: _Tally) -> None:
    where = f"source {source.id}"
    if isinstance(src, UsesSettings):
        src.use_settings(run.settings)
    try:
        listed = await src.list_streams()
    except Exception as exc:
        sentence = await _failure(run, source, exc, where)
        tally.errors.append(f"{source.name}: {sentence}")
        await _guarded(run, source, tally, where, _source_unreachable(run, source, sentence, tally))
        await _end_first_read(run, source, tally, where, checked=False)
        return
    found: list[Observation] | None
    try:
        found = await src.health()
    except SourceUnreachable as exc:
        tally.errors.append(f"{source.name}: {exc}")
        unreachable = _source_unreachable(run, source, str(exc), tally)
        await _guarded(run, source, tally, where, unreachable)
        await _end_first_read(run, source, tally, where, checked=False)
        return
    except ChecksUnreadable as exc:
        tally.errors.append(f"{source.name}: {exc}")
        found = None
    except Exception as exc:
        tally.errors.append(f"{source.name}: {await _failure(run, source, exc, where)}")
        # The source answered, so its logs are still read; the checks found nothing either way.
        found = None
    await _guarded(run, source, tally, where, _source_reachable(run, source, listed, found, tally))
    if run.on_listed is not None:
        await _guarded(run, source, tally, where, run.on_listed(source.id, src))
    run.seen[source.id] = _Seen()
    running = sum(
        1
        for info in listed
        if info.kind == "container" and not info.ignored and info.state.status == "running"
    )
    for info in listed:
        lost = await _run_stream(run, source, src, info, tally)
        await _renew(run)
        if lost is not None:
            # The streams already read have stored their new start times, so what they said is
            # recorded now or never; the facts are not asked of a source that has gone.
            recorded = _record_maintenance(run, source, None, running)
            await _guarded(run, source, tally, where, recorded)
            # Every stream left would wait out its own time-out and fail the same way.
            unreachable = _source_unreachable(run, source, lost, tally)
            await _guarded(run, source, tally, where, unreachable)
            await _end_first_read(run, source, tally, where, checked=False)
            return
    await _guarded(run, source, tally, where, _record_maintenance(run, source, src, running))
    await _end_first_read(run, source, tally, where, checked=found is not None)


async def _end_first_read(
    run: _Run, source: StoredSource, tally: _Tally, where: str, *, checked: bool
) -> None:
    if _first_read_ends(run, source, checked=checked):
        await _guarded(run, source, tally, where, _first_read(run, source))


def _first_read_ends(run: _Run, source: StoredSource, *, checked: bool) -> bool:
    """Whether this pass ends the source's first read. It lasts until the end of a pass that read
    the source's checks after an earlier pass had read them, so that a finding confirmed only on
    a second look, as an offline device is, and a stream that failed on the first pass, are part
    of it; and at most until the end of the first pass an hour after the source was first
    reached, reached or not, so that a source whose checks never read, or that was lost, is not
    left unjudged, nor a problem that begins long after counted as already there."""
    if source.first_read_ms is not None or source.first_reached_ms is None:
        return False
    if run.now_ms - source.first_reached_ms >= _FIRST_READ_LIMIT_MS:
        return True
    return checked and source.first_checked_ms is not None and run.now_ms > source.first_checked_ms


async def _first_read(run: _Run, source: StoredSource) -> None:
    """What the source's first read found had been there before Panoptes watched, and what the
    next pass finds has not."""
    async with run.engine.begin() as conn:
        await store.mark_first_read(conn, source.id, run.now_ms)


async def _record_maintenance(
    run: _Run, source: StoredSource, src: Source | None, running: int
) -> None:
    """Record the maintenance the source's facts and streams tell of this pass, link the issues
    its windows reach, and keep the facts for the next pass to compare with."""
    seen = run.seen.pop(source.id, _Seen())
    after = None
    if isinstance(src, HasFacts):
        try:
            after = await src.facts()
        except Exception as exc:
            logger.debug(
                "The facts of source %d could not be read (%s).", source.id, type(exc).__name__
            )
    async with run.engine.begin() as conn:
        before = await maintenance.read_facts(conn, source.id)
        found = detect_events(
            before=before,
            after=after,
            started=seen.started,
            changed=seen.changed,
            running=running,
            now_ms=run.now_ms,
        )
        drop = await drops.reaching(conn, source.id)
        if drop is not None:
            since = [s for s in seen.started if drop.start_ms - EARLY_MS <= s.at_ms]
            if drop.lost and came_back_restarted(before, after, since, running):
                await drops.note_restart(conn, drop.drop_id, source.id)
            # A restart with nothing new under it, while the network was away or just after, is
            # what the drop did and no maintenance.
            found = [
                e
                for e in found
                if e.kind not in RESTARTS or not drop.start_ms <= e.at_ms <= drop.until_ms
            ]
        touched = await maintenance.record_events(conn, source.id, found, detected_ms=run.now_ms)
        for window_id in sorted(touched):
            await maintenance.link_window(conn, window_id)
        if after is not None:
            await maintenance.write_facts(conn, source.id, after)


async def _renew(run: _Run) -> None:
    async with run.engine.begin() as conn:
        renewed = await store.renew_lease(
            conn, run.lease.holder, run.lease.expiry(), run.lease.owner
        )
    if not renewed:
        raise _TakenOver


async def _source_reachable(
    run: _Run,
    source: StoredSource,
    listed: Sequence[StreamInfo],
    found: Sequence[Observation] | None,
    tally: _Tally,
) -> None:
    """Record the source as reached, with what its own checks `found`, or None when they failed:
    then only its being out of reach is over, and every other finding stays as it was."""
    counted = _Tally()
    async with run.engine.begin() as conn:
        await store.mark_reachable(conn, source.id, run.now_ms)
        await store.mark_reached(conn, source.id, run.now_ms, checked=found is not None)
        if found is None:
            for issue in await store.unresolved_issues(conn, source.id, None, "observation"):
                if issue.key == _UNREACHABLE_KEY:
                    await _quiet(conn, run, issue, counted)
        else:
            await _apply_observations(conn, run, source, None, found, counted)
        keys = [info.key for info in listed]
        await store.mark_listed(conn, source.id, keys, run.now_ms)
        await store.mark_gone(conn, source.id, keys)
        # A removed container says nothing more, so its issues resolve once their quiet wait passes.
        gone = await store.unresolved_issues_of_gone_streams(conn, source.id)
        await _quiet_logs(conn, run, gone, counted, own_rhythm=True, read_whole=True)
    tally.add(counted)


async def _source_unreachable(
    run: _Run, source: StoredSource, sentence: str, tally: _Tally
) -> None:
    minutes = run.settings.unreachable_after_minutes
    counted = _Tally()
    async with run.engine.begin() as conn:
        since_ms = await store.mark_unreachable(conn, source.id, sentence, run.now_ms)
        if since_ms is None:
            raise _SourceGone
        # Nothing is quieted while the source is out of reach: no news is not good news.
        if run.now_ms - since_ms >= minutes * _MINUTE_MS:
            unreachable = Observation(
                _UNREACHABLE,
                "The host cannot be reached",
                f"It has not been reachable for {minutes} minutes or more. {sentence}",
                hard_rule=True,
            )
            await _raise_observation(conn, run, source, None, unreachable, counted)
    tally.add(counted)


# --- streams -----------------------------------------------------------------------------------


async def _run_stream(
    run: _Run, source: StoredSource, src: Source, info: StreamInfo, tally: _Tally
) -> str | None:
    """Read and record one stream. Return the sentence that says why, if the connection to the
    source was lost on the way."""
    label = f"{source.name}, {info.name}"
    stored = None
    try:
        async with run.engine.connect() as conn:
            stored = await store.get_stream(conn, source.id, info.key)
            held = stored is None and await store.has_pending_stream(conn, source.id, info.key)
            stream_templates = (
                {} if stored is None else await store.stream_templates(conn, stored.id)
            )
            if not held:
                rules = await store.get_ignore_rules(conn, None if stored is None else stored.id)
                known = _known(run, source, stored, frozenset(stream_templates))
        if held:
            rules, known = await _save_held(run, source, info), None
        batch, reset, said = await _read(run, src, info, stored)
        # The work on the text runs in a thread, and before the write transaction opens, so that
        # the event loop serving HTTP and the database's writers wait for neither.
        sorted_ = (
            None
            if batch is None
            else await asyncio.to_thread(
                _sort,
                run,
                source.id,
                info.key,
                batch,
                rules,
                known,
                run.tails.of((source.id, info.key)),
                Templates(stream_templates),
            )
        )
        noted = _Seen()
        async with run.engine.begin() as conn:
            counted = await _record_stream(
                conn, run, source, info, stored, batch, sorted_, reset, noted
            )
        if sorted_ is not None and sorted_.tail:
            run.tails.keep((source.id, info.key), sorted_.tail)
        # Only once committed: a stream written again next pass would otherwise say it twice.
        if (seen := run.seen.get(source.id)) is not None:
            seen.started.extend(noted.started)
            seen.changed.extend(noted.changed)
    except _AlreadyRead:
        tally.errors.append(f"{label}: {_ALREADY_READ}")
        return None
    except Exception as exc:
        sentence = await _failure(run, source, exc, f"stream {info.key!a} of source {source.id}")
        tally.errors.append(f"{label}: {sentence}")
        await _stream_failed(run, source, info, stored, sentence)
        return sentence if isinstance(exc, ConnectionLost) else None
    tally.add(counted)
    if said is not None:
        tally.errors.append(f"{label}: {said}")
    return None


async def _save_held(run: _Run, source: StoredSource, info: StreamInfo) -> store.IgnoreRules:
    """Save a stream a restore holds a pin and rules for before its first read, which then
    ignores what those rules ignore; the rules that apply to it.

    Its first pass is otherwise a first pass: the stream counts as not stored for the rest of it,
    so its changes and first sightings are worked out as for any new stream.
    """
    _, snapshot = docker_observations(None, info, now_ms=run.now_ms, settings=run.settings)
    async with run.engine.begin() as conn:
        stream_id = await store.save_stream(conn, source.id, info, snapshot, run.now_ms)
        # Its restored quiet hours were not there when the pass read which were open, and must
        # hold what this first read finds.
        run.quiet_open[:] = await quiet_hours.open_now(conn, run.now_ms, run.zone)
        return await store.get_ignore_rules(conn, stream_id)


def _known(
    run: _Run, source: StoredSource, stored: store.StoredStream | None, known: frozenset[str]
) -> frozenset[str] | None:
    """The fingerprints a first sighting is told from, out of `known`, those the stream's
    pattern index holds, or None when there are no first sightings to look for on this stream
    in this pass."""
    settings = run.settings
    # A stream read for the first time, or any stream of a source on its first read, would make
    # every pattern a first sighting.
    if not settings.triage_first_sightings or stored is None or source.first_read_ms is None:
        return None
    # Past the cap on patterns, a pattern the index never held cannot be told from one it had no
    # room for.
    if not known or OVERFLOW in known or len(known) >= settings.max_patterns_per_stream:
        return None
    return known


async def _read(
    run: _Run, src: Source, info: StreamInfo, stored: store.StoredStream | None
) -> tuple[LogBatch | None, bool, str | None]:
    """The stream's new lines, if it is read, whether its checkpoint had to start again, and the
    source's sentence for why, when it has one for the run's errors."""
    if not info.logs_available or info.ignored:
        return None, False, None
    checkpoint = None if stored is None else stored.checkpoint
    try:
        return await _fetch(run, src, info, checkpoint), False, None
    except InvalidCheckpoint as exc:
        if checkpoint is None or stored is None:
            raise
        said = str(exc) if isinstance(exc, PositionLost) else None
    # A checkpoint the source cannot read would fail the stream on every run. Any other error
    # leaves the checkpoint where it is, so that nothing is read twice. Starting again from the
    # last event counted bounds what is counted twice to the lines of that one millisecond, and
    # loses none. A last event ahead of the clock, counted from lines stamped ahead before the
    # source passed such lines over, would hold the stream there: the read starts from the
    # first-read window instead, once.
    after_ms = stored.last_event_ms
    if after_ms is not None and after_ms > run.now_ms:
        after_ms = None
    return await _fetch(run, src, info, None, after_ms=after_ms), True, said


async def _fetch(
    run: _Run,
    src: Source,
    info: StreamInfo,
    checkpoint: str | None,
    *,
    after_ms: int | None = None,
) -> LogBatch:
    settings = run.settings
    start_ms = run.now_ms - settings.first_read_hours * _HOUR_MS
    if after_ms is not None:
        start_ms = max(start_ms, after_ms)
    return await src.fetch_logs(
        info,
        checkpoint=checkpoint,
        start_ns=start_ms * 1_000_000,
        limit=settings.max_events_per_stream,
        max_line_bytes=settings.max_line_bytes,
        max_bytes=settings.max_batch_bytes,
    )


async def _stream_failed(
    run: _Run,
    source: StoredSource,
    info: StreamInfo,
    stored: store.StoredStream | None,
    sentence: str,
) -> None:
    """Record the error on the stream, as far as the database lets it."""
    try:
        async with run.engine.begin() as conn:
            if stored is not None:
                await store.set_stream_error(conn, stored.id, sentence, run.now_ms)
                return
            # A stream that fails on its first sighting is still recorded, so its error shows.
            _, snapshot = docker_observations(None, info, now_ms=run.now_ms, settings=run.settings)
            stream_id = await store.save_stream(
                conn, source.id, info, snapshot, run.now_ms, error=sentence
            )
            for at_ms, kind, detail in stream_changes(
                None, info, now_ms=run.now_ms, settings=run.settings
            ):
                await store.record_change(conn, stream_id, at_ms, kind, detail)
    except Exception as exc:
        # Already in the run's errors; saying it twice would not help.
        if not await _gone(run, source):
            _sentence(exc, f"the error of stream {info.key!a} of source {source.id}")


async def _record_stream(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    info: StreamInfo,
    stored: store.StoredStream | None,
    batch: LogBatch | None,
    sorted_: _Sorted | None,
    reset: bool,
    noted: _Seen,
) -> _Tally:
    previous = None if stored is None else stored.snapshot
    found, snapshot = docker_observations(previous, info, now_ms=run.now_ms, settings=run.settings)
    # An ignored container has opted out of being watched, state included.
    observations = [] if info.ignored else found
    stream_id = await store.save_stream(conn, source.id, info, snapshot, run.now_ms)
    if batch is not None:
        checkpoint = None if stored is None else stored.checkpoint
        if not await store.claim_checkpoint(conn, stream_id, checkpoint, batch.checkpoint):
            raise _AlreadyRead
    changes = stream_changes(previous, info, now_ms=run.now_ms, settings=run.settings)
    if reset:
        changes.append((run.now_ms, "checkpoint_reset", {}))
    for at_ms, kind, detail in changes:
        await store.record_change(conn, stream_id, at_ms, kind, detail)
    if not info.ignored:
        _note_maintenance(run, stream_id, info, previous, changes, noted)
    tally = _Tally()
    if sorted_ is not None:
        for rule_id in sorted_.timed_out:
            await store.set_rule_problem(conn, rule_id, TOO_SLOW)
        for rule_id in sorted_.unusable:
            await store.set_rule_problem(conn, rule_id, UNUSABLE)
        await store.note_rule_matches(conn, sorted_.matched, run.now_ms)
    if batch is not None and not batch.truncated and not batch.unavailable:
        # Only a pass that read the stream to its end says anything of how busy it was in that hour.
        await store.mark_read_hour(conn, stream_id, _hour(run.now_ms))
    if batch is not None and sorted_ is not None:
        not_recorded = await _record_logs(
            conn,
            run,
            source,
            stream_id,
            sorted_,
            tally,
            catching_up=batch.truncated,
            unavailable=batch.unavailable,
        )
        if not_recorded:
            tally.problems_not_recorded += not_recorded
            # A first read goes back over what the stream logged before it was watched, so what
            # it cannot record is the backlog's, not a sign that the stream is out of hand.
            if stored is not None and stored.checkpoint is not None:
                observations.append(_too_many_problems(run.settings, not_recorded, info.kind))
        if batch.truncated:
            tally.truncated_streams += 1
            if _floods(batch, run.settings):
                observations.append(_flood(run.settings, info.kind))
        # A read cut short is still catching up, and its last event says nothing about now.
        elif not await _routine_expects_quiet(conn, run, stream_id) and await _is_silent(
            conn, run, stream_id
        ):
            observations.append(_silent(run.settings, info.kind))
    keep: set[str] = set()
    if info.ignored:
        # An ignored container has opted out of being watched, its routines included.
        pass
    elif batch is not None and not batch.truncated and not batch.unavailable:
        observations += await _routines(conn, run, source, stream_id, observations)
    else:
        # Not judged on a read that did not reach now, so what the routines raised stands.
        keep = {
            issue.key
            for issue in await store.unresolved_issues(conn, source.id, stream_id, "observation")
            if issue.key.startswith(
                (f"obs:{routine_store.MISSED}:", f"obs:{routine_store.OVERRAN}:")
            )
        }
    await _apply_observations(conn, run, source, stream_id, observations, tally, keep)
    return tally


async def _routine_expects_quiet(conn: AsyncConnection, run: _Run, stream_id: int) -> bool:
    """Whether a routine of the stream runs less often than the silence check's hours, in which
    case the routine knows when to hear from it and the check does not run."""
    period = await routine_store.longest_period(conn, stream_id)
    return period is not None and period > run.settings.silence_after_hours * 60


async def _routines(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int,
    raised: Sequence[Observation],
) -> list[Observation]:
    """What the stream's routines say once their slots are judged: a run far longer than usual,
    or a run that did not come, which an open silence of the stream stands for instead."""
    judged = await routine_store.judge_stream(conn, stream_id, run.now_ms, run.zone)
    if not judged:
        return []
    silent = any(o.key == "silent" for o in raised) or any(
        issue.key == "obs:silent"
        for issue in await store.unresolved_issues(conn, source.id, stream_id, "observation")
    )
    found = []
    for one in judged:
        name = one.stream_name[:1].upper() + one.stream_name[1:]
        missed_key, overran_key = routine_store.observation_keys(one.routine.id)
        usual = one.routine.usual_minutes
        going = one.running
        if going is not None and going.start_ms is not None:
            lasted = run.now_ms - going.start_ms
            if lasted >= overrun_after_ms(usual):
                found.append(
                    Observation(
                        overran_key,
                        f"{name} running far longer than usual",
                        f"Running for {_lasting(lasted)}; it usually takes {usual}.",
                        hard_rule=False,
                        # The trouble began with the run, so that it joins what began then.
                        began_ms=going.start_ms,
                    )
                )
        elif one.missed is not None and not silent:
            expected = datetime.fromtimestamp(one.missed.slot_ms / 1000, run.zone)
            found.append(
                Observation(
                    missed_key,
                    f"{name} was missed",
                    f"No run began by {expected:%H:%M} on {expected:%A}, within "
                    f"{one.routine.schedule.tolerance_minutes + one.routine.schedule.grace_minutes}"
                    " minutes of when it usually does.",
                    hard_rule=False,
                )
            )
    return found


def _lasting(ms: int) -> str:
    minutes = ms // 60_000
    hours, rest = divmod(minutes, 60)
    words = []
    if hours:
        words.append(f"{hours} {'hour' if hours == 1 else 'hours'}")
    if rest or not hours:
        words.append(f"{rest} {'minute' if rest == 1 else 'minutes'}")
    return " ".join(words)


def _note_maintenance(
    run: _Run,
    stream_id: int,
    info: StreamInfo,
    previous: StreamSnapshot | None,
    changes: Sequence[tuple[int, str, dict[str, str]]],
    noted: _Seen,
) -> None:
    if previous is not None:
        for at_ms, kind, detail in changes:
            if (event := _CHANGE_KINDS.get(kind)) is not None:
                at_ms = min(at_ms, run.now_ms)
                noted.changed.append(Changed(stream_id, info.name, at_ms, event, detail))
    now = info.state.started_ms
    if (
        previous is not None
        and previous.container_id == info.container_id
        and previous.started_ms is not None
        and now is not None
        and now != previous.started_ms
    ):
        # A restart Docker made under the container's policy raised its count; one by hand or by
        # the daemon's own restart did not.
        by_policy = info.state.restart_count > previous.restart_count
        # A clock ahead would open a window in the future.
        at_ms = min(now, run.now_ms)
        noted.started.append(Started(stream_id, info.name, at_ms, by_policy))


def _floods(batch: LogBatch, settings: PipelineSettings) -> bool:
    """Whether a read that stopped at a cap is a flood: more than the cap written within one
    interval. One that reached the cap across a longer stretch is catching up, as on the first
    read or after the hub was down."""
    if not batch.lines:
        return False
    times = [line.ts_ns for line in batch.lines]
    return max(times) - min(times) < settings.interval_seconds * 1_000_000_000


def _flood(settings: PipelineSettings, kind: str) -> Observation:
    return Observation(
        "flood",
        "The container is flooding its log" if kind == "container" else "The log is flooding",
        f"It logged more than {settings.max_events_per_stream} events, or more than "
        f"{settings.max_batch_bytes // 1_048_576} MiB, within {settings.interval_seconds} "
        "seconds. The rest is read on the runs that follow.",
        hard_rule=False,
    )


def _too_many_problems(settings: PipelineSettings, not_recorded: int, kind: str) -> Observation:
    container = kind == "container"
    return Observation(
        "too_many_problems",
        "The container logs too many distinct problems"
        if container
        else "The log holds too many distinct problems",
        f"A run records at most {settings.max_new_issues_per_stream_run} new issues for one "
        f"{'container' if container else 'log'}; {not_recorded} more distinct "
        f"{'problem was' if not_recorded == 1 else 'problems were'} counted in this run but not "
        "recorded.",
        hard_rule=False,
    )


def _silent(settings: PipelineSettings, kind: str) -> Observation:
    return Observation(
        "silent",
        "The container has gone quiet" if kind == "container" else "The log has gone quiet",
        f"It usually logs every hour, but has logged nothing for {settings.silence_after_hours} "
        "hours or more.",
        hard_rule=False,
    )


async def _is_silent(conn: AsyncConnection, run: _Run, stream_id: int) -> bool:
    last_ms = await store.last_event_ms(conn, stream_id)
    if last_ms is None or run.now_ms - last_ms < run.settings.silence_after_hours * _HOUR_MS:
        return False
    # Measured over the days before the silence, so that the observation holds while it lasts.
    until = _hour(last_ms)
    busy = await store.busy_hours(conn, stream_id, until - STEADY_HOURS * _HOUR_MS, until)
    return busy >= _STEADY_BUSY_HOURS


# --- logs --------------------------------------------------------------------------------------


@dataclass
class _Sorted:
    """One batch's events, counted into patterns and hours, with the candidates grouped."""

    events: int = 0
    candidates: int = 0
    latest_ms: int | None = None
    patterns: dict[str, PatternCount] = field(default_factory=dict)
    # The bursts of the stream as a whole.
    bursts: Gather = field(default_factory=Gather)
    # Events and candidates per hour of event time.
    hours: dict[int, tuple[int, int]] = field(default_factory=dict)
    groups: dict[str, _Group] = field(default_factory=dict)
    ignored: set[str] = field(default_factory=set)
    # Candidate events each rule ignored in this batch, by rule id.
    matched: dict[int, int] = field(default_factory=dict)
    # Regex rules that ran out of time in this batch, to be marked in the stream's transaction.
    timed_out: list[int] = field(default_factory=list)
    unusable: list[int] = field(default_factory=list)
    # The batch's first and last events, raw: what open windows take after their last line, and
    # what the next batch's windows take before their first.
    head: list[LogEvent] = field(default_factory=list)
    tail: Sequence[LogEvent] = ()
    # The first line of each pattern, redacted and cut, which a spike shows of those that grew.
    examples: dict[str, str] = field(default_factory=dict)
    # The template each pattern is told by, and those this batch's lines widened.
    templates: dict[str, str] = field(default_factory=dict)
    widened: dict[str, str] = field(default_factory=dict)


def _sort(
    run: _Run,
    source_id: int,
    stream_key: str,
    batch: LogBatch,
    rules: IgnoreRules,
    known: frozenset[str] | None = None,
    tail: Sequence[LogEvent] = (),
    templates: Templates | None = None,
) -> _Sorted:
    """Count a batch's events and group its candidates. `known` is the stream's pattern index
    when an event of a pattern it never held is to be a candidate too, and `tail` the end of the
    stream's batch before, which the first group's window may reach back into. `templates` are
    the stream's, which a new shape may join (`pipeline/clusters.py`)."""
    settings = run.settings
    out = _Sorted()
    placed = Templates({}) if templates is None else templates
    read: Iterable[LogEvent] = batch_events(batch.lines, settings.max_line_bytes)
    # Held whole only when the lines around a sample are wanted.
    in_order = list(read) if settings.triage_context_lines else []
    behind: deque[LogEvent] = deque(tail, maxlen=BEFORE)
    # The groups whose window still takes the events after its first: those that began within
    # the last AFTER events, so never more than AFTER of them.
    collecting: list[_Group] = []
    previous: LogEvent | None = None
    for position, event in enumerate(in_order or read):
        if previous is not None:
            behind.append(previous)
        previous = event
        if len(out.head) < AFTER:
            out.head.append(event)
        for waiting in collecting:
            waiting.after.append(event)
        collecting = [g for g in collecting if len(g.after) < AFTER]
        text = run.redactor.redact(event.text)
        at_ms = event.ts_ns // 1_000_000
        fp, shape = placed.place(fingerprint(source_id, stream_key, (raw := template(text))), raw)
        title = title_of(shape)
        candidate = is_candidate(
            LogEvent(event.ts_ns, text, event.level, event.lines), settings.min_level
        ) or _first_sighting(known, fp, event.level)
        out.events += 1
        out.latest_ms = at_ms if out.latest_ms is None else max(out.latest_ms, at_ms)
        out.patterns[fp] = _counted(out.patterns.get(fp), event.level, at_ms)
        if fp not in out.examples:
            out.examples[fp] = _cut(text, _EXAMPLE_BYTES)
        # Only the stream's bursts: a pattern's would be read only by pattern routines, which are
        # not built, and they turn on with them, starting with no history.
        out.bursts.add(WHOLE, at_ms)
        events, candidates = out.hours.get(_hour(at_ms), (0, 0))
        out.hours[_hour(at_ms)] = (events + 1, candidates + candidate)
        if not candidate:
            continue
        out.candidates += 1
        rule_id = ignored_by(rules, fp, title, text, run.rule_use)
        if rule_id is not None:
            out.ignored.add(fp)
            out.matched[rule_id] = out.matched.get(rule_id, 0) + 1
            continue
        group = out.groups.get(fp)
        if group is None:
            group = out.groups[fp] = _Group(
                title,
                [],
                deque(maxlen=settings.samples_recent),
                trigger=event,
                before=tuple(behind),
            )
            collecting.append(group)
        group.add(_Pick(at_ms, _sample(text), position), event.level, settings.samples_first)
    if previous is not None:
        behind.append(previous)
    out.tail = behind
    # Only the template of a pattern that is an issue's is kept, which its title holds already:
    # a line that is not a candidate is never kept as text, since a secret the redactor could
    # only recognise across the lines of an event may be in it. A widened template only puts
    # `<*>` where text was.
    out.templates = {fp: placed.template(fp) for fp in out.groups}
    out.widened = {
        fp: text for fp, text in placed.changed.items() if fp in out.groups or placed.stored(fp)
    }
    out.templates |= out.widened
    # Marked in the stream's transaction, so taken from the run's tally of them here.
    out.timed_out, run.rule_use.timed_out = run.rule_use.timed_out, []
    out.unusable, run.rule_use.unusable = run.rule_use.unusable, []
    if in_order:
        # Only for the samples kept, which are known once the whole batch is sorted.
        for group in out.groups.values():
            for pick in chain(group.first, group.recent):
                if pick.position not in group.context:
                    group.context[pick.position] = _context(
                        run.redactor, in_order, pick.position, settings.triage_context_lines
                    )
    return out


def _first_sighting(known: frozenset[str] | None, fp: str, level: Level | None) -> bool:
    # A line with no level is most often a piece of something longer, such as a key block
    # written a line at a time, which redaction recognises only whole; alone it may be a secret.
    return known is not None and level is not None and fp not in known


def _context(
    redactor: Redactor, events: Sequence[LogEvent], position: int, lines: int
) -> tuple[str, ...]:
    """The `lines` lines on either side of an event, redacted, each cut to a kibibyte, or none
    when they cannot be shown to be free of a secret that spans lines."""
    start = _context_start(events, position, lines)
    if start is None:
        return ()
    behind = "\n".join(event.text for event in events[start:position])
    ahead = "\n".join(event.text for event in events[position + 1 : position + 1 + lines])
    parts = [behind, events[position].text, ahead]
    alone = [redactor.redact(part) if part else "" for part in parts]
    # The window is redacted as one text, so that a secret that spans lines is recognised
    # whatever side of the sample it starts on. Its lines can be told apart again only if no
    # redaction crossed from one part into the next, which is when the parts redacted alone
    # come to the same text.
    present = [i for i, part in enumerate(parts) if part]
    together = redactor.redact("\n".join(parts[i] for i in present))
    if together != "\n".join(alone[i] for i in present):
        return ()
    before = alone[0].split("\n")[-lines:] if behind else []
    after = alone[2].split("\n")[:lines] if ahead else []
    return tuple(_cut(line, _CONTEXT_LINE_BYTES) for line in before + after)


def _context_start(events: Sequence[LogEvent], position: int, lines: int) -> int | None:
    """Where the window of a sample's context starts: `lines` events back, and further back
    across any lines with no level, to the event with a level before them. A run of such lines
    is most often a block logged a line at a time, whose first line redaction needs to see.
    None when no such event is within reach, since what came before cannot then be placed."""
    start, size = position, 0
    while start > 0 and (position - start < lines or events[start].level is None):
        if position - start >= _CONTEXT_LOOKBACK_EVENTS or size > _CONTEXT_LOOKBACK_CHARS:
            return None
        start -= 1
        size += len(events[start].text)
    return start if events[start].level is not None else None


def _cut(text: str, limit: int) -> str:
    """At most `limit` bytes, the marker of a cut included."""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    room = limit - len(TRUNCATED.encode("utf-8"))
    return encoded[:room].decode("utf-8", errors="ignore") + TRUNCATED


def _sample(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= _SAMPLE_BYTES:
        return text
    # Cut on bytes, dropping a character the cut split; the text is redacted already.
    return encoded[:_SAMPLE_BYTES].decode("utf-8", errors="ignore") + TRUNCATED


async def _record_logs(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int,
    sorted_: _Sorted,
    tally: _Tally,
    *,
    catching_up: bool,
    unavailable: bool,
) -> int:
    """Write a sorted batch; return how many new problems were past the cap and not recorded."""
    groups = sorted_.groups
    tally.events_read += sorted_.events
    tally.candidates += sorted_.candidates
    tally.patterns += len(sorted_.ignored | groups.keys())
    tally.known_or_ignored += len(sorted_.ignored - groups.keys())
    tally.ignored_events += sum(sorted_.matched.values())
    found = sorted_.bursts.found
    closed = await store.add_patterns(
        conn,
        stream_id,
        sorted_.patterns,
        cap=run.settings.max_patterns_per_stream,
        bursts=found,
        templates=sorted_.templates,
    )
    await store.retitle_issues(
        conn, source.id, stream_id, {fp: title_of(t) for fp, t in sorted_.widened.items()}
    )
    await store.add_stream_hours(conn, stream_id, sorted_.hours)
    await _judge_spike(conn, run, stream_id, sorted_)
    await _surges(conn, run, source, stream_id, sorted_)
    known = await store.find_issues(conn, source.id, stream_id, "log", groups.keys())
    now_hour = _hour(run.now_ms)
    past = await store.hour_counts(
        conn, [issue.id for issue in known.values()], now_hour - _BASELINE_MS, now_hour
    )
    room, not_recorded = run.settings.max_new_issues_per_stream_run, 0
    for fp, group in groups.items():
        stored = known.get(fp)
        if stored is not None and _resolved_since(stored, group):
            # Lines written before the issue was resolved, read only now, are not its return.
            tally.known_or_ignored += 1
            tally.known_events += group.count
            continue
        if stored is None:
            if room == 0:
                not_recorded += 1
                continue
            room -= 1
        hours = {} if stored is None else past.get(stored.id, {})
        key = IssueKey(source.id, stream_id, "log", fp)
        seen = await _observe_issue(conn, run, source, key, group, stored, hours, tally)
        if seen is None:
            continue
        transitions, muted = seen
        if muted or not transitions:
            tally.known_or_ignored += 1
            tally.known_events += group.count
        elif _NEW.intersection(transitions):
            tally.new_issues += 1
    # After the windows of what began in this batch are written, which take nothing from its head.
    await window_store.extend(conn, stream_id, sorted_.head, run.redactor, run.now_ms)
    open_issues = await store.unresolved_issues(conn, source.id, stream_id, "log")
    # A read cut short stops hours before now, so what it did not reach says nothing about how
    # long the issue has been quiet.
    await _quiet_logs(
        conn,
        run,
        [i for i in open_issues if i.key not in groups],
        tally,
        own_rhythm=not catching_up,
        read_whole=not (catching_up or unavailable),
    )
    if sorted_.latest_ms is not None:
        whole = await store.save_last_event(
            conn, stream_id, sorted_.latest_ms, found.get(WHOLE, ())
        )
        tally.bursts_not_recorded += await burst_store.add_bursts(conn, stream_id, whole, closed)
    return not_recorded


async def _judge_spike(conn: AsyncConnection, run: _Run, stream_id: int, sorted_: _Sorted) -> None:
    """Begin, carry on or end the stream's spike by the hour so far. Only shown, never raised."""
    hour = _hour(run.now_ms)
    lines = await spike_store.hour_events(conn, stream_id, hour)
    spiking = (
        None
        if lines < MIN_LINES
        else judge(lines, await spike_store.usual_hours(conn, stream_id, hour))
    )
    if spiking is None:
        await spike_store.calm(conn, stream_id, run.now_ms)
        return
    counts = {fp: count.count for fp, count in sorted_.patterns.items()}
    rates = await spike_store.pattern_rates(conn, stream_id, counts, run.now_ms)
    top = grew(counts, usual_per_hour=rates, examples=sorted_.examples)
    await spike_store.keep(conn, stream_id, spiking, top, hour_ms=hour, now_ms=run.now_ms)


# A routine line, one the model judged noise when it was new, is news again when one read holds
# more of it than `SURGE_TIMES` of its usual hours did, and at least `SURGE_MIN` lines: its lines
# are not candidates, so nothing else would ever send it again.
SURGE_TIMES = 20
SURGE_MIN = 50


async def _surges(
    conn: AsyncConnection, run: _Run, source: StoredSource, stream_id: int, sorted_: _Sorted
) -> None:
    counts = {
        fp: count.count
        for fp, count in sorted_.patterns.items()
        if count.count >= SURGE_MIN and fp not in sorted_.groups
    }
    if not counts:
        return
    routine = await store.routine_issues(conn, source.id, stream_id, list(counts))
    if not routine:
        return
    rates = await spike_store.pattern_rates(conn, stream_id, counts, run.now_ms)
    for fp, issue_id in routine.items():
        rate = rates.get(fp)
        if rate is not None and counts[fp] >= SURGE_TIMES * rate:
            await store.surge_issue(
                conn, issue_id, run.now_ms, counts[fp], round(counts[fp] / rate)
            )


def _resolved_since(stored: store.StoredIssue, group: _Group) -> bool:
    resolved_ms = stored.state.resolved_ms
    return (
        stored.state.status == Status.RESOLVED
        and resolved_ms is not None
        and group.latest_ms <= resolved_ms
    )


def _counted(previous: PatternCount | None, level: Level | None, at_ms: int) -> PatternCount:
    if previous is None:
        return PatternCount(level, 1, at_ms, at_ms)
    levels = [lv for lv in (previous.level, level) if lv is not None]
    return PatternCount(
        max(levels) if levels else None,
        previous.count + 1,
        min(previous.first_seen_ms, at_ms),
        max(previous.last_seen_ms, at_ms),
    )


# --- issues ------------------------------------------------------------------------------------


def _clock_behind(run: _Run, issue: store.StoredIssue | None, tally: _Tally) -> bool:
    if issue is None or run.now_ms >= issue.state.last_seen_ms:
        return False
    tally.clock_behind += 1
    return True


def _rates(run: _Run, past: Mapping[int, int], group: _Group) -> tuple[float | None, int]:
    """The issue's usual hourly rate over the seven days before this hour, and its count in this
    hour, both by event time and with this batch included."""
    now_hour = _hour(run.now_ms)
    merged = Counter(past) + group.hours
    rate = baseline([n for hour, n in merged.items() if now_hour - _BASELINE_MS <= hour < now_hour])
    return rate, merged.get(now_hour, 0)


async def _observe_issue(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    key: IssueKey,
    group: _Group,
    stored: store.StoredIssue | None,
    past: Mapping[int, int],
    tally: _Tally,
    *,
    hard_rule: bool = False,
    began_ms: int | None = None,
    lasting: bool = True,
) -> tuple[list[Transition], bool] | None:
    """Count a group into its issue; return the transitions and whether the issue is muted, or
    None if the issue was left alone because the clock is behind it. An observation counts its
    episodes, not the passes that see it, and `lasting` says whether it is a state, whose episode
    goes on while passes find it, or an event, each sighting of which is one."""
    if _clock_behind(run, stored, tally):
        return None
    observation = key.kind == "observation"
    if observation:
        begins = await spells.begins(conn, None if stored is None else stored.id, lasting=lasting)
        group.count = 1 if begins else 0
    rate, this_hour = _rates(run, past, group) if key.kind == "log" else (None, 0)
    state = None if stored is None else replace(stored.state, baseline_per_hour=rate)
    observed, transitions = observe(
        state,
        now_ms=run.now_ms,
        occurrences=group.count,
        last_hour_count=this_hour,
        policy=run.policy,
        # A finding of a source's own has no line of its own, so it begins at the pass, unless
        # it knows when what it found began.
        first_line_ms=group.earliest_ms if key.kind == "log" else began_ms,
    )
    observed = replace(observed, baseline_per_hour=rate)
    if stored is not None and observation and group.count and not observed.flapping:
        # An observation that comes and goes between passes need never resolve to be seen
        # coming back, so its episodes tell flapping as well as its returns do.
        since = await spells.began_since(
            conn, stored.id, run.now_ms - run.policy.flapping_window_ms
        )
        if since + 1 > run.policy.flapping_returns:
            observed = replace(observed, flapping=True)
            transitions = [*transitions, Transition.FLAPPING]
    if stored is None:
        issue_id = await store.create_issue(
            conn,
            key,
            observed,
            title=group.title[:_TITLE_CHARS],
            level=group.level,
            hard_rule=hard_rule,
            # Found while the source's first read lasts: there before Panoptes watched.
            baseline=source.first_read_ms is None,
        )
    else:
        issue_id = stored.id
        await store.update_issue(conn, issue_id, observed, level=group.level)
    if observation:
        await spells.seen(
            conn,
            issue_id,
            run.now_ms,
            started_ms=run.now_ms if began_ms is None else began_ms,
            lasting=lasting,
        )
    if key.kind == "log":
        await store.add_issue_hours(conn, issue_id, group.hours)
    first, recent = group.samples()
    await store.add_samples(
        conn,
        issue_id,
        first=first,
        recent=recent,
        keep_first=run.settings.samples_first,
        keep_recent=run.settings.samples_recent,
    )
    await store.add_transitions(conn, issue_id, run.now_ms, transitions)
    if (
        Transition.RETURNED in transitions
        and stored is not None
        and stored.state.resolved_ms is not None
    ):
        await fixes.came_back(conn, issue_id, stored.state.resolved_ms, run.now_ms)
    if stored is None or observed.began_ms != stored.state.began_ms:
        tally.began.append(issue_id)
        if group.trigger is not None and key.stream_id is not None:
            window = cut(run.redactor, group.before, group.trigger, group.after)
            await window_store.add(
                conn, issue_id, key.stream_id, observed.began_ms, window, run.now_ms
            )
    if _BEGAN.intersection(transitions):
        window_id = await maintenance.link_issue(
            conn, issue_id, source.id, run.now_ms, hard_rule=hard_rule
        )
        if window_id is None:
            await quiet_hours.link_quiet(
                conn,
                issue_id,
                source.id,
                key.stream_id,
                run.quiet_open,
                hard_rule=hard_rule,
                escalated=Transition.ESCALATED in transitions,
            )
        else:
            await quiet_hours.unlink_quiet(conn, issue_id)
    elif stored is not None and _past_quiet(run, stored):
        await quiet_hours.unlink_quiet(conn, issue_id)
    muted = stored is not None and (stored.muted_until_ms or 0) > run.now_ms
    return transitions, muted


async def _quiet_logs(
    conn: AsyncConnection,
    run: _Run,
    issues: Sequence[store.StoredIssue],
    tally: _Tally,
    *,
    own_rhythm: bool,
    read_whole: bool,
) -> None:
    # The hours are read once for the whole batch, not once per issue, so that a stream with many
    # open issues costs one query a chunk.
    now_hour = _hour(run.now_ms)
    by_rhythm = {
        issue.id
        for issue in issues
        if own_rhythm and issue.kind == "log" and issue.severity in RHYTHM_SEVERITIES
    }
    past = await store.hour_counts(conn, by_rhythm, now_hour - _BASELINE_MS, now_hour)
    ends = await maintenance.window_ends(
        conn, {i.maintenance_id for i in issues if i.maintenance_id is not None}
    )
    for issue in issues:
        wait_ms = None
        if issue.id in by_rhythm:
            busy = [hour for hour, n in past.get(issue.id, {}).items() if n > 0]
            wait_ms = quiet_wait_ms(
                busy, severity=issue.severity, resolve_after_ms=run.policy.resolve_after_ms
            )
        end = ends.get(issue.maintenance_id) if issue.maintenance_id is not None else None
        # What had stopped by the time its window closed is fallout that is over, so it need not
        # wait out the full period; one still going after that is its own problem and keeps the
        # ordinary wait. A read cut short says nothing about now, so it never counts as stopped.
        early = (
            own_rhythm
            and end is not None
            and run.now_ms >= end + GRACE_MS
            and issue.state.last_seen_ms <= end + GRACE_MS
        )
        # What had stopped well before its quiet hours ended need never be told; what was still
        # going near their end is let out as an ordinary alert. A read cut short, or of a log that
        # could not be had, never counts.
        until = issue.quiet_until_ms if issue.quiet_hours_id is not None else None
        quiet_early = (
            read_whole
            and until is not None
            and run.now_ms >= until
            and issue.state.last_seen_ms <= until - quiet_hours.QUIET_STOPPED_MS
        )
        early_by = "maintenance" if early else "quiet_hours" if quiet_early else None
        await _quiet(conn, run, issue, tally, wait_ms, early_by=early_by)


async def _quiet(
    conn: AsyncConnection,
    run: _Run,
    issue: store.StoredIssue,
    tally: _Tally,
    wait_ms: int | None = None,
    *,
    early_by: str | None = None,
) -> None:
    if _clock_behind(run, issue, tally):
        return
    observation = issue.kind == "observation"
    if observation:
        # A pass that does not find it ends its episode, even one too soon to count it clear.
        await spells.end(conn, issue.id)
    quieted, transitions = quiet(
        issue.state,
        now_ms=run.now_ms,
        is_observation=observation,
        policy=run.policy,
        wait_ms=wait_ms,
        counts_clear=not run.requested,
    )
    detail = None
    if early_by is not None and not observation and not transitions:
        normal = wait_ms if wait_ms is not None else run.policy.resolve_after_ms
        quieted, transitions = quiet(
            issue.state,
            now_ms=run.now_ms,
            is_observation=False,
            policy=run.policy,
            wait_ms=min(normal, _EARLY_WAIT_MS[early_by]),
        )
        # Only a resolve that the full wait would not have made is the window's or the hours'.
        if transitions:
            detail = {"by": early_by}
            if early_by == "quiet_hours" and issue.quiet_hours_id is not None:
                await quiet_hours.count_stopped(conn, issue.quiet_hours_id)
    if quieted != issue.state:
        await store.update_issue(conn, issue.id, quieted)
    await store.add_transitions(conn, issue.id, run.now_ms, transitions, detail)
    # The first pass after the hours end is the only one that judges by them, read whole or
    # not, so that a later resolve is never credited to them after their alert went out.
    if _past_quiet(run, issue):
        await quiet_hours.unlink_quiet(conn, issue.id)


def _past_quiet(run: _Run, issue: store.StoredIssue) -> bool:
    return (
        issue.quiet_hours_id is not None
        and issue.quiet_until_ms is not None
        and run.now_ms >= issue.quiet_until_ms
    )


async def _raise_observation(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int | None,
    observation: Observation,
    tally: _Tally,
) -> None:
    # A source's own findings can name what its owner named, such as a device, in the system it
    # watches, which is as untrusted as its logs.
    sample = _Pick(run.now_ms, run.redactor.redact(observation.detail))
    group = _Group(run.redactor.redact(observation.title), [sample], deque([sample]), count=1)
    key = IssueKey(source.id, stream_id, "observation", f"obs:{observation.key}")
    found = await store.find_issues(conn, source.id, stream_id, key.kind, [key.key])
    seen = await _observe_issue(
        conn,
        run,
        source,
        key,
        group,
        found.get(key.key),
        {},
        tally,
        hard_rule=observation.hard_rule,
        began_ms=observation.began_ms,
        lasting=observation.lasting,
    )
    if seen is not None and _NEW.intersection(seen[0]):
        tally.new_issues += 1


async def _apply_observations(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int | None,
    raised: Sequence[Observation],
    tally: _Tally,
    keep: Collection[str] = (),
) -> None:
    for observation in raised:
        await _raise_observation(conn, run, source, stream_id, observation, tally)
    keys = {f"obs:{o.key}" for o in raised} | set(keep)
    for issue in await store.unresolved_issues(conn, source.id, stream_id, "observation"):
        if issue.key not in keys:
            await _quiet(conn, run, issue, tally)
