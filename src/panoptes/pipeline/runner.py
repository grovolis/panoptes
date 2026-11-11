"""One pass of the pipeline: every enabled source's streams, from their logs and state to the issues
remembered about them.

Sources and streams are taken one at a time, and each stream is written in its own transaction, so
that one that fails costs only itself. Only redacted text is stored, and an error that might
carry log text is reported by its type alone.
"""

import functools
import logging
import math
import re
import time
from collections import Counter, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.pipeline.fingerprint import fingerprint, template
from panoptes.pipeline.lifecycle import Policy, Transition, baseline, observe, quiet
from panoptes.pipeline.lifecycle import settle_without_model as settle
from panoptes.pipeline.normalise import to_events
from panoptes.pipeline.observations import Observation, docker_observations, stream_changes
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.select import is_candidate
from panoptes.pipeline.types import Level, LogEvent
from panoptes.sources.base import LogBatch, Source, SourceUnreachable, StreamInfo
from panoptes.store import pipeline as store
from panoptes.store.pipeline import IgnoreRules, IssueKey, PatternCount, StoredSource
from panoptes.store.settings import PipelineSettings, get_pipeline_settings

logger = logging.getLogger(__name__)

_MINUTE_MS = 60_000
_HOUR_MS = 60 * _MINUTE_MS
_BASELINE_MS = 7 * 24 * _HOUR_MS
# A stream counts as steady when it logged in nine hours out of ten over the three days before
# it went quiet.
_STEADY_HOURS = 72
_STEADY_BUSY_HOURS = math.ceil(0.9 * _STEADY_HOURS)
# Ignore patterns are user-written; reading only the start of an event bounds what one costs.
_IGNORE_REGEX_CHARS = 4096
_NEW = frozenset({Transition.CREATED, Transition.RETURNED})


@dataclass(frozen=True)
class RunSummary:
    run_id: int
    started_ms: int
    finished_ms: int
    events_read: int
    candidates: int
    patterns: int
    known_or_ignored: int
    new_issues: int
    truncated_streams: int
    errors: tuple[str, ...]


@dataclass
class _Tally:
    events_read: int = 0
    candidates: int = 0
    patterns: int = 0
    known_or_ignored: int = 0
    new_issues: int = 0
    truncated_streams: int = 0
    errors: list[str] = field(default_factory=list)

    def add(self, other: _Tally) -> None:
        self.events_read += other.events_read
        self.candidates += other.candidates
        self.patterns += other.patterns
        self.known_or_ignored += other.known_or_ignored
        self.new_issues += other.new_issues
        self.truncated_streams += other.truncated_streams
        self.errors += other.errors


@dataclass(frozen=True)
class _Run:
    engine: AsyncEngine
    settings: PipelineSettings
    policy: Policy
    redactor: Redactor
    now_ms: int


@dataclass
class _Group:
    """The candidates of one fingerprint in one batch, holding only the samples it may keep."""

    title: str
    first: list[tuple[int, str]]
    recent: deque[tuple[int, str]]
    level: Level | None = None
    count: int = 0
    hours: Counter[int] = field(default_factory=Counter)

    def add(self, at_ms: int, text: str, level: Level | None, keep_first: int) -> None:
        self.count += 1
        self.hours[_hour(at_ms)] += 1
        if level is not None and (self.level is None or level > self.level):
            self.level = level
        if len(self.first) < keep_first:
            self.first.append((at_ms, text))
        self.recent.append((at_ms, text))


def _hour(ms: int) -> int:
    return ms - ms % _HOUR_MS


async def run_once(
    engine: AsyncEngine, sources: Mapping[int, Source], *, now_ms: int | None = None
) -> RunSummary:
    started_ms = now_ms if now_ms is not None else time.time_ns() // 1_000_000
    clock = time.monotonic()
    async with engine.connect() as conn:
        settings = await get_pipeline_settings(conn)
        stored = await store.enabled_sources(conn, sources.keys())
    policy = Policy(
        escalation_multiple=settings.escalation_multiple,
        escalation_min_count=settings.escalation_min_count,
        resolve_after_ms=settings.resolve_after_hours * _HOUR_MS,
    )
    run = _Run(engine, settings, policy, Redactor(), started_ms)
    tally = _Tally()
    for source in stored:
        await _run_source(run, source, sources[source.id], tally)
    finished_ms = started_ms + int((time.monotonic() - clock) * 1000)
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
    )
    async with engine.begin() as conn:
        run_id = await store.insert_run(conn, counts)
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
    )


# --- sources -----------------------------------------------------------------------------------


async def _run_source(run: _Run, source: StoredSource, src: Source, tally: _Tally) -> None:
    try:
        listed = await src.list_streams()
    except Exception as exc:
        sentence = _sentence(exc, f"source {source.id}")
        tally.errors.append(f"{source.name}: {sentence}")
        await _source_unreachable(run, source, sentence, tally)
        return
    async with run.engine.begin() as conn:
        await store.mark_reachable(conn, source.id, run.now_ms)
        await _apply_observations(conn, run, source, None, [], tally)
        await store.mark_gone(conn, source.id, [info.key for info in listed])
        # A removed container says nothing more, so its issues resolve once the quiet day passes.
        for issue in await store.unresolved_issues_of_gone_streams(conn, source.id):
            await _quiet(conn, run, issue)
    for info in listed:
        await _run_stream(run, source, src, info, tally)


async def _source_unreachable(
    run: _Run, source: StoredSource, sentence: str, tally: _Tally
) -> None:
    minutes = run.settings.unreachable_after_minutes
    async with run.engine.begin() as conn:
        since_ms = await store.mark_unreachable(conn, source.id, sentence, run.now_ms)
        # Nothing is quieted while the source is out of reach: no news is not good news.
        if run.now_ms - since_ms < minutes * _MINUTE_MS:
            return
        unreachable = Observation(
            "unreachable",
            "The source cannot be reached",
            f"It has not been reachable for {minutes} minutes or more. {sentence}",
            hard_rule=True,
        )
        await _raise_observation(conn, run, source, None, unreachable, tally)


def _sentence(exc: Exception, where: str) -> str:
    if isinstance(exc, SourceUnreachable):
        return str(exc)
    # Any other message might quote a log line, so it is neither stored nor logged.
    logger.error("Reading %s failed with %s.", where, type(exc).__name__)
    return (
        f"It could not be read because of an unexpected error ({type(exc).__name__}); "
        "it is tried again on the next run."
    )


# --- streams -----------------------------------------------------------------------------------


async def _run_stream(
    run: _Run, source: StoredSource, src: Source, info: StreamInfo, tally: _Tally
) -> None:
    stored = None
    try:
        async with run.engine.connect() as conn:
            stored = await store.get_stream(conn, source.id, info.key)
        batch = None
        if info.logs_available and not info.ignored:
            batch = await _fetch(run, src, info, None if stored is None else stored.checkpoint)
        async with run.engine.begin() as conn:
            counted = await _record_stream(conn, run, source, info, stored, batch)
    except Exception as exc:
        sentence = _sentence(exc, f"stream {info.key!a} of source {source.id}")
        tally.errors.append(f"{source.name}, {info.name}: {sentence}")
        await _stream_failed(run, source, info, stored, sentence)
        return
    tally.add(counted)


async def _fetch(run: _Run, src: Source, info: StreamInfo, checkpoint: str | None) -> LogBatch:
    settings = run.settings
    start_ms = run.now_ms - settings.first_read_hours * _HOUR_MS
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
    async with run.engine.begin() as conn:
        if stored is not None:
            await store.set_stream_error(conn, stored.id, sentence)
            return
        # A stream that fails on its first sighting is still recorded, so that its error shows.
        _, snapshot = docker_observations(None, info, now_ms=run.now_ms, settings=run.settings)
        stream_id = await store.save_stream(
            conn, source.id, info, snapshot, run.now_ms, error=sentence
        )
        for kind, detail in stream_changes(None, info):
            await store.record_change(conn, stream_id, run.now_ms, kind, detail)


async def _record_stream(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    info: StreamInfo,
    stored: store.StoredStream | None,
    batch: LogBatch | None,
) -> _Tally:
    previous = None if stored is None else stored.snapshot
    found, snapshot = docker_observations(previous, info, now_ms=run.now_ms, settings=run.settings)
    # An ignored container has opted out of being watched, state included.
    observations = [] if info.ignored else found
    stream_id = await store.save_stream(conn, source.id, info, snapshot, run.now_ms)
    for kind, detail in stream_changes(previous, info):
        await store.record_change(conn, stream_id, run.now_ms, kind, detail)
    tally = _Tally()
    if batch is not None:
        await _record_logs(conn, run, source, stream_id, info.key, batch, tally)
        if batch.truncated:
            tally.truncated_streams += 1
            observations.append(_flood(run.settings))
        if await _is_silent(conn, run, stream_id):
            observations.append(_silent(run.settings))
    await _apply_observations(conn, run, source, stream_id, observations, tally)
    return tally


def _flood(settings: PipelineSettings) -> Observation:
    return Observation(
        "flood",
        "The container is flooding its log",
        f"It logged more than {settings.max_events_per_stream} events, or more than "
        f"{settings.max_batch_bytes // 1_048_576} MiB, between two runs. The rest is read on "
        "the runs that follow.",
        hard_rule=False,
    )


def _silent(settings: PipelineSettings) -> Observation:
    return Observation(
        "silent",
        "The container has gone quiet",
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
    busy = await store.busy_hours(conn, stream_id, until - _STEADY_HOURS * _HOUR_MS, until)
    return busy >= _STEADY_BUSY_HOURS


# --- logs --------------------------------------------------------------------------------------


@dataclass
class _Sorted:
    """One batch's events, counted into patterns and hours, with the candidates grouped."""

    events: int = 0
    candidates: int = 0
    latest_ms: int | None = None
    patterns: dict[str, PatternCount] = field(default_factory=dict)
    # Events and candidates per hour of event time.
    hours: dict[int, tuple[int, int]] = field(default_factory=dict)
    groups: dict[str, _Group] = field(default_factory=dict)
    ignored: set[str] = field(default_factory=set)


def _sort(
    run: _Run, source_id: int, stream_key: str, batch: LogBatch, rules: IgnoreRules
) -> _Sorted:
    settings = run.settings
    out = _Sorted()
    for event in to_events(batch.lines, settings.max_line_bytes):
        text = run.redactor.redact(event.text)
        at_ms = event.ts_ns // 1_000_000
        shape = template(text)
        fp = fingerprint(source_id, stream_key, shape)
        candidate = is_candidate(
            LogEvent(event.ts_ns, text, event.level, event.lines), settings.min_level
        )
        out.events += 1
        out.latest_ms = at_ms if out.latest_ms is None else max(out.latest_ms, at_ms)
        out.patterns[fp] = _counted(out.patterns.get(fp), event.level, at_ms)
        events, candidates = out.hours.get(_hour(at_ms), (0, 0))
        out.hours[_hour(at_ms)] = (events + 1, candidates + candidate)
        if not candidate:
            continue
        out.candidates += 1
        if _is_ignored(rules, fp, text):
            out.ignored.add(fp)
            continue
        group = out.groups.get(fp)
        if group is None:
            group = out.groups[fp] = _Group(shape, [], deque(maxlen=settings.samples_recent))
        group.add(at_ms, text, event.level, settings.samples_first)
    return out


async def _record_logs(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int,
    stream_key: str,
    batch: LogBatch,
    tally: _Tally,
) -> None:
    rules = await store.get_ignore_rules(conn, stream_id)
    sorted_ = _sort(run, source.id, stream_key, batch, rules)
    groups = sorted_.groups
    tally.events_read += sorted_.events
    tally.candidates += sorted_.candidates
    tally.patterns += len(sorted_.ignored | groups.keys())
    tally.known_or_ignored += len(sorted_.ignored - groups.keys())
    await store.add_patterns(conn, stream_id, sorted_.patterns)
    await store.add_stream_hours(conn, stream_id, sorted_.hours)
    for fp, group in groups.items():
        key = IssueKey(source.id, stream_id, "log", fp)
        transitions, muted = await _observe_issue(conn, run, source, key, group, hard_rule=False)
        if muted or not transitions:
            tally.known_or_ignored += 1
        elif _NEW.intersection(transitions):
            tally.new_issues += 1
    for issue in await store.unresolved_issues(conn, source.id, stream_id, "log"):
        if issue.key not in groups:
            await _quiet(conn, run, issue)
    await store.save_read(conn, stream_id, batch.checkpoint, sorted_.latest_ms)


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


def _is_ignored(rules: IgnoreRules, fp: str, text: str) -> bool:
    if rules.whole_stream or fp in rules.fingerprints:
        return True
    head = text[:_IGNORE_REGEX_CHARS]
    for pattern in rules.regexes:
        compiled = _compiled(pattern)
        if compiled is not None and compiled.search(head) is not None:
            return True
    return False


@functools.lru_cache(maxsize=1024)
def _compiled(pattern: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern)
    except re.error, OverflowError, RecursionError:
        # Cached, so this is said once and not for every event.
        logger.warning("An ignore rule's pattern does not compile, so the rule is passed over.")
        return None


# --- issues ------------------------------------------------------------------------------------


async def _observe_issue(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    key: IssueKey,
    group: _Group,
    *,
    hard_rule: bool,
) -> tuple[list[Transition], bool]:
    """Count a group into its issue; return the transitions and whether the issue is muted."""
    stored = await store.find_issue(conn, key)
    rate, this_hour = (None, 0) if key.kind != "log" else await _rates(conn, run, stored, group)
    state = None if stored is None else replace(stored.state, baseline_per_hour=rate)
    observed, transitions = observe(
        state,
        now_ms=run.now_ms,
        occurrences=group.count,
        last_hour_count=this_hour,
        policy=run.policy,
    )
    observed = settle(replace(observed, baseline_per_hour=rate))
    if stored is None:
        issue_id = await store.create_issue(
            conn,
            key,
            observed,
            title=group.title,
            level=group.level,
            hard_rule=hard_rule,
            during_learning=source.learning_until_ms > run.now_ms,
        )
    else:
        issue_id = stored.id
        await store.update_issue(conn, issue_id, observed, level=group.level)
    if key.kind == "log":
        await store.add_issue_hours(conn, issue_id, group.hours)
    await store.add_samples(
        conn,
        issue_id,
        first=group.first,
        recent=list(group.recent),
        keep_first=run.settings.samples_first,
    )
    await store.add_transitions(conn, issue_id, run.now_ms, transitions)
    muted = stored is not None and (stored.muted_until_ms or 0) > run.now_ms
    return transitions, muted


async def _rates(
    conn: AsyncConnection, run: _Run, stored: store.StoredIssue | None, group: _Group
) -> tuple[float | None, int]:
    """The issue's usual hourly rate over the seven days before this hour, and its count in this
    hour, both by event time and with this batch included."""
    now_hour = _hour(run.now_ms)
    week_start = now_hour - _BASELINE_MS
    past = {} if stored is None else await store.hour_counts(conn, stored.id, week_start, now_hour)
    merged = Counter(past) + group.hours
    rate = baseline([n for hour, n in merged.items() if week_start <= hour < now_hour])
    return rate, merged.get(now_hour, 0)


async def _quiet(conn: AsyncConnection, run: _Run, issue: store.StoredIssue) -> None:
    quieted, transitions = quiet(
        issue.state,
        now_ms=run.now_ms,
        is_observation=issue.kind == "observation",
        policy=run.policy,
    )
    quieted = settle(quieted)
    if quieted != issue.state:
        await store.update_issue(conn, issue.id, quieted)
    await store.add_transitions(conn, issue.id, run.now_ms, transitions)


async def _raise_observation(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int | None,
    observation: Observation,
    tally: _Tally,
) -> None:
    sample = (run.now_ms, observation.detail)
    group = _Group(observation.title, [sample], deque([sample]), count=1)
    key = IssueKey(source.id, stream_id, "observation", f"obs:{observation.key}")
    transitions, _ = await _observe_issue(
        conn, run, source, key, group, hard_rule=observation.hard_rule
    )
    if _NEW.intersection(transitions):
        tally.new_issues += 1


async def _apply_observations(
    conn: AsyncConnection,
    run: _Run,
    source: StoredSource,
    stream_id: int | None,
    raised: Sequence[Observation],
    tally: _Tally,
) -> None:
    for observation in raised:
        await _raise_observation(conn, run, source, stream_id, observation, tally)
    keys = {f"obs:{o.key}" for o in raised}
    for issue in await store.unresolved_issues(conn, source.id, stream_id, "observation"):
        if issue.key not in keys:
            await _quiet(conn, run, issue)
