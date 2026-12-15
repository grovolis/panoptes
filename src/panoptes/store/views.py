"""Read-only queries behind the dashboard and the issue pages. Every list is bounded, and "now" is
always the caller's, so that what the pages say follows the app's clock."""

import dataclasses
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, not_, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    deliveries,
    digests,
    issue_events,
    issue_hours,
    issue_samples,
    issues,
    maintenance_events,
    model_calls,
    notifications,
    patterns,
    runs,
    sources,
    stream_changes,
    stream_hours,
    stream_read_hours,
    streams,
)
from panoptes.db.schema import suggestions as suggestion_rows
from panoptes.model.spend import usd_text
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.maintenance import HOST_WIDE, event_phrase
from panoptes.pipeline.observations import Episodes, episode_sentence
from panoptes.pipeline.types import Level
from panoptes.store.activity import HOURS, first_hour, row_hours, row_presence
from panoptes.store.buckets import (
    ACTIVITY,
    BUCKETS,
    HOSTS_PREFIX,
    STOPPED_MS,
    bucket_case,
    decode_cursor,
    encode_cursor,
    order_key,
    placed_subquery,
    shares_topic,
    source_wide,
)
from panoptes.store.folds import FOLD_AT, MAX_FOLD_SCAN, fold_key, fold_label
from panoptes.store.lanes import (
    MAX_LANE_HOURS,
    Lane,
    LaneNeed,
    Lanes,
    Span,
    mark_hours,
    outage_spans,
)
from panoptes.store.linked import LinkedChange, linked_changes
from panoptes.store.maintenance import unsettled_windows
from panoptes.store.model import unpriced_call
from panoptes.store.needs import (
    _NEW_RANK,
    _SILENT_RANK,
    _WORSE_RANK,
    SILENT_KEY,
    UNREACHABLE_KEY,
)
from panoptes.store.needs import needs_filter as _needs_filter
from panoptes.store.needs import rank as _rank
from panoptes.store.pipeline import OVERFLOW, hour_counts
from panoptes.store.read import (
    MAX_SOURCES,
    MAX_STREAMS,
    events_last_hour,
    hour_events,
    no_logs_reason,
)
from panoptes.store.spells import summaries as spell_summaries
from panoptes.store.spikes import Spike
from panoptes.store.spikes import for_issues as spikes_for
from panoptes.store.stories import StoryRef, story_refs
from panoptes.store.suggestions import IGNORE_TOPIC, open_count
from panoptes.store.suggestions import Status as SuggestionStatus
from panoptes.store.windows import Window
from panoptes.store.windows import for_issue as windows_for
from panoptes.triage.actions import Action, fits
from panoptes.triage.response import tidy

# Stored for an issue muted until the owner unmutes it. It is past what JavaScript holds exactly,
# so the pages are told "muted, with no end" instead.
MUTED_FOREVER = 2**63 - 1
MAX_NEEDS = 20
MAX_CAN_WAIT = 5
MAX_SUMMARY = 200
MAX_ACTIVITY = 10
MAX_LIST = 200
MAX_SAMPLES = 100
MAX_EVENTS = 50
# An assistant's events on an issue, read apart from the hub's and the owner's, so that no number
# of grants can push those off the page.
MAX_ASSISTANT_EVENTS = 10
# What an assistant adds to an issue through a grant (`store/actions.py`): events of its own, which
# nothing an alert, a pass, learning or the owner's reasons reads.
ASSISTANT_EVENTS = ("noted", "acknowledged")
MAX_CHANGES = 10
DETAIL_HOURS = 24
CHANGES_BEFORE_MS = 7 * 86_400_000
_HOUR_MS = 3_600_000

_RESOLVED = str(Status.RESOLVED)
# The needs list's groups, in the order they are shown.
_REASONS = {1: "hard_rule", 2: "urgent", 3: "worse", 4: "returned", 5: "new", 6: "silent"}

_KIND_LABELS = {
    "docker_local": "docker",
    "docker_agent": "docker",
    "home_assistant": "Home Assistant",
}
_ISSUE_VERBS = {
    "created": "appeared",
    "escalated": "got worse",
    "resolved": "was resolved",
    "returned": "came back",
    "flapping": "keeps coming back",
    "pinned": "was pinned",
    "ignored": "was ignored",
    "verdict": "was assessed",
    "alert_sent": "was alerted",
}
_CHANGE_TEXTS = {
    "created": "{} was started as a new container",
    "image_changed": "{} image changed",
    "checkpoint_reset": "{} log is read again from its last event",
    "updated": "{} updated",
}


def _version_move(detail: Any) -> str:
    """` from X to Y` for an update that says both versions, which are the source's own text."""
    if not isinstance(detail, dict):
        return ""
    before, after = detail.get("from"), detail.get("to")
    if isinstance(before, str) and isinstance(after, str) and before and after:
        return f" from {before} to {after}"
    return ""


@dataclass(frozen=True)
class Ref:
    id: int
    name: str


@dataclass(frozen=True)
class Verdict:
    state: str
    needs: int
    streams: int
    sources: int
    last_run_ms: int | None
    next_run_ms: int | None
    # The needs as the owner is told them: those of one story, or of one problem, counted once.
    things: int = 0


@dataclass(frozen=True)
class Need:
    reason: str
    title: str
    issue_id: int | None
    source: Ref
    stream: Ref | None
    since_ms: int
    count: int
    level: int | None
    error: str | None
    muted: bool
    # When the alert for the issue's current episode was first sent, else None.
    alert_sent_ms: int | None
    # The assessment's summary, written by a model and so shown only as text.
    summary: str | None = None
    # The key of the fold this row stands for, with how many issues it holds.
    fold: str | None = None
    folded: int = 1
    # The model's name for the problem, which the page calls it by where there is one.
    topic: str | None = None


@dataclass(frozen=True)
class Kpis:
    streams_watched: int
    streams_total: int
    open_issues: int
    events_today: int
    patterns_today: int


@dataclass(frozen=True)
class PipelineCounts:
    events_read: int
    candidates: int
    patterns: int
    known_or_ignored: int
    new_issues: int
    runs: int
    triaged: int
    model_cost_usd: str
    model_cost_known: bool
    digest_items: int
    alerts: int
    # Of the candidates, the lines an ignore rule took and the lines of patterns that raised
    # nothing new; runs from before they were counted add none.
    ignored_events: int = 0
    known_events: int = 0


@dataclass(frozen=True)
class StreamView:
    id: int
    name: str
    key: str
    state: str
    # Its container is no longer listed. Said apart from the state, which for a stream that is
    # ignored or has no logs says that first.
    gone: bool
    events_per_hour: int
    last_event_ms: int | None
    open_issues: int
    no_logs: str | None
    # Why the last pass could not read the stream, or None when it could.
    error: str | None
    pin: str | None
    # "owner" or "suggestion" when there is a pin.
    pin_origin: str | None
    # A container's image, or the label of what a Home Assistant stream is.
    image: str
    # Home Assistant's own version of the stream; None for a container, whose image id is a digest.
    version: str | None
    first_seen_ms: int
    last_listed_ms: int


@dataclass(frozen=True)
class SourceView:
    id: int
    name: str
    network: str | None
    kind: str
    enabled: bool
    state: str
    error: str | None
    events_per_hour: int
    last_read_ms: int | None
    open_issues: int
    first_read_ms: int | None
    created_ms: int
    # Docker's and the kernel's, as the host last said them; empty until read.
    versions: dict[str, str]
    streams: list[StreamView]


@dataclass(frozen=True)
class Activity:
    at_ms: int
    kind: str
    # Plain words from stored values, already redacted; the page shows it as text.
    text: str
    issue_id: int | None
    digest_id: int | None = None


@dataclass(frozen=True)
class Dashboard:
    verdict: Verdict
    needs: list[Need]
    needs_more: int
    can_wait: list[Need]
    can_wait_more: int
    kpis: Kpis
    pipeline: PipelineCounts
    sources: list[SourceView]
    activity: list[Activity]
    interval_seconds: int


@dataclass(frozen=True)
class IssueRow:
    id: int
    title: str
    kind: str
    status: str
    hard_rule: bool
    level: int | None
    count: int
    first_seen_ms: int
    last_seen_ms: int
    source: Ref
    stream: Ref | None
    muted_until_ms: int | None
    muted: bool
    pin: str | None
    flapping: bool
    baseline: bool
    severity: str | None
    stream_pin: str | None
    stream_pin_origin: str | None
    alert_sent_ms: int | None
    # The assessment's summary, written by a model and so shown only as text.
    summary: str | None
    # The key of the fold the issue would be shown in, whether or not there are enough to fold.
    fold: str | None
    # The model's name for the underlying problem, written by a model and so shown only as text.
    topic: str | None
    # How many other issues, on any source, share its topic and are not resolved; none for an
    # observation of a source as a whole.
    related: int
    # The group of the Issues page the issue belongs to by its own state; None once resolved.
    bucket: str | None = None
    # Its last 24 clock hours, the current one last: sightings of a log pattern by hour.
    last_day: list[int] = field(default_factory=lambda: [0] * HOURS)
    # For an observation, whether its condition held in each of those hours.
    present: list[bool] | None = None
    # The model's suggestion when the row can act on it, else None.
    action: str | None = None
    # Why the model suggests it, written by a model and so shown only as text; None whenever
    # `action` is.
    action_reason: str | None = None
    # How many sightings an hour the stream's pattern usually has, from learning.
    baseline_per_hour: float | None = None
    # The window of maintenance that explained how it began, as `id` and `words` ("the Docker
    # upgrade on alpha", from the window's lead event); None for an issue no window explains.
    maintenance: dict[str, Any] | None = None
    # Its story, as `id`, `shown` (how many of its members are open and not set aside) and
    # `title`, when two or more are; None otherwise. The title may be a model's, shown as text.
    story: dict[str, Any] | None = None


@dataclass(frozen=True)
class Fold:
    key: str
    label: str
    count: int
    # How many sources its members are on.
    hosts: int


@dataclass(frozen=True)
class Totals:
    """The whole hub's, whatever a list's filters: so that the page's sentence stays one fact."""

    open: int
    hosts: int
    needs: int
    can_wait: int
    # Streams not read, the dashboard's need that has no issue of its own.
    unread: int = 0
    # Hosts out of reach whose issue is not raised yet, which the dashboard counts by the host.
    down: int = 0
    # Open suggestions in Tuning to ignore a topic's noise, which Set aside points to.
    ignore_suggestions: int = 0
    # Open issues under the list's filters, shown outside Set aside, whose assessment suggests
    # something the page can do.
    suggestions: int = 0
    # Issues under the list's filters, all but the type, counted by type.
    types: dict[str, int] = field(default_factory=dict)
    # Open issues under the list's filters counted by the group they are shown under.
    buckets: dict[str, int] = field(default_factory=dict)
    # What changed since a time the owner gave, when they gave one: `needs`, `new` and `stopped`.
    since: dict[str, int] | None = None


@dataclass(frozen=True)
class IssuePage:
    issues: list[IssueRow]
    # The `before_id` of the next page, or None on the last.
    next: int | None
    # The folds of every page under the same filters, so that paging never splits a count.
    folds: list[Fold]
    # None when the read asked to go without, as every read of a page but its first does.
    totals: Totals | None
    # For a read of one group: where the next page starts, or None on the last.
    cursor: str | None = None


@dataclass(frozen=True)
class Sample:
    at_ms: int
    slot: str
    text: str


@dataclass(frozen=True)
class HourCount:
    hour_ms: int
    count: int


@dataclass(frozen=True)
class IssueEvent:
    at_ms: int
    type: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class StreamChange:
    at_ms: int
    kind: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class IssueDetail:
    issue: IssueRow
    samples: list[Sample]
    hours: list[HourCount]
    baseline_per_hour: float | None
    events: list[IssueEvent]
    changes: list[StreamChange]
    # When the problem was logged, from its stored samples; the issue's own times are when
    # Panoptes saw it, which is later for the backlog of a first pass.
    first_logged_ms: int | None
    last_logged_ms: int | None
    # Exactly as stored; only the detail reads it, and the API shapes it.
    verdict: Any
    # When the issue's source was first read, null until it has been.
    source_first_read_ms: int | None
    source_kind: str
    network: str | None
    image: str | None
    # The other issues with its topic on any source, not resolved, at most `MAX_RELATED`.
    related: list[IssueRow]
    # The lines kept around its newest beginnings, newest first.
    windows: list[Window] = field(default_factory=list)
    # The changes in the hours before it last began, by `pipeline/linked.py`'s rule.
    linked: list[LinkedChange] = field(default_factory=list)
    # The spike its stream was in when it last began.
    spike: Spike | None = None
    # An observation's episodes in the last day and the last week, by those names; None for a log.
    episodes: dict[str, Episodes] | None = None
    # For an observation that began more than once in the last day, how often and for how long.
    episode_sentence: str | None = None


def source_label(kind: str, name: str) -> str:
    label = _KIND_LABELS.get(kind, kind)
    # A source left with the name of its kind is not named twice.
    return name if name == label else f"{label} · {name}"


def is_muted(muted_until_ms: int | None, now_ms: int) -> bool:
    return muted_until_ms is not None and muted_until_ms > now_ms


# --- the needs list ----------------------------------------------------------------------------


def _alert_sent_ms() -> Any:
    """The newest `alert_sent` event of the issue's current episode. One from before the episode
    began belongs to an alert for the last one."""
    e = issue_events.c
    return (
        select(func.max(e.at_ms))
        .where(
            e.issue_id == issues.c.id,
            e.type == "alert_sent",
            e.at_ms >= issues.c.episode_started_ms,
        )
        .scalar_subquery()
    )


def _needs_query(now_ms: int) -> Any:
    c = issues.c
    return (
        select(
            c.id,
            c.source_id,
            c.stream_id,
            c.title,
            c.topic,
            c.status,
            c.level,
            c.count.label("occurrences"),
            c.last_seen_ms,
            c.episode_started_ms,
            c.escalated_ms,
            _alert_sent_ms().label("alert_sent_ms"),
            _rank().label("rank"),
            sources.c.name.label("source_name"),
            streams.c.name.label("stream_name"),
            c.kind,
            c.key,
            func.json_extract(c.verdict, "$.summary").label("summary"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .where(*_needs_filter(now_ms))
        .subquery()
    )


def can_wait_filter(now_ms: int) -> list[Any]:
    """What is open and watched but does not need attention: the digest's, over `issues` joined
    to `sources` and outer-joined to `streams`."""
    return [*_needs_filter(now_ms), _rank().is_(None)]


def _summary_line(summary: Any) -> str | None:
    if not isinstance(summary, str):
        return None
    return tidy(summary, MAX_SUMMARY) or None


def _reason_line(reason: Any) -> str | None:
    line = _summary_line(reason)
    # A line break becomes a space beside any the model wrote, so the runs are closed up.
    return None if line is None else " ".join(line.split())


def _need_reason(row: Any) -> str:
    # Untriaged shares the rank of new, so that the two sort together, but is named as the Issues
    # list names it.
    if row.rank == _NEW_RANK and row.status == str(Status.UNTRIAGED):
        return "untriaged"
    return _REASONS[row.rank]


def _need_since(q: Any) -> Any:
    """When a need of `_needs_query` began: its episode, or for one that got worse, when it did."""
    worse = or_(q.c.status == str(Status.WORSE), q.c.rank == _WORSE_RANK)
    return case(
        (and_(worse, q.c.escalated_ms.is_not(None)), q.c.escalated_ms),
        else_=q.c.episode_started_ms,
    )


def _need_order(q: Any) -> list[Any]:
    """The needs list's order over `_needs_query`, best first."""
    level_first = case((q.c.rank == _NEW_RANK, func.coalesce(q.c.level, -1)), else_=0)
    return [q.c.rank, level_first.desc(), q.c.last_seen_ms.desc(), q.c.id.desc()]


def _need_of(row: Any) -> Need:
    return Need(
        reason=_need_reason(row),
        title=row.title,
        issue_id=row.id,
        source=Ref(row.source_id, row.source_name),
        stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
        since_ms=row.since_ms,
        count=row.occurrences,
        level=row.level,
        error=None,
        # Muted issues are left out of the list.
        muted=False,
        alert_sent_ms=row.alert_sent_ms,
        summary=_summary_line(row.summary),
        topic=row.topic or None,
    )


def _folded(key: str, members: list[Need]) -> Need:
    # Ranked best first, so the first member gives the row its reason and place.
    first = members[0]
    sent = [m.alert_sent_ms for m in members if m.alert_sent_ms is not None]
    return Need(
        reason=first.reason,
        title=fold_label(key, len(members)),
        issue_id=None,
        source=first.source,
        stream=None,
        since_ms=min(m.since_ms for m in members),
        count=sum(m.count for m in members),
        level=first.level,
        error=None,
        muted=False,
        alert_sent_ms=max(sent) if sent else None,
        summary=None,
        fold=key,
        folded=len(members),
    )


async def _issue_needs(
    conn: AsyncConnection, now_ms: int, limit: int, only: int | None = None
) -> list[Need]:
    if limit <= 0:
        return []
    q = _needs_query(now_ms)
    on_source = [] if only is None else [q.c.source_id == only]
    rows = await conn.execute(
        select(q, _need_since(q).label("since_ms"))
        .where(q.c.rank.is_not(None), *on_source)
        .order_by(*_need_order(q))
        .limit(MAX_FOLD_SCAN)
    )
    ranked: list[tuple[str | None, Need]] = []
    groups: dict[str, list[Need]] = {}
    for row in rows:
        need = _need_of(row)
        key = fold_key(
            source_id=row.source_id,
            stream_id=row.stream_id,
            kind=row.kind,
            key=row.key,
            status=row.status,
        )
        ranked.append((key, need))
        if key is not None:
            groups.setdefault(key, []).append(need)
    found: list[Need] = []
    for key, need in ranked:
        if key is None or len(groups[key]) < FOLD_AT:
            found.append(need)
        elif groups[key][0] is need:
            found.append(_folded(key, groups[key]))
        if len(found) == limit:
            break
    return found


async def _can_wait(conn: AsyncConnection, now_ms: int) -> tuple[list[Need], int]:
    c = issues.c
    joined = issues.join(sources, sources.c.id == c.source_id).outerjoin(
        streams, streams.c.id == c.stream_id
    )
    rows = await conn.execute(
        select(
            c.id,
            c.title,
            c.source_id,
            c.stream_id,
            c.level,
            c.count.label("occurrences"),
            c.episode_started_ms,
            _alert_sent_ms().label("alert_sent_ms"),
            sources.c.name.label("source_name"),
            streams.c.name.label("stream_name"),
            func.json_extract(c.verdict, "$.summary").label("summary"),
        )
        .select_from(joined)
        .where(*can_wait_filter(now_ms))
        .order_by(c.last_seen_ms.desc(), c.id.desc())
        .limit(MAX_CAN_WAIT)
    )
    shown = [
        Need(
            reason="digest",
            title=row.title,
            issue_id=row.id,
            source=Ref(row.source_id, row.source_name),
            stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
            since_ms=row.episode_started_ms,
            count=row.occurrences,
            level=row.level,
            error=None,
            muted=False,
            alert_sent_ms=row.alert_sent_ms,
            summary=_summary_line(row.summary),
        )
        for row in rows
    ]
    total = (
        await conn.execute(select(func.count()).select_from(joined).where(*can_wait_filter(now_ms)))
    ).scalar_one()
    return shown, total - len(shown)


@dataclass(frozen=True)
class _NeedCounts:
    total: int
    # The best rank of each stream's needs, and each source's, by id.
    streams: dict[int, int]
    sources: dict[int, int]
    # How many needs each source has, by id.
    counted: dict[int, int] = field(default_factory=dict)


async def _need_counts(conn: AsyncConnection, now_ms: int) -> _NeedCounts:
    q = _needs_query(now_ms)
    rows = await conn.execute(
        select(q.c.source_id, q.c.stream_id, func.min(q.c.rank), func.count())
        .where(q.c.rank.is_not(None))
        .group_by(q.c.source_id, q.c.stream_id)
        .limit(MAX_SOURCES + MAX_STREAMS)
    )
    total = 0
    by_stream: dict[int, int] = {}
    by_source: dict[int, int] = {}
    counted: dict[int, int] = {}
    for source_id, stream_id, rank, count in rows:
        total += count
        if stream_id is not None:
            by_stream[stream_id] = rank
        by_source[source_id] = min(rank, by_source.get(source_id, rank))
        counted[source_id] = counted.get(source_id, 0) + count
    return _NeedCounts(total, by_stream, by_source, counted)


@dataclass(frozen=True)
class _Source:
    id: int
    name: str
    network: str | None
    kind: str
    enabled: bool
    created_ms: int
    first_read_ms: int | None
    last_ok_ms: int | None
    unreachable_since_ms: int | None
    last_error: str | None
    facts: Any = None


async def _sources(conn: AsyncConnection, only: int | None = None) -> list[_Source]:
    c = sources.c
    query = select(
        c.id,
        c.name,
        c.network,
        c.kind,
        c.enabled,
        c.created_ms,
        c.first_read_ms,
        c.last_ok_ms,
        c.unreachable_since_ms,
        c.last_error,
        c.facts,
    )
    if only is not None:
        query = query.where(c.id == only)
    rows = await conn.execute(query.order_by(c.id).limit(MAX_SOURCES))
    return [_Source(**row._mapping) for row in rows]


async def _unreachable_needs(
    conn: AsyncConnection, found: list[_Source], now_ms: int
) -> list[Need]:
    down = [
        (s.unreachable_since_ms, s)
        for s in found
        if s.enabled and s.unreachable_since_ms is not None
    ]
    if not down:
        return []
    c = issues.c
    rows = await conn.execute(
        select(
            c.source_id,
            c.id,
            c.title,
            c.count.label("occurrences"),
            c.muted_until_ms,
            _alert_sent_ms().label("alert_sent_ms"),
        )
        .where(
            c.source_id.in_([s.id for _, s in down]),
            c.stream_id.is_(None),
            c.kind == "observation",
            c.key == UNREACHABLE_KEY,
            c.status != _RESOLVED,
        )
        .limit(MAX_SOURCES)
    )
    raised = {row.source_id: row for row in rows}
    needs = []
    for since_ms, s in sorted(down, key=lambda pair: (pair[0], pair[1].id)):
        issue = raised.get(s.id)
        # Muted or pinned to ignore, the source is still not being read, so it stays listed.
        needs.append(
            Need(
                reason="unreachable",
                # Before its threshold the source has no issue yet, but it is out of reach all
                # the same.
                title="The host cannot be reached" if issue is None else issue.title,
                issue_id=None if issue is None else issue.id,
                source=Ref(s.id, s.name),
                stream=None,
                since_ms=since_ms,
                count=1 if issue is None else issue.occurrences,
                level=None,
                error=s.last_error,
                muted=issue is not None and is_muted(issue.muted_until_ms, now_ms),
                alert_sent_ms=None if issue is None else issue.alert_sent_ms,
            )
        )
    return needs


async def _unread_needs(conn: AsyncConnection) -> list[Need]:
    c = streams.c
    rows = await conn.execute(
        select(
            c.id,
            c.name,
            c.source_id,
            c.last_listed_ms,
            c.last_error,
            sources.c.name.label("source_name"),
        )
        .join(sources, sources.c.id == c.source_id)
        .where(
            sources.c.enabled,
            # While the source is out of reach its own row stands for every stream it has.
            sources.c.unreachable_since_ms.is_(None),
            c.last_error.is_not(None),
            ~c.ignored,
            c.logs_available,
            ~c.gone,
        )
        .order_by(c.last_listed_ms, c.id)
        .limit(MAX_STREAMS)
    )
    return [
        Need(
            reason="unread",
            title="The stream could not be read",
            issue_id=None,
            source=Ref(row.source_id, row.source_name),
            stream=Ref(row.id, row.name),
            since_ms=row.last_listed_ms,
            count=1,
            level=None,
            error=row.last_error,
            muted=False,
            alert_sent_ms=None,
        )
        for row in rows
    ]


# --- sources and streams -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Open:
    count: int
    silent: bool


async def _open_by_stream(conn: AsyncConnection) -> tuple[dict[int, _Open], dict[int, int]]:
    c = issues.c
    silent = func.max(case((and_(c.kind == "observation", c.key == SILENT_KEY), 1), else_=0))
    rows = await conn.execute(
        select(c.source_id, c.stream_id, func.count(), silent)
        .where(c.status != _RESOLVED)
        .group_by(c.source_id, c.stream_id)
        .limit(MAX_SOURCES + MAX_STREAMS)
    )
    by_stream: dict[int, _Open] = {}
    by_source: dict[int, int] = {}
    for source_id, stream_id, count, is_silent in rows:
        by_source[source_id] = by_source.get(source_id, 0) + count
        if stream_id is not None:
            by_stream[stream_id] = _Open(count, bool(is_silent))
    return by_stream, by_source


_VERSION_FACTS = ("docker", "kernel")


def _versions(facts: Any) -> dict[str, str]:
    """The versions among what the host said of itself; a boot is no version."""
    if not isinstance(facts, dict):
        return {}
    return {k: v for k in _VERSION_FACTS if isinstance(v := facts.get(k), str) and v}


def _stream_version(log_driver: str, image_id: str) -> str | None:
    # Home Assistant's streams are read from its journal and hold their version as the image id.
    return image_id or None if log_driver == "journal" else None


def _stream_state(row: Any, open_: _Open | None, need_rank: int | None) -> str:
    if row.ignored:
        return "ignored"
    if not row.logs_available:
        return "no_logs"
    if row.gone:
        return "gone"
    if row.last_error is not None:
        return "unread"
    if row.checkpoint is None:
        return "not_read"
    if need_rank is not None and need_rank < _SILENT_RANK:
        return "attention"
    if open_ is not None and open_.silent:
        return "silent"
    return "reading"


def _source_state(s: _Source, needs: _NeedCounts, unread: set[int]) -> str:
    if not s.enabled:
        return "off"
    if s.unreachable_since_ms is not None:
        return "unreachable"
    if s.last_ok_ms is None:
        return "not_read"
    if s.id in needs.sources or s.id in unread:
        return "attention"
    return "healthy"


async def _source_views(
    conn: AsyncConnection,
    found: list[_Source],
    needs: _NeedCounts,
    unread: list[Need],
    now_ms: int,
) -> list[SourceView]:
    c = streams.c
    rows = await conn.execute(
        select(
            c.id,
            c.source_id,
            c.name,
            c.key,
            c.ignored,
            c.logs_available,
            c.log_driver,
            c.gone,
            c.checkpoint,
            c.last_event_ms,
            c.last_error,
            c.pin,
            c.pin_origin,
            c.image,
            c.image_id,
            c.first_seen_ms,
            c.last_listed_ms,
            *hour_events(now_ms),
        )
        .order_by(c.source_id, c.gone, c.name, c.id)
        .limit(MAX_STREAMS)
    )
    open_streams, open_sources = await _open_by_stream(conn)
    by_source: dict[int, list[StreamView]] = {}
    for row in rows:
        open_ = open_streams.get(row.id)
        by_source.setdefault(row.source_id, []).append(
            StreamView(
                id=row.id,
                name=row.name,
                key=row.key,
                state=_stream_state(row, open_, needs.streams.get(row.id)),
                gone=bool(row.gone),
                events_per_hour=events_last_hour(row.this_hour, row.last_hour, now_ms),
                last_event_ms=row.last_event_ms,
                open_issues=0 if open_ is None else open_.count,
                no_logs=no_logs_reason(
                    ignored=row.ignored,
                    logs_available=row.logs_available,
                    log_driver=row.log_driver,
                ),
                error=row.last_error,
                pin=row.pin,
                pin_origin=row.pin_origin,
                image=row.image,
                version=_stream_version(row.log_driver, row.image_id),
                first_seen_ms=row.first_seen_ms,
                last_listed_ms=row.last_listed_ms,
            )
        )
    unread_sources = {need.source.id for need in unread}
    return [
        SourceView(
            id=s.id,
            name=s.name,
            network=s.network,
            kind=s.kind,
            enabled=s.enabled,
            state=_source_state(s, needs, unread_sources),
            error=s.last_error,
            events_per_hour=sum(v.events_per_hour for v in by_source.get(s.id, [])),
            last_read_ms=s.last_ok_ms,
            open_issues=open_sources.get(s.id, 0),
            first_read_ms=s.first_read_ms,
            created_ms=s.created_ms,
            versions=_versions(s.facts),
            streams=by_source.get(s.id, []),
        )
        for s in found
    ]


@dataclass(frozen=True)
class SourceState:
    id: int
    name: str
    network: str | None
    kind: str
    enabled: bool
    # As the dashboard reports it.
    state: str
    error: str | None
    first_read_ms: int | None


async def source_states(
    conn: AsyncConnection, *, now_ms: int, only: int | None = None
) -> list[SourceState]:
    """Every source, or the one named, with its state worked out as the dashboard's."""
    found = await _sources(conn, only)
    needs = await _need_counts(conn, now_ms)
    unread = {need.source.id for need in await _unread_needs(conn)}
    return [
        SourceState(
            id=s.id,
            name=s.name,
            network=s.network,
            kind=s.kind,
            enabled=s.enabled,
            state=_source_state(s, needs, unread),
            error=s.last_error,
            first_read_ms=s.first_read_ms,
        )
        for s in found
    ]


@dataclass(frozen=True)
class PickedStream:
    id: int
    name: str
    gone: bool


@dataclass(frozen=True)
class RatedStream(PickedStream):
    events_per_hour: int


@dataclass(frozen=True)
class PickedSource:
    id: int
    name: str
    kind: str
    enabled: bool
    first_read_ms: int | None
    streams: list[PickedStream]


async def picker_sources(
    conn: AsyncConnection, rates_at_ms: int | None = None
) -> list[PickedSource]:
    """Every source with its streams, in the dashboard's order, holding only what a page's
    pickers name them by: the dashboard works out far more, and the pickers were most of its
    reads. With `rates_at_ms`, the time now, each stream also has its lines in the last hour as
    the dashboard counts them, for the list the logs are chosen from."""
    c = streams.c
    rated = () if rates_at_ms is None else hour_events(rates_at_ms)
    by_source: dict[int, list[PickedStream]] = defaultdict(list)
    for row in await conn.execute(
        select(c.id, c.source_id, c.name, c.gone, *rated)
        .order_by(c.source_id, c.gone, c.name, c.id)
        .limit(MAX_STREAMS)
    ):
        by_source[row.source_id].append(
            PickedStream(row.id, row.name, bool(row.gone))
            if rates_at_ms is None
            else RatedStream(
                row.id,
                row.name,
                bool(row.gone),
                events_last_hour(row.this_hour, row.last_hour, rates_at_ms),
            )
        )
    return [
        PickedSource(s.id, s.name, s.kind, s.enabled, s.first_read_ms, by_source[s.id])
        for s in await _sources(conn)
    ]


# --- counts ------------------------------------------------------------------------------------


async def _kpis(conn: AsyncConnection, day_start_ms: int, open_issues: int) -> Kpis:
    c = streams.c
    watched = and_(~c.gone, ~c.ignored, c.logs_available, sources.c.enabled)
    row = (
        await conn.execute(
            select(
                func.count().filter(watched),
                func.count().filter(~c.gone),
            ).join(sources, sources.c.id == c.source_id)
        )
    ).one()
    # Counts are kept per clock hour, so today starts with the hour local midnight falls in.
    first_hour = day_start_ms - day_start_ms % _HOUR_MS
    events = (
        await conn.execute(
            select(func.coalesce(func.sum(stream_hours.c.events), 0)).where(
                stream_hours.c.hour_ms >= first_hour
            )
        )
    ).scalar_one()
    seen = (
        await conn.execute(
            select(func.count()).where(
                patterns.c.last_seen_ms >= day_start_ms, patterns.c.fingerprint != OVERFLOW
            )
        )
    ).scalar_one()
    return Kpis(int(row[0]), int(row[1]), open_issues, int(events), int(seen))


async def _pipeline(
    conn: AsyncConnection, day_start_ms: int, patterns_today: int
) -> PipelineCounts:
    c = runs.c
    columns = (
        c.events_read,
        c.candidates,
        c.known_or_ignored,
        c.new_issues,
        c.triaged,
        c.model_cost_micro,
        c.digest_items,
        c.alerts,
        c.ignored_events,
        c.known_events,
    )
    counted = (c.started_ms >= day_start_ms, c.finished_ms.is_not(None))
    row = (
        await conn.execute(
            select(*(func.coalesce(func.sum(col), 0) for col in columns), func.count()).where(
                *counted
            )
        )
    ).one()
    unpriced = unpriced_call(model_calls.c.run_id.in_(select(c.id).where(*counted)))
    cost_known = not (await conn.execute(select(unpriced))).scalar_one()
    (
        events_read,
        candidates,
        known_or_ignored,
        new_issues,
        triaged,
        cost_micro,
        digest_items,
        alerts,
        ignored_events,
        known_events,
        count,
    ) = (int(v) for v in row)
    # Each run counts the patterns it saw, so a sum would count a pattern once for every run.
    return PipelineCounts(
        events_read,
        candidates,
        patterns_today,
        known_or_ignored,
        new_issues,
        count,
        triaged,
        usd_text(cost_micro),
        cost_known,
        digest_items,
        alerts,
        ignored_events,
        known_events,
    )


async def _open_issues(conn: AsyncConnection) -> int:
    return int(
        (await conn.execute(select(func.count()).where(issues.c.status != _RESOLVED))).scalar_one()
    )


def _next_run(
    last_run: tuple[int, int] | None, interval_seconds: int, next_pass_ms: int | None
) -> int | None:
    """The schedule's own time for its next pass, `next_pass_ms`, while it runs, since a pass asked
    for between leaves it; otherwise an interval after the last pass began."""
    if next_pass_ms is not None:
        return next_pass_ms
    return None if last_run is None else last_run[0] + interval_seconds * 1000


async def _last_run(conn: AsyncConnection) -> tuple[int, int] | None:
    row = (
        await conn.execute(
            select(runs.c.started_ms, runs.c.finished_ms)
            .where(runs.c.finished_ms.is_not(None))
            .order_by(runs.c.id.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else (int(row.started_ms), int(row.finished_ms))


# --- activity ----------------------------------------------------------------------------------


async def _notification_items(conn: AsyncConnection) -> list[Activity]:
    """What was sent, once for each notification at its first real send (a dry run's logged
    delivery is not one), and each delivery that failed for good. A test is the owner's own and
    answers on the spot, so it is not news."""
    n = notifications.c
    d = deliveries.c
    first_sent = func.min(d.sent_ms).label("sent_ms")
    sent = await conn.execute(
        select(
            first_sent,
            n.kind,
            n.title,
            n.digest_id,
            digests.c.kind.label("digest_kind"),
            streams.c.name.label("stream_name"),
            sources.c.kind.label("source_kind"),
            sources.c.name.label("source_name"),
        )
        .select_from(
            notifications.join(deliveries, d.notification_id == n.id)
            .outerjoin(digests, digests.c.id == n.digest_id)
            .outerjoin(streams, streams.c.id == n.stream_id)
            .outerjoin(sources, sources.c.id == n.source_id)
        )
        .where(n.kind.in_(("alert", "digest")), d.status == "sent")
        .group_by(n.id)
        .order_by(first_sent.desc(), n.id.desc())
        .limit(MAX_ACTIVITY)
    )
    items = []
    for row in sent:
        if row.kind == "digest":
            text = (
                "Daily digest sent: all clear"
                if row.digest_kind == "all_clear"
                else "Daily digest sent"
            )
            items.append(Activity(row.sent_ms, "digest", text, None, row.digest_id))
            continue
        if row.stream_name is not None:
            place = row.stream_name
        elif row.source_name is not None:
            place = source_label(row.source_kind, row.source_name)
        else:
            # A roll-up of several places is named by its own title.
            place = row.title
        items.append(Activity(row.sent_ms, "alert", f"Alert sent: {place}", None))
    failed = await conn.execute(
        select(d.last_attempt_ms)
        .join(notifications, n.id == d.notification_id)
        .where(d.status == "failed", n.kind != "test", d.last_attempt_ms.is_not(None))
        .order_by(d.last_attempt_ms.desc(), d.id.desc())
        .limit(MAX_ACTIVITY)
    )
    for (at_ms,) in failed:
        items.append(Activity(at_ms, "delivery", "A notification could not be delivered", None))
    return items


async def _activity(conn: AsyncConnection, found: list[_Source], now_ms: int) -> list[Activity]:
    e = issue_events.c
    rows = await conn.execute(
        select(
            e.at_ms,
            e.type,
            issues.c.id,
            issues.c.title,
            streams.c.name.label("stream_name"),
            sources.c.kind,
            sources.c.name.label("source_name"),
        )
        .join(issues, issues.c.id == e.issue_id)
        .join(sources, sources.c.id == issues.c.source_id)
        .outerjoin(streams, streams.c.id == issues.c.stream_id)
        # An alert is one line however many issues it covered, which `_notification_items` has.
        # An assistant's note says nothing of what the hub saw; the issue's history names it.
        .where(e.type != "alert_sent", e.type.not_in(ASSISTANT_EVENTS))
        .order_by(e.at_ms.desc(), e.id.desc())
        .limit(MAX_ACTIVITY)
    )
    items = []
    for row in rows:
        where = row.stream_name or source_label(row.kind, row.source_name)
        verb = _ISSUE_VERBS.get(row.type, row.type.replace("_", " "))
        items.append(Activity(row.at_ms, "issue", f'{where}: "{row.title}" {verb}', row.id))
    s = stream_changes.c
    changes = await conn.execute(
        select(s.at_ms, s.kind, streams.c.name, s.detail)
        .join(streams, streams.c.id == s.stream_id)
        .where(s.kind != "pinned")
        .order_by(s.at_ms.desc(), s.id.desc())
        .limit(MAX_ACTIVITY)
    )
    for at_ms, kind, name, detail in changes:
        text = _CHANGE_TEXTS.get(kind, "{} changed").format(name)
        if kind == "updated":
            text += _version_move(detail)
        items.append(Activity(at_ms, "change", text, None))
    items.extend(await _notification_items(conn))
    for source in found:
        label = source_label(source.kind, source.name)
        if source.unreachable_since_ms is not None:
            items.append(
                Activity(source.unreachable_since_ms, "source", f"{label} could not be read", None)
            )
        if source.first_read_ms is not None:
            items.append(
                Activity(source.first_read_ms, "source", f"Panoptes started watching {label}", None)
            )
    items.sort(key=lambda a: a.at_ms, reverse=True)
    return items[:MAX_ACTIVITY]


# --- a stream's hours of volume ---------------------------------------------------------------

VOLUME_HOURS = 24
_HOUR_MS = 3_600_000


@dataclass(frozen=True)
class VolumeHour:
    hour_ms: int
    events: int
    # Whether the hour was read whole: an hour not read says nothing of how busy it was.
    read: bool
    # The worst of the stream's issues seen in the hour, not counting what is set aside:
    # `needs` for one that needs the owner, else `error` or `warning` by its level.
    cap: str | None = None


async def stream_volume(
    conn: AsyncConnection, stream_id: int, *, now_ms: int, hours: int = VOLUME_HOURS
) -> list[VolumeHour] | None:
    """The stream's stored events in each of the `hours` clock hours up to the current one,
    oldest first, or None for no such stream."""
    if (await conn.execute(select(streams.c.id).where(streams.c.id == stream_id))).first() is None:
        return None
    current = now_ms - now_ms % _HOUR_MS
    first = current - (hours - 1) * _HOUR_MS
    h = stream_hours.c
    rows = await conn.execute(
        select(h.hour_ms, h.events).where(
            h.stream_id == stream_id, h.hour_ms >= first, h.hour_ms <= current
        )
    )
    events = {int(hour): int(count) for hour, count in rows}
    r = stream_read_hours.c
    read = set(
        (
            await conn.execute(
                select(r.hour_ms).where(
                    r.stream_id == stream_id, r.hour_ms >= first, r.hour_ms <= current
                )
            )
        ).scalars()
    )
    caps = await _caps(conn, stream_id, first, current, now_ms)
    return [
        VolumeHour(
            hour_ms=hour, events=int(events.get(hour, 0)), read=hour in read, cap=caps.get(hour)
        )
        for hour in range(first, current + 1, _HOUR_MS)
    ]


# --- a stream's routine lines -----------------------------------------------------------------

# How many of a stream's routine patterns are named, the busiest first; the rest are counted.
ROUTINE_SHOWN = 3
# An issue in one of these is still going, so its pattern is not yet routine, whatever its
# verdict. Any other status (resolved, or settled as routine) has stopped asking for anything.
_GOING = tuple(
    str(s) for s in (Status.NEW, Status.UNTRIAGED, Status.OPEN, Status.WORSE, Status.RETURNED)
)


@dataclass(frozen=True)
class RoutinePattern:
    issue_id: int
    # Lines of the stream's log, redacted: shown only as text.
    template: str
    count: int
    last_seen_ms: int


@dataclass(frozen=True)
class RoutineLines:
    kinds: int
    lines: int
    # The first sighting of the oldest routine pattern still in the index, which forgets a
    # pattern long unseen: the counts run from then.
    since_ms: int | None
    top: list[RoutinePattern]


async def routine_lines(conn: AsyncConnection, stream_id: int) -> RoutineLines | None:
    """What the stream writes that asks nothing of the owner, from its pattern index, or None
    for no such stream: every pattern that never became an issue, and every one whose issue
    the model judged noise and that is no longer going. The overflow row is no one kind of
    line, so it is left out. Only a pattern that is an issue's keeps its template, so only those
    are named, each with its issue."""
    if (await conn.execute(select(streams.c.id).where(streams.c.id == stream_id))).first() is None:
        return None
    p, i = patterns.c, issues.c
    joined = patterns.outerjoin(
        issues, and_(i.stream_id == p.stream_id, i.kind == "log", i.key == p.fingerprint)
    )
    routine = and_(
        p.stream_id == stream_id,
        p.fingerprint != OVERFLOW,
        or_(i.id.is_(None), and_(i.severity == "ignore", i.status.not_in(_GOING))),
    )
    kinds, lines, since = (
        await conn.execute(
            select(func.count(), func.coalesce(func.sum(p.count), 0), func.min(p.first_seen_ms))
            .select_from(joined)
            .where(routine)
        )
    ).one()
    rows = await conn.execute(
        select(i.id, p.template, p.count, p.last_seen_ms)
        .select_from(joined)
        .where(routine, i.id.is_not(None), p.template.is_not(None))
        .order_by(p.count.desc(), p.last_seen_ms.desc(), i.id)
        .limit(ROUTINE_SHOWN)
    )
    return RoutineLines(
        kinds=int(kinds),
        lines=int(lines),
        since_ms=None if since is None else int(since),
        top=[
            RoutinePattern(issue_id=int(a), template=str(t), count=int(n), last_seen_ms=int(s))
            for a, t, n, s in rows
        ],
    )


_CAPS = ("needs", "error", "warning")


async def _caps(
    conn: AsyncConnection, stream_id: int, first: int, current: int, now_ms: int
) -> dict[int, str]:
    i, c = issue_hours.c, issues.c
    bucket = bucket_case(now_ms)
    worst = case(
        (bucket == "needs", 0),
        (c.level >= Level.ERROR, 1),
        (c.level >= Level.WARNING, 2),
        else_=None,
    )
    rows = await conn.execute(
        select(i.hour_ms, func.min(worst))
        .select_from(
            issue_hours.join(issues, issues.c.id == i.issue_id)
            .join(sources, sources.c.id == c.source_id)
            .outerjoin(streams, streams.c.id == c.stream_id)
        )
        .where(
            c.stream_id == stream_id,
            i.hour_ms >= first,
            i.hour_ms <= current,
            i.count > 0,
            bucket != "aside",
        )
        .group_by(i.hour_ms)
    )
    return {int(hour): _CAPS[rank] for hour, rank in rows if rank is not None}


# --- what changed on a host -------------------------------------------------------------------

MAX_HOST_CHANGES = 50
HOST_CHANGES_MS = 7 * 86_400_000
# What changed in what runs; a log read again or a pin is not one.
_RUN_CHANGES = ("created", "image_changed", "updated")


@dataclass(frozen=True)
class HostChange:
    at_ms: int
    kind: str
    # A container created as the hub first saw it, rather than made again in its place.
    first: bool
    stream: Ref
    # The source's own text, from the detail the pipeline wrote; None where it said none.
    image: str | None
    # An update's versions.
    from_: str | None
    to: str | None


def _said(detail: Any, key: str) -> str | None:
    value = detail.get(key) if isinstance(detail, dict) else None
    return value if isinstance(value, str) and value else None


async def host_changes(
    conn: AsyncConnection, source_id: int, *, now_ms: int
) -> list[HostChange] | None:
    """What changed in what the host runs over the last seven days, newest first; None for no
    such host. A service that went is told at the time it was last listed."""
    if await _sources(conn, source_id) == []:
        return None
    since_ms = now_ms - HOST_CHANGES_MS
    s = stream_changes.c
    rows = await conn.execute(
        select(s.at_ms, s.kind, s.detail, streams.c.id, streams.c.name, streams.c.first_seen_ms)
        .join(streams, streams.c.id == s.stream_id)
        .where(
            streams.c.source_id == source_id,
            s.kind.in_(_RUN_CHANGES),
            s.at_ms >= since_ms,
        )
        .order_by(s.at_ms.desc(), s.id.desc())
        .limit(MAX_HOST_CHANGES)
    )
    found = [
        HostChange(
            at_ms=row.at_ms,
            kind=row.kind,
            first=row.kind == "created" and row.at_ms <= row.first_seen_ms,
            stream=Ref(row.id, row.name),
            image=None if row.kind == "updated" else _said(row.detail, "image"),
            from_=_said(row.detail, "from") if row.kind == "updated" else None,
            to=_said(row.detail, "to") if row.kind == "updated" else None,
        )
        for row in rows
    ]
    c = streams.c
    gone = await conn.execute(
        select(c.id, c.name, c.image, c.last_listed_ms)
        # One the owner chose not to watch is no news when it goes, as in what changed since a
        # time.
        .where(c.source_id == source_id, c.gone, ~c.ignored, c.last_listed_ms >= since_ms)
        .order_by(c.last_listed_ms.desc(), c.id.desc())
        .limit(MAX_HOST_CHANGES)
    )
    found += [
        HostChange(
            at_ms=row.last_listed_ms,
            kind="gone",
            first=False,
            stream=Ref(row.id, row.name),
            image=row.image or None,
            from_=None,
            to=None,
        )
        for row in gone
    ]
    # Stable, so that at one time what went stands after what else was recorded then.
    found.sort(key=lambda change: change.at_ms, reverse=True)
    return found[:MAX_HOST_CHANGES]


# --- the dashboard -----------------------------------------------------------------------------


def _verdict_state(
    found: list[_Source], last_run: tuple[int, int] | None, needs: int, now_ms: int
) -> str:
    enabled = [s for s in found if s.enabled]
    if not enabled:
        return "empty"
    if last_run is None:
        return "reading"
    if needs:
        return "attention"
    return "quiet"


@dataclass(frozen=True)
class _AllNeeds:
    # The unreachable sources and unread streams come first and are counted beside the ranked
    # issues: the one total of what needs attention, wherever it is shown.
    first: list[Need]
    unread: list[Need]
    counts: _NeedCounts

    @property
    def total(self) -> int:
        return len(self.first) + self.counts.total


async def _all_needs(conn: AsyncConnection, found: list[_Source], now_ms: int) -> _AllNeeds:
    counts = await _need_counts(conn, now_ms)
    unreachable = await _unreachable_needs(conn, found, now_ms)
    unread = await _unread_needs(conn)
    return _AllNeeds(unreachable + unread, unread, counts)


async def _things(conn: AsyncConnection, all_needs: _AllNeeds, now_ms: int) -> int:
    """How many things need the owner, as the pages tell them: the issues among the needs that
    are told as one story count once, and so do those of one problem (one source and one topic,
    as `store/problems.py` groups them). A host out of reach and a stream not read are each one,
    as they are among the needs."""
    q = _needs_query(now_ms)
    rows = list(
        await conn.execute(
            select(q.c.id, q.c.source_id, func.lower(q.c.topic).label("topic_key")).where(
                q.c.rank.is_not(None)
            )
        )
    )
    ids = [row.id for row in rows]
    told: dict[int, StoryRef] = {}
    for start in range(0, len(ids), _ID_LIST_MAX):
        told |= await story_refs(conn, ids[start : start + _ID_LIST_MAX], now_ms=now_ms)
    # An issue may be of a story and of a problem at once, which then are one thing together.
    thing = {issue_id: issue_id for issue_id in ids}

    def root(issue_id: int) -> int:
        while thing[issue_id] != issue_id:
            issue_id = thing[issue_id]
        return issue_id

    first: dict[tuple[Any, ...], int] = {}
    for row in rows:
        keys: list[tuple[Any, ...]] = []
        if row.topic_key:
            keys.append(("problem", row.source_id, row.topic_key))
        if row.id in told:
            keys.append(("story", told[row.id].id))
        for key in keys:
            thing[root(row.id)] = root(first.setdefault(key, row.id))
    return len(all_needs.first) + len({root(issue_id) for issue_id in ids})


@dataclass(frozen=True)
class Attention:
    """What the sidebar shows on every page: the dashboard's needs count and its run timing."""

    needs: int
    last_run_ms: int | None
    next_run_ms: int | None
    interval_seconds: int
    suggestions: int
    # The needs as the owner is told them: those of one story, or of one problem, counted once.
    things: int = 0


async def read_attention(
    conn: AsyncConnection, *, now_ms: int, interval_seconds: int, next_pass_ms: int | None = None
) -> Attention:
    all_needs = await _all_needs(conn, await _sources(conn), now_ms)
    last_run = await _last_run(conn)
    return Attention(
        needs=all_needs.total,
        things=await _things(conn, all_needs, now_ms),
        last_run_ms=None if last_run is None else last_run[1],
        next_run_ms=_next_run(last_run, interval_seconds, next_pass_ms),
        interval_seconds=interval_seconds,
        suggestions=await open_count(conn),
    )


async def _needs_of(
    conn: AsyncConnection, all_needs: _AllNeeds, now_ms: int, limit: int
) -> tuple[list[Need], int]:
    needs = all_needs.first + await _issue_needs(conn, now_ms, limit - len(all_needs.first))
    return needs[:limit], all_needs.total


async def read_needs(conn: AsyncConnection, *, now_ms: int, limit: int) -> tuple[list[Need], int]:
    """The needs in the dashboard's order, with the check folds applied and at most `limit` rows,
    and the total count of needs, which the rows may not reach."""
    all_needs = await _all_needs(conn, await _sources(conn), now_ms)
    return await _needs_of(conn, all_needs, now_ms, limit)


@dataclass(frozen=True)
class HostSummary:
    id: int
    name: str
    # As the dashboard reports it.
    state: str
    last_read_ms: int | None
    open_issues: int


@dataclass(frozen=True)
class HubSummary:
    """The dashboard's verdict in brief, for the whole hub or one host: what needs attention and
    the first of it, the open issues by effective severity, each host and its freshness, the run
    timing and the windows of maintenance under way."""

    state: str
    needs: int
    first: list[Need]
    open_issues: int
    # Open issues counted by their severity, None for those not yet judged.
    by_severity: dict[str | None, int]
    hosts: list[HostSummary]
    last_run_ms: int | None
    next_run_ms: int | None
    maintenance: int


async def read_hub_summary(
    conn: AsyncConnection,
    *,
    now_ms: int,
    interval_seconds: int,
    limit: int,
    only: int | None = None,
    next_pass_ms: int | None = None,
) -> HubSummary:
    """Counted as the dashboard counts, over every open issue, and with `only`, over that host's;
    at most `limit` needs listed, in the dashboard's order."""
    everywhere = await _sources(conn)
    found = everywhere if only is None else [s for s in everywhere if s.id == only]
    all_needs = await _all_needs(conn, everywhere, now_ms)
    first = [n for n in all_needs.first if only is None or n.source.id == only]
    total = len(first) + (
        all_needs.counts.total if only is None else all_needs.counts.counted.get(only, 0)
    )
    listed = (first + await _issue_needs(conn, now_ms, limit - len(first), only))[:limit]
    c = issues.c
    on_source = [] if only is None else [c.source_id == only]
    by_severity: dict[str | None, int] = {}
    by_source: dict[int, int] = {}
    for source_id, severity, count in await conn.execute(
        select(c.source_id, c.severity, func.count())
        .where(c.status != _RESOLVED, *on_source)
        .group_by(c.source_id, c.severity)
    ):
        by_severity[severity] = by_severity.get(severity, 0) + count
        by_source[source_id] = by_source.get(source_id, 0) + count
    unread = {need.source.id for need in all_needs.unread}
    last_run = await _last_run(conn)
    windows = unsettled_windows(now_ms).subquery()
    maintenance = (await conn.execute(select(func.count()).select_from(windows))).scalar_one()
    return HubSummary(
        state=_verdict_state(found, last_run, total, now_ms),
        needs=total,
        first=listed,
        open_issues=sum(by_severity.values()),
        by_severity=by_severity,
        hosts=[
            HostSummary(
                s.id,
                s.name,
                _source_state(s, all_needs.counts, unread),
                s.last_ok_ms,
                by_source.get(s.id, 0),
            )
            for s in found
        ],
        last_run_ms=None if last_run is None else last_run[1],
        next_run_ms=_next_run(last_run, interval_seconds, next_pass_ms),
        maintenance=int(maintenance),
    )


async def need_issue_ids(conn: AsyncConnection, *, now_ms: int) -> set[int]:
    """Every issue among the needs, the folded and those past any limit of rows included. An
    unreachable source's own issue is one: the needs filter leaves it out of the ranks, since the
    source's row stands for it, and that row carries it."""
    q = _needs_query(now_ms)
    ranked = set((await conn.execute(select(q.c.id).where(q.c.rank.is_not(None)))).scalars())
    first = (await _all_needs(conn, await _sources(conn), now_ms)).first
    return ranked | {need.issue_id for need in first if need.issue_id is not None}


async def can_wait_issue_ids(conn: AsyncConnection, *, now_ms: int) -> set[int]:
    """Every issue the dashboard counts as able to wait."""
    joined = issues.join(sources, sources.c.id == issues.c.source_id).outerjoin(
        streams, streams.c.id == issues.c.stream_id
    )
    rows = await conn.execute(
        select(issues.c.id).select_from(joined).where(*can_wait_filter(now_ms))
    )
    return set(rows.scalars())


async def read_dashboard(
    conn: AsyncConnection,
    *,
    now_ms: int,
    day_start_ms: int,
    interval_seconds: int,
    next_pass_ms: int | None = None,
) -> Dashboard:
    found = await _sources(conn)
    all_needs = await _all_needs(conn, found, now_ms)
    counts, unread = all_needs.counts, all_needs.unread
    needs, total = await _needs_of(conn, all_needs, now_ms, MAX_NEEDS)
    can_wait, can_wait_more = await _can_wait(conn, now_ms)
    last_run = await _last_run(conn)
    views = await _source_views(conn, found, counts, unread, now_ms)
    kpis = await _kpis(conn, day_start_ms, await _open_issues(conn))
    verdict = Verdict(
        state=_verdict_state(found, last_run, total, now_ms),
        needs=total,
        streams=kpis.streams_watched,
        sources=sum(1 for s in found if s.enabled),
        last_run_ms=None if last_run is None else last_run[1],
        next_run_ms=_next_run(last_run, interval_seconds, next_pass_ms),
        things=await _things(conn, all_needs, now_ms),
    )
    return Dashboard(
        verdict=verdict,
        needs=needs,
        needs_more=total - sum(n.folded for n in needs),
        can_wait=can_wait,
        can_wait_more=can_wait_more,
        kpis=kpis,
        pipeline=await _pipeline(conn, day_start_ms, kpis.patterns_today),
        sources=views,
        activity=await _activity(conn, found, now_ms),
        interval_seconds=interval_seconds,
    )


# --- lanes -------------------------------------------------------------------------------------


async def _lane_events(
    conn: AsyncConnection, first_hour_ms: int, last_hour_ms: int
) -> dict[tuple[int, int], int]:
    h = stream_hours.c
    rows = await conn.execute(
        select(streams.c.source_id, h.hour_ms, func.sum(h.events))
        .select_from(stream_hours.join(streams, streams.c.id == h.stream_id))
        .where(h.hour_ms >= first_hour_ms, h.hour_ms <= last_hour_ms)
        .group_by(streams.c.source_id, h.hour_ms)
    )
    return {(source_id, hour_ms): int(events) for source_id, hour_ms, events in rows}


def _add_spans(into: dict[int, list[Span]], source_id: int, *found: Span) -> None:
    into.setdefault(source_id, []).extend(found)


async def _outage_spans(
    conn: AsyncConnection, first_hour_ms: int, now_ms: int, into: dict[int, list[Span]]
) -> None:
    c = issues.c
    e = issue_events.c
    joined = issue_events.join(issues, c.id == e.issue_id).join(
        sources, sources.c.id == c.source_id
    )
    # A source turned off is not read again, so its outage would never be resolved and would
    # stay red for ever: red means out of reach now.
    outage = and_(
        sources.c.enabled,
        c.kind == "observation",
        c.key == UNREACHABLE_KEY,
        c.stream_id.is_(None),
        e.type.in_(("created", "returned", "resolved")),
    )
    # The last event before the window says whether the source was out of reach as it began.
    before = (
        select(func.max(e.id))
        .select_from(joined)
        .where(outage, e.at_ms < first_hour_ms)
        .group_by(e.issue_id)
    )
    rows = await conn.execute(
        select(c.source_id, e.issue_id, e.at_ms, e.type)
        .select_from(joined)
        .where(outage, or_(e.at_ms >= first_hour_ms, e.id.in_(before)))
        .order_by(e.issue_id, e.at_ms, e.id)
    )
    events: dict[tuple[int, int], list[tuple[int, str]]] = {}
    for row in rows:
        events.setdefault((row.source_id, row.issue_id), []).append((row.at_ms, row.type))
    for (source_id, _), found in events.items():
        _add_spans(into, source_id, *outage_spans(found, now_ms))


async def _need_spans(conn: AsyncConnection, now_ms: int, into: dict[int, list[Span]]) -> None:
    q = _needs_query(now_ms)
    rows = await conn.execute(
        select(q.c.source_id, func.min(_need_since(q)), func.min(q.c.episode_started_ms))
        .where(q.c.rank.is_not(None), q.c.rank != _SILENT_RANK)
        .group_by(q.c.source_id)
        .limit(MAX_SOURCES)
    )
    # Each need's earlier hours end where its own hours since begin, at or after the earliest of
    # those, so a source's needs together mark what the earliest of each would.
    for source_id, since_ms, episode_ms in rows:
        _add_spans(
            into, source_id, Span(since_ms, now_ms, "now"), Span(episode_ms, since_ms, "earlier")
        )


async def _alerted_spans(
    conn: AsyncConnection, first_hour_ms: int, into: dict[int, list[Span]]
) -> None:
    c = issues.c
    e = issue_events.c
    alerted = (
        select(e.id)
        .where(e.issue_id == c.id, e.type == "alert_sent", e.at_ms >= c.episode_started_ms)
        .exists()
    )
    rows = await conn.execute(
        select(c.source_id, c.episode_started_ms, c.resolved_ms).where(
            c.status == _RESOLVED, c.resolved_ms >= first_hour_ms, alerted
        )
    )
    for source_id, episode_ms, resolved_ms in rows:
        _add_spans(into, source_id, Span(episode_ms, resolved_ms, "alerted"))


async def _maintenance_spans(
    conn: AsyncConnection, first_hour_ms: int, into: dict[int, list[Span]]
) -> None:
    e = maintenance_events.c
    rows = await conn.execute(select(e.source_id, e.at_ms).where(e.at_ms >= first_hour_ms))
    # One millisecond is enough: the hour that holds the event is the hour that is marked.
    for source_id, at_ms in rows:
        _add_spans(into, source_id, Span(at_ms, at_ms + 1, "maintenance"))


async def _best_needs(conn: AsyncConnection, now_ms: int) -> dict[int, LaneNeed]:
    q = _needs_query(now_ms)
    place = func.row_number().over(partition_by=q.c.source_id, order_by=_need_order(q))
    ranked = select(q, place.label("place")).where(q.c.rank.is_not(None)).subquery()
    rows = await conn.execute(select(ranked).where(ranked.c.place == 1).limit(MAX_SOURCES))
    return {row.source_id: LaneNeed(_need_reason(row), row.title, row.stream_name) for row in rows}


async def _can_wait_counts(conn: AsyncConnection, now_ms: int) -> dict[int, int]:
    c = issues.c
    joined = issues.join(sources, sources.c.id == c.source_id).outerjoin(
        streams, streams.c.id == c.stream_id
    )
    rows = await conn.execute(
        select(c.source_id, func.count())
        .select_from(joined)
        .where(*can_wait_filter(now_ms))
        .group_by(c.source_id)
    )
    return {source_id: count for source_id, count in rows}


async def read_lanes(conn: AsyncConnection, *, now_ms: int, hours: int = MAX_LANE_HOURS) -> Lanes:
    """A lane for every source, in id order, of the `hours` clock hours up to the current one."""
    last_hour_ms = now_ms - now_ms % _HOUR_MS
    first_hour_ms = last_hour_ms - (hours - 1) * _HOUR_MS
    found = await _sources(conn)
    events = await _lane_events(conn, first_hour_ms, last_hour_ms)
    spans: dict[int, list[Span]] = {}
    await _outage_spans(conn, first_hour_ms, now_ms, spans)
    await _need_spans(conn, now_ms, spans)
    await _alerted_spans(conn, first_hour_ms, spans)
    await _maintenance_spans(conn, first_hour_ms, spans)
    for s in found:
        # Before its threshold the source has no issue yet, but it is out of reach all the same.
        if s.enabled and s.unreachable_since_ms is not None:
            _add_spans(spans, s.id, Span(s.unreachable_since_ms, now_ms, "down"))
    needs: dict[int, LaneNeed] = {}
    for first in await _unreachable_needs(conn, found, now_ms) + await _unread_needs(conn):
        stream = None if first.stream is None else first.stream.name
        needs.setdefault(first.source.id, LaneNeed(first.reason, first.title, stream))
    for source_id, best in (await _best_needs(conn, now_ms)).items():
        needs.setdefault(source_id, best)
    waiting = await _can_wait_counts(conn, now_ms)
    lanes = []
    for s in found:
        created_hour_ms = s.created_ms - s.created_ms % _HOUR_MS
        cells: list[int | None] = [
            None if hour_ms < created_hour_ms else events.get((s.id, hour_ms), 0)
            for hour_ms in range(first_hour_ms, last_hour_ms + 1, _HOUR_MS)
        ]
        lanes.append(
            Lane(
                source_id=s.id,
                events=cells,
                marks=mark_hours(first_hour_ms, hours, spans.get(s.id, [])),
                need=needs.get(s.id),
                can_wait=waiting.get(s.id, 0),
            )
        )
    return Lanes(first_hour_ms=first_hour_ms, hours=hours, lanes=lanes)


# --- issues ------------------------------------------------------------------------------------


# The related issues an issue's page lists.
MAX_RELATED = 50
_TOPIC_PREFIX = "topic:"


def _related_count() -> Any:
    """How many other issues, on any source, share the row's topic, in any case, unresolved. An
    observation of a source as a whole is related to nothing, so that two hosts down at once are
    never tied together by a word."""
    c = issues.c
    alias = issues.alias("other")
    other = alias.c
    return (
        select(func.count())
        .select_from(alias)
        .where(
            not_(source_wide(c)),
            not_(source_wide(other)),
            other.topic.is_not(None),
            other.topic != "",
            func.lower(other.topic) == func.lower(c.topic),
            other.status != _RESOLVED,
            other.id != c.id,
        )
        .scalar_subquery()
    )


def _on_hosts_count() -> Any:
    """How many unresolved log issues of other sources have the row's title, leaving out those
    their topic's fold holds."""
    c = issues.c
    alias = issues.alias("same_title")
    other = alias.c
    return (
        select(func.count())
        .select_from(alias)
        .where(
            other.title == c.title,
            other.source_id != c.source_id,
            other.kind == "log",
            other.status != _RESOLVED,
            not_(shares_topic(alias)),
        )
        .scalar_subquery()
    )


def topic_fold_key(topic_key: str) -> str:
    """The fold of the hub's issues with one topic, `topic:<topic in lower case>`."""
    return f"{_TOPIC_PREFIX}{topic_key}"


def hosts_fold_key(title: str) -> str:
    """The fold of one log pattern seen on several hosts, `hosts:<title>`."""
    return f"{HOSTS_PREFIX}{title}"


def _lead_event() -> Any:
    """The event that speaks for the issue's window: the first host-wide one, else the first."""
    e = maintenance_events.c
    return (
        select(e.id)
        .where(e.window_id == issues.c.maintenance_id)
        .order_by(case((e.kind.in_(HOST_WIDE), 0), else_=1), e.at_ms, e.id)
        .limit(1)
        .scalar_subquery()
    )


def _row_query(now_ms: int | None = None) -> Any:
    c = issues.c
    lead = maintenance_events.alias("lead")
    lead_source = sources.alias("lead_source")
    own = (
        []
        if now_ms is None
        else [case((c.status == _RESOLVED, None), else_=bucket_case(now_ms)).label("own_bucket")]
    )
    return (
        select(
            *own,
            c.id,
            c.title,
            c.kind,
            c.status,
            c.hard_rule,
            c.level,
            c.count.label("occurrences"),
            c.first_seen_ms,
            c.last_seen_ms,
            c.source_id,
            sources.c.name.label("source_name"),
            c.stream_id,
            streams.c.name.label("stream_name"),
            c.muted_until_ms,
            c.pin,
            c.flapping,
            c.baseline,
            c.severity,
            streams.c.pin.label("stream_pin"),
            streams.c.pin_origin.label("stream_pin_origin"),
            c.baseline_per_hour,
            _alert_sent_ms().label("alert_sent_ms"),
            c.key,
            func.json_extract(c.verdict, "$.summary").label("summary"),
            func.json_extract(c.verdict, "$.action").label("action_raw"),
            func.json_extract(c.verdict, "$.action_reason").label("action_reason_raw"),
            c.topic,
            # SQLite's lower, so that the key matches the folds counted in SQL.
            func.lower(c.topic).label("topic_key"),
            _related_count().label("related"),
            shares_topic(issues).label("shares_topic"),
            _on_hosts_count().label("on_hosts"),
            c.maintenance_id,
            lead.c.kind.label("lead_kind"),
            lead.c.detail.label("lead_detail"),
            lead_source.c.name.label("lead_host"),
        )
        .join(sources, sources.c.id == c.source_id)
        .outerjoin(streams, streams.c.id == c.stream_id)
        .outerjoin(lead, lead.c.id == _lead_event())
        .outerjoin(lead_source, lead_source.c.id == lead.c.source_id)
    )


def _issue_row(row: Any, now_ms: int) -> IssueRow:
    until = row.muted_until_ms
    action = _row_action(row, is_muted(until, now_ms))
    return IssueRow(
        id=row.id,
        title=row.title,
        kind=row.kind,
        status=row.status,
        hard_rule=row.hard_rule,
        level=row.level,
        count=row.occurrences,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        source=Ref(row.source_id, row.source_name),
        stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
        muted_until_ms=None if until is not None and until >= MUTED_FOREVER else until,
        muted=is_muted(until, now_ms),
        pin=row.pin,
        flapping=row.flapping,
        baseline=row.baseline,
        severity=row.severity,
        stream_pin=row.stream_pin,
        stream_pin_origin=row.stream_pin_origin,
        alert_sent_ms=row.alert_sent_ms,
        summary=_summary_line(row.summary),
        fold=_fold_of(row),
        topic=row.topic,
        related=row.related,
        bucket=getattr(row, "own_bucket", None),
        action=action,
        action_reason=None if action is None else _reason_line(row.action_reason_raw),
        baseline_per_hour=row.baseline_per_hour,
        maintenance=_maintenance_of(row),
    )


def _maintenance_of(row: Any) -> dict[str, Any] | None:
    if row.maintenance_id is None or row.lead_kind is None:
        return None
    detail = {k: v for k, v in (row.lead_detail or {}).items() if isinstance(v, str)}
    return {"id": row.maintenance_id, "words": event_phrase(row.lead_kind, detail, row.lead_host)}


def _row_action(row: Any, muted: bool) -> str | None:
    try:
        action = None if row.action_raw is None else Action(row.action_raw)
    except ValueError:
        return None
    shown = fits(
        action,
        kind=row.kind,
        stream_id=row.stream_id,
        status=row.status,
        muted=muted,
        hard_rule=bool(row.hard_rule),
    )
    return str(action) if shown and action is not None else None


async def _with_activity(
    conn: AsyncConnection, rows: list[IssueRow], now_ms: int, hours: int = HOURS
) -> list[IssueRow]:
    ids = [row.id for row in rows]
    counts = await row_hours(conn, ids, now_ms, hours)
    present = await row_presence(conn, ids, now_ms, hours)
    told = await story_refs(conn, ids, now_ms=now_ms)
    return [
        dataclasses.replace(
            row,
            last_day=counts[row.id],
            present=present.get(row.id),
            story=dataclasses.asdict(told[row.id]) if row.id in told else None,
        )
        for row in rows
    ]


def _fold_of(row: Any) -> str | None:
    """A check's fold first; else, for an issue with others of its topic, the topic's; else, for
    a log pattern other hosts also have, theirs together."""
    checked = fold_key(
        source_id=row.source_id,
        stream_id=row.stream_id,
        kind=row.kind,
        key=row.key,
        status=row.status,
    )
    # A topic's or a pattern's set forms among the activity groups only, as the folds do.
    if checked is not None or getattr(row, "own_bucket", None) not in ACTIVITY:
        return checked
    # Never an observation of the source as a whole, which the checks' folds keep to themselves.
    if row.shares_topic:
        return topic_fold_key(row.topic_key)
    if row.kind == "log" and row.on_hosts > 0:
        return hosts_fold_key(row.title)
    return None


# An issue's type: an observation, or a log pattern by its level.
TYPES = ("observation", "critical", "error", "warning", "info", "debug", "other")
_TYPE_LEVELS = {"critical": 50, "error": 40, "warning": 30, "info": 20, "debug": 10}


def _type_of() -> Any:
    c = issues.c
    return case(
        (c.kind == "observation", "observation"),
        *((c.level == level, name) for name, level in _TYPE_LEVELS.items()),
        else_="other",
    )


def _list_filters(
    *,
    status: str,
    source_id: int | None,
    stream_id: int | None,
    q: str | None,
    min_level: int | None,
    kind: str | None,
    severity: str | None,
    topic: str | None = None,
    title: str | None = None,
    maintenance: int | None = None,
    seen_since: int | None = None,
) -> list[Any]:
    c = issues.c
    found: list[Any] = []
    if seen_since is not None:
        found.append(c.last_seen_ms >= seen_since)
    if maintenance is not None:
        found.append(c.maintenance_id == maintenance)
    if topic is not None:
        found.append(func.lower(c.topic) == func.lower(topic))
    if title is not None:
        found.append(c.title == title)
    if status == "open":
        found.append(c.status != _RESOLVED)
    elif status == "resolved":
        found.append(c.status == _RESOLVED)
    if source_id is not None:
        found.append(c.source_id == source_id)
    if stream_id is not None:
        found.append(c.stream_id == stream_id)
    if q is not None:
        # The text is the owner's, so its wildcards are escaped and it is matched as typed.
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        found.append(
            or_(
                c.title.ilike(f"%{escaped}%", escape="\\"),
                c.topic.ilike(f"%{escaped}%", escape="\\"),
            )
        )
    if min_level is not None:
        # The level is a log pattern's; an observation has none and is never filtered out by it.
        found.append(or_(c.level >= min_level, c.kind == "observation"))
    if kind is not None:
        found.append(c.kind == kind)
    if severity is not None:
        found.append(c.severity == severity)
    return found


async def _folds(
    conn: AsyncConnection, filters: list[Any], now_ms: int, active: list[int] | None = None
) -> list[Fold]:
    """The folds under `filters`; with `active`, the ids of those still happening, can wait or
    have stopped, when the caller already knows them."""
    c = issues.c
    rows = await conn.execute(
        select(c.source_id, c.stream_id, c.kind, c.key, c.status)
        .where(
            *filters,
            c.stream_id.is_(None),
            c.kind == "observation",
            c.status != _RESOLVED,
            c.key.startswith("obs:"),
        )
        .order_by(c.id.desc())
        .limit(MAX_FOLD_SCAN)
    )
    counts: dict[str, int] = {}
    for row in rows:
        key = fold_key(
            source_id=row.source_id,
            stream_id=row.stream_id,
            kind=row.kind,
            key=row.key,
            status=row.status,
        )
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    folds = [Fold(key, fold_label(key, n), n, 1) for key, n in counts.items() if n >= FOLD_AT]
    # A need stands alone and a set-aside issue never rises, so a topic or a pattern folds only
    # among what is still happening, can wait or has stopped.
    joined = issues.join(sources, sources.c.id == c.source_id).outerjoin(
        streams, streams.c.id == c.stream_id
    )
    in_activity = (
        c.id.in_(select(c.id).select_from(joined).where(bucket_case(now_ms).in_(ACTIVITY)))
        if active is None
        else c.id.in_(active)
    )
    among = [*filters, in_activity]
    return folds + await _topic_folds(conn, among) + await _hosts_folds(conn, among)


# The most ids of one group a statement names to count its folds, well under SQLite's limit on a
# statement's terms. A larger group is counted by placing every issue again, as before.
_ID_LIST_MAX = 2_000


async def _group_folds(
    conn: AsyncConnection,
    filters: list[Any],
    now_ms: int,
    placed: Any,
    bucket: str,
    whole: list[Any] | None,
) -> list[Fold]:
    """The folds of one group, counted among its members: the rows read when they are the whole
    group (`whole`), else its ids read once. Each fold query placed every open issue again to
    find them, which was most of what a group's read cost, and an empty group has no folds."""
    c = issues.c
    if whole is not None:
        members = [(row.id, row.own_bucket) for row in whole]
    else:
        members = [
            (row.id, row.bucket)
            for row in await conn.execute(
                select(placed.c.id, placed.c.bucket)
                .where(placed.c.placed == bucket)
                .limit(_ID_LIST_MAX + 1)
            )
        ]
    if not members:
        return []
    if len(members) > _ID_LIST_MAX:
        in_bucket = c.id.in_(select(placed.c.id).where(placed.c.placed == bucket))
        return await _folds(conn, [*filters, in_bucket], now_ms)
    ids = [issue_id for issue_id, _ in members]
    active = [issue_id for issue_id, own in members if own in ACTIVITY]
    return await _folds(conn, [*filters, c.id.in_(ids)], now_ms, active=active)


async def _topic_folds(conn: AsyncConnection, filters: list[Any]) -> list[Fold]:
    """The issues of one topic on any source, two or more under the filters and not resolved. An
    issue a check's fold holds stays in that one."""
    c = issues.c
    topic_key = func.lower(c.topic)
    rows = await conn.execute(
        select(
            topic_key.label("topic_key"),
            func.min(c.topic),
            func.count(),
            func.count(func.distinct(c.source_id)),
        )
        .where(
            *filters,
            c.status != _RESOLVED,
            c.topic.is_not(None),
            c.topic != "",
            not_(source_wide(c)),
        )
        .group_by(topic_key)
        .having(func.count() >= 2)
        .order_by(func.max(c.id).desc())
        .limit(MAX_FOLD_SCAN)
    )
    return [Fold(topic_fold_key(key), label, n, sources) for key, label, n, sources in rows]


async def _hosts_folds(conn: AsyncConnection, filters: list[Any]) -> list[Fold]:
    """Each log pattern on two or more sources under the filters and not resolved, leaving out
    the issues their topic's fold holds."""
    c = issues.c
    # Exactly the rows whose key is the fold's: under the filters they carry it whenever they
    # span two sources, since each then has another source's issue of its title.
    under = (
        select(c.id, c.source_id, c.title)
        .where(*filters, c.status != _RESOLVED, c.kind == "log", not_(shares_topic(issues)))
        .subquery("under")
    )
    rows = await conn.execute(
        select(under.c.title, func.count(), func.count(func.distinct(under.c.source_id)))
        .group_by(under.c.title)
        .having(func.count(func.distinct(under.c.source_id)) >= 2)
        .order_by(func.max(under.c.id).desc())
        .limit(MAX_FOLD_SCAN)
    )
    return [Fold(hosts_fold_key(title), title, n, sources) for title, n, sources in rows]


@dataclass(frozen=True)
class _Scope:
    """What of the hub a list's counts of needs that are not issues may cover: a host or a stream
    when filtered to one, and none of them under a filter that only issues can match."""

    source_id: int | None = None
    stream_id: int | None = None
    issues_only: bool = False

    def takes(self, need: Need) -> bool:
        if self.issues_only:
            return False
        if self.source_id is not None and need.source.id != self.source_id:
            return False
        stream_id = None if need.stream is None else need.stream.id
        return self.stream_id is None or stream_id == self.stream_id


async def _down_without_issue(conn: AsyncConnection, all_needs: _AllNeeds, scope: _Scope) -> int:
    """The unreachable hosts the dashboard counts that have no open `obs:unreachable` issue yet,
    which is raised only once a host has been out of reach for a while."""
    down = {n.source.id for n in all_needs.first if n.reason == "unreachable" and scope.takes(n)}
    if not down:
        return 0
    c = issues.c
    raised = set(
        await conn.scalars(
            select(c.source_id).where(
                c.source_id.in_(down),
                c.kind == "observation",
                c.key == UNREACHABLE_KEY,
                c.stream_id.is_(None),
                c.status != _RESOLVED,
            )
        )
    )
    return len(down - raised)


_MUTE_ACTIONS = (Action.MUTE_HOUR, Action.MUTE_DAY, Action.MUTE_WEEK)


def _suggested(now_ms: int) -> ColumnElement[bool]:
    """The SQL twin of `fits` over the issues table, for an action the verdict names; a value that
    is not an `Action` is never suggested, as `_row_action` reads it."""
    c = issues.c
    action = func.json_extract(c.verdict, "$.action")
    named = [a.value for a in Action if a is not Action.NONE]
    return and_(
        action.in_(named),
        or_(
            action != Action.IGNORE_PATTERN.value,
            and_(c.kind == "log", c.stream_id.is_not(None), c.status != _RESOLVED),
        ),
        or_(action != Action.RESOLVE.value, c.status != _RESOLVED),
        or_(
            action.not_in([Action.IGNORE_PATTERN.value, Action.PIN_IGNORE.value]),
            c.hard_rule.is_(False),
        ),
        or_(
            action.not_in([a.value for a in _MUTE_ACTIONS]),
            c.muted_until_ms.is_(None),
            c.muted_until_ms <= now_ms,
        ),
    )


# What counts as news about an issue that is already a need.
_NEWS_EVENTS = ("escalated", "returned", "alert_sent")
_SINCE = ("needs", "new", "stopped")


@dataclass(frozen=True)
class _PlacedCounts:
    buckets: dict[str, int]
    suggestions: int
    since: dict[str, int] | None


async def _placed_counts(
    conn: AsyncConnection, filters: list[Any], now_ms: int, since_ms: int | None
) -> _PlacedCounts:
    """The open issues under `filters` counted by the group they are shown under, with each count
    the page draws from that placement, in one statement: the placement's windows are what cost,
    and a statement for each count worked them out again each time.

    `suggestions` are those shown outside Set aside whose assessment suggests something the page
    can do. With `since_ms`, what changed
    since then, each issue in the first that fits: a need that is new or got worse, came back or
    alerted since; a new issue not set aside; an issue that crossed into Stopped since."""
    c = issues.c
    placed = placed_subquery(filters, now_ms)
    shown = placed.c.placed

    def counting(*when: Any) -> Any:
        return func.sum(case((and_(*when), 1), else_=0))

    columns = [
        shown,
        func.count(),
        counting(shown != "aside", _suggested(now_ms)),
    ]
    if since_ms is not None:
        news = (
            select(1)
            .where(
                issue_events.c.issue_id == c.id,
                issue_events.c.type.in_(_NEWS_EVENTS),
                issue_events.c.at_ms > since_ms,
            )
            .exists()
        )
        kind = case(
            (and_(shown == "needs", or_(c.first_seen_ms > since_ms, news)), "needs"),
            (and_(shown != "aside", c.first_seen_ms > since_ms), "new"),
            (and_(shown == "stopped", c.last_seen_ms + STOPPED_MS > since_ms), "stopped"),
            else_=None,
        )
        columns += [counting(kind == name) for name in _SINCE]
    rows = await conn.execute(
        select(*columns).select_from(issues.join(placed, placed.c.id == c.id)).group_by(shown)
    )
    counted = dict.fromkeys(BUCKETS, 0)
    suggestions = 0
    since = None if since_ms is None else dict.fromkeys(_SINCE, 0)
    for row in rows:
        counted[row[0]] = row[1]
        suggestions += row[2]
        if since is not None:
            for n, name in enumerate(_SINCE):
                since[name] += row[3 + n]
    return _PlacedCounts(counted, suggestions, since)


async def _ignore_suggestions(conn: AsyncConnection) -> int:
    s = suggestion_rows.c
    found = await conn.scalar(
        select(func.count()).where(s.kind == IGNORE_TOPIC, s.status == SuggestionStatus.OPEN)
    )
    return int(found or 0)


async def _type_counts(conn: AsyncConnection, filters: list[Any]) -> dict[str, int]:
    counted = dict.fromkeys(TYPES, 0)
    kind = _type_of()
    for name, n in await conn.execute(
        select(kind, func.count()).select_from(issues).where(*filters).group_by(kind)
    ):
        counted[name] = n
    return counted


async def _totals(
    conn: AsyncConnection,
    now_ms: int,
    filters: list[Any],
    scope: _Scope,
    type_free: list[Any] | None = None,
    since: int | None = None,
) -> Totals:
    c = issues.c
    open_, hosts = (
        await conn.execute(
            select(func.count(), func.count(func.distinct(c.source_id))).where(
                c.status != _RESOLVED
            )
        )
    ).one()
    joined = issues.join(sources, sources.c.id == c.source_id).outerjoin(
        streams, streams.c.id == c.stream_id
    )
    can_wait = (
        await conn.execute(select(func.count()).select_from(joined).where(*can_wait_filter(now_ms)))
    ).scalar_one()
    all_needs = await _all_needs(conn, await _sources(conn), now_ms)
    placed = await _placed_counts(conn, filters, now_ms, since)
    return Totals(
        open=open_,
        hosts=hosts,
        needs=all_needs.total,
        can_wait=can_wait,
        unread=sum(1 for n in all_needs.unread if scope.takes(n)),
        down=await _down_without_issue(conn, all_needs, scope),
        buckets=placed.buckets,
        ignore_suggestions=await _ignore_suggestions(conn),
        suggestions=placed.suggestions,
        types=await _type_counts(conn, filters if type_free is None else type_free),
        since=placed.since,
    )


async def list_issues(
    conn: AsyncConnection,
    *,
    now_ms: int,
    status: str = "open",
    source_id: int | None = None,
    stream_id: int | None = None,
    q: str | None = None,
    min_level: int | None = None,
    kind: str | None = None,
    severity: str | None = None,
    topic: str | None = None,
    title: str | None = None,
    type_: str | None = None,
    limit: int = 50,
    before_id: int | None = None,
    bucket: str | None = None,
    after: str | None = None,
    suggested: bool = False,
    since: int | None = None,
    maintenance: int | None = None,
    seen_since: int | None = None,
    with_totals: bool = True,
    with_detail: bool = True,
) -> IssuePage:
    """A page of the list; with `bucket`, a page of one group of open issues in that group's
    order, continued from `after`, a cursor an earlier page gave (ValueError for any other), and,
    with `suggested`, only the rows whose assessment suggests something the page can do. With
    `since`, the totals also say what changed since then; with `seen_since`, only the issues
    seen at or after it are listed and counted. With `maintenance`, the issues that
    window linked, open and resolved, whatever `status` and `bucket` ask for. Without
    `with_totals`, no totals, which are the same for every group of one page. Without
    `with_detail`, the rows alone: no folds, no hours and no stories."""
    c = issues.c
    if maintenance is not None:
        status, bucket, after, suggested = "all", None, None, False
    type_free = _list_filters(
        status=status,
        source_id=source_id,
        stream_id=stream_id,
        q=q,
        min_level=min_level,
        kind=kind,
        severity=severity,
        topic=topic,
        title=title,
        maintenance=maintenance,
        seen_since=seen_since,
    )
    # The type's own counts are taken without it, so that each chip says what it would show.
    filters = [*type_free, *([] if type_ is None else [_type_of() == type_])]
    limit = max(1, min(limit, MAX_LIST))
    scope = _Scope(
        source_id=source_id,
        stream_id=stream_id,
        issues_only=any(
            f is not None
            for f in (q, min_level, kind, severity, topic, title, type_, maintenance, seen_since)
        ),
    )
    totals = await _totals(conn, now_ms, filters, scope, type_free, since) if with_totals else None
    if bucket is not None:
        return await _bucket_page(conn, filters, now_ms, bucket, after, limit, totals, suggested)
    query = _row_query(now_ms).where(*filters)
    if before_id is not None:
        query = query.where(c.id < before_id)
    rows = list(await conn.execute(query.order_by(c.id.desc()).limit(limit + 1)))
    page = [_issue_row(row, now_ms) for row in rows[:limit]]
    next_id = page[-1].id if len(rows) > limit else None
    if not with_detail:
        return IssuePage(page, next_id, [], totals)
    folds = await _folds(conn, filters, now_ms)
    return IssuePage(
        _in_listed_folds(await _with_activity(conn, page, now_ms), folds), next_id, folds, totals
    )


async def count_issues(
    conn: AsyncConnection,
    *,
    status: str = "open",
    source_id: int | None = None,
    stream_id: int | None = None,
    kind: str | None = None,
    severity: str | None = None,
    seen_since: int | None = None,
    before_id: int | None = None,
) -> int:
    """How many issues `list_issues` would list under the same filters, over every page from the
    one before `before_id`."""
    filters = _list_filters(
        status=status,
        source_id=source_id,
        stream_id=stream_id,
        q=None,
        min_level=None,
        kind=kind,
        severity=severity,
        seen_since=seen_since,
    )
    if before_id is not None:
        filters.append(issues.c.id < before_id)
    return int(
        (await conn.execute(select(func.count()).select_from(issues).where(*filters))).scalar_one()
    )


def _in_listed_folds(rows: list[IssueRow], folds: list[Fold]) -> list[IssueRow]:
    """A row's topic or pattern key counts its relatives across the whole hub, while the folds
    count those under the page's filters, so such a key no fold here bears is dropped rather than
    named. A check's key is the row's own and stays."""
    listed = {fold.key for fold in folds}

    def unlisted(key: str | None) -> bool:
        return key is not None and key.startswith(("topic:", "hosts:")) and key not in listed

    return [dataclasses.replace(row, fold=None) if unlisted(row.fold) else row for row in rows]


async def _bucket_page(
    conn: AsyncConnection,
    filters: list[Any],
    now_ms: int,
    bucket: str,
    after: str | None,
    limit: int,
    totals: Totals | None,
    suggested: bool,
) -> IssuePage:
    c = issues.c
    placed = placed_subquery(filters, now_ms)
    key = order_key(placed, bucket)
    query = (
        _row_query(now_ms)
        .add_columns(*(k.label(f"k{n}") for n, k in enumerate(key)))
        .join(placed, placed.c.id == c.id)
        .where(placed.c.placed == bucket)
    )
    if suggested:
        # After placement, so that a row stays in the group the page shows it in.
        query = query.where(_suggested(now_ms))
    if after is not None:
        query = query.where(tuple_(*key) > tuple_(*decode_cursor(after, bucket)))
    rows = list(await conn.execute(query.order_by(*key).limit(limit + 1)))
    page = [_issue_row(row, now_ms) for row in rows[:limit]]
    last = rows[limit - 1] if len(rows) > limit else None
    # The rows are the whole group only on its first page, with nothing past it, and unnarrowed.
    whole = rows if after is None and last is None and not suggested else None
    folds = await _group_folds(conn, filters, now_ms, placed, bucket, whole)
    return IssuePage(
        _in_listed_folds(await _with_activity(conn, page, now_ms), folds),
        None,
        folds,
        totals,
        None if last is None else encode_cursor([last._mapping[f"k{n}"] for n in range(len(key))]),
    )


# The table's columns, and how it may group its rows.
TABLE_SORTS = ("issue", "host", "svc", "state", "began", "last", "seen")
TABLE_GROUPS = ("none", "todo", "host")
# The groups by what to do in their order, as the table names a resolved issue's.
_TODO_ORDER = {"needs": 0, "live": 1, "wait": 2, "stopped": 3, "aside": 4}
_RESOLVED_GROUP = "resolved"


@dataclass(frozen=True)
class TableGroup:
    key: str
    count: int


@dataclass(frozen=True)
class TablePage:
    issues: list[IssueRow]
    # How many rows match, over every page.
    total: int
    # Each group's count over every page, in the table's order; none when not grouped.
    groups: list[TableGroup]


async def table_page(
    conn: AsyncConnection,
    *,
    now_ms: int,
    status: str = "open",
    source_id: int | None = None,
    stream_id: int | None = None,
    q: str | None = None,
    min_level: int | None = None,
    kind: str | None = None,
    severity: str | None = None,
    topic: str | None = None,
    title: str | None = None,
    type_: str | None = None,
    maintenance: int | None = None,
    sort: str = "state",
    descending: bool = False,
    group: str = "none",
    offset: int = 0,
    limit: int = 50,
) -> TablePage:
    """A page of the table, sorted and grouped over every row that matches, so that a sort or a
    group's count is true of them all and not only of a page. It holds what the table showed:
    the open issues outside Set aside, when they are grouped by what to do, else the whole list
    under the filters. Ordered as the table did: the group, then the column, then the id."""
    c = issues.c
    if maintenance is not None:
        status = "all"
    filters = [
        *_list_filters(
            status=status,
            source_id=source_id,
            stream_id=stream_id,
            q=q,
            min_level=min_level,
            kind=kind,
            severity=severity,
            topic=topic,
            title=title,
            maintenance=maintenance,
        ),
        *([] if type_ is None else [_type_of() == type_]),
    ]
    query = _row_query(now_ms).where(*filters)
    if status == "open" and maintenance is None:
        placed = placed_subquery(filters, now_ms)
        query = query.where(c.id.in_(select(placed.c.id).where(placed.c.placed != "aside")))
    t = query.subquery("t")
    todo = case(_TODO_ORDER, value=t.c.own_bucket, else_=len(_TODO_ORDER))
    host = func.lower(t.c.source_name)
    named = case((and_(t.c.topic.is_not(None), t.c.topic != ""), t.c.topic), else_=t.c.title)
    # Each column's keys, with whether each runs upward when the column is sorted upward.
    columns: dict[str, list[tuple[Any, bool]]] = {
        # What to do first, and within it the newest first.
        "state": [(todo, True), (t.c.first_seen_ms, False)],
        "issue": [(func.lower(named), True)],
        "host": [(host, True)],
        "svc": [(func.lower(func.coalesce(t.c.stream_name, "")), True)],
        "began": [(t.c.first_seen_ms, True)],
        "last": [(t.c.last_seen_ms, True)],
        "seen": [(t.c.occurrences, True)],
    }
    keys = [*columns[sort], (t.c.id, True)]
    order = [k if up != descending else k.desc() for k, up in keys]
    if group == "todo":
        order = [todo, *order]
    elif group == "host":
        order = [host, t.c.source_name, *order]
    found = list(await conn.execute(select(t).order_by(*order).offset(offset).limit(limit)))
    total = int(await conn.scalar(select(func.count()).select_from(t)) or 0)
    groups: list[TableGroup] = []
    if group == "todo":
        named_group = func.coalesce(t.c.own_bucket, _RESOLVED_GROUP)
        groups = [
            TableGroup(key, n)
            for key, n in await conn.execute(
                select(named_group, func.count()).group_by(named_group).order_by(func.min(todo))
            )
        ]
    elif group == "host":
        groups = [
            TableGroup(key, n)
            for key, n in await conn.execute(
                select(t.c.source_name, func.count())
                .group_by(t.c.source_name)
                .order_by(func.lower(t.c.source_name), t.c.source_name)
            )
        ]
    rows = await _with_activity(conn, [_issue_row(row, now_ms) for row in found], now_ms)
    return TablePage(rows, total, groups)


@dataclass(frozen=True)
class Timeline:
    first_hour_ms: int
    # Each issue with when it was resolved, which a row does not carry. A row's `last_day` and
    # `present` hold the timeline's hours, however many.
    issues: list[tuple[IssueRow, int | None]]
    # How many more the timeline would draw than it holds.
    left_out: int = 0


async def read_timeline(conn: AsyncConnection, *, now_ms: int, hours: int = HOURS) -> Timeline:
    """The issues Today draws over the last `hours` clock hours: what needs the owner, what
    is still going on, and what the owner was alerted to in that time. What stopped by itself waits
    for the digest and what is set aside stays aside, so that a hub with hundreds of open issues
    still draws a timeline that can be read. What a maintenance window explained is drawn as the
    window's band, not issue by issue."""
    c = issues.c
    e = issue_events.c
    first = first_hour(now_ms, hours)
    alerted = (
        select(e.id).where(e.issue_id == c.id, e.type == "alert_sent", e.at_ms >= first).exists()
    )
    going = and_(c.status != _RESOLVED, bucket_case(now_ms).in_(("needs", "live")))
    drawn = (
        _row_query(now_ms)
        .add_columns(c.resolved_ms)
        .where(or_(going, and_(alerted, c.maintenance_id.is_(None))))
    )
    # On a busy hub the limit leaves out the oldest of what is only going on, never what needs
    # the owner or what is new.
    kept = drawn.order_by(
        case((bucket_case(now_ms) == "needs", 0), else_=1), c.first_seen_ms.desc(), c.id.desc()
    ).limit(MAX_LIST)
    rows = sorted(await conn.execute(kept), key=lambda row: (row.first_seen_ms, row.id))
    left_out = 0
    if len(rows) == MAX_LIST:
        total = await conn.scalar(select(func.count()).select_from(drawn.subquery()))
        left_out = int(total or 0) - MAX_LIST
    shown = await _with_activity(conn, [_issue_row(row, now_ms) for row in rows], now_ms, hours)
    return Timeline(
        first,
        [(row, found.resolved_ms) for row, found in zip(shown, rows, strict=True)],
        left_out,
    )


async def issue_rows(
    conn: AsyncConnection, issue_ids: Collection[int], *, now_ms: int
) -> dict[int, IssueRow]:
    """The rows of `issue_ids`, each as the list shows it, by id."""
    if not issue_ids:
        return {}
    found = await conn.execute(_row_query(now_ms).where(issues.c.id.in_(list(issue_ids))))
    rows = await _with_activity(conn, [_issue_row(row, now_ms) for row in found], now_ms)
    return {row.id: row for row in rows}


async def issue_row(conn: AsyncConnection, issue_id: int, *, now_ms: int) -> IssueRow | None:
    row = (await conn.execute(_row_query(now_ms).where(issues.c.id == issue_id))).first()
    if row is None:
        return None
    return (await _with_activity(conn, [_issue_row(row, now_ms)], now_ms))[0]


async def issue_detail(conn: AsyncConnection, issue_id: int, *, now_ms: int) -> IssueDetail | None:
    query = (
        _row_query(now_ms)
        .add_columns(
            issues.c.verdict,
            sources.c.first_read_ms,
            sources.c.kind.label("source_kind"),
            sources.c.network,
            streams.c.image,
            issues.c.key,
        )
        .where(issues.c.id == issue_id)
    )
    row = (await conn.execute(query)).first()
    if row is None:
        return None
    s = issue_samples.c
    samples = [
        Sample(*sample)
        for sample in await conn.execute(
            select(s.at_ms, s.slot, s.text)
            .where(s.issue_id == issue_id)
            .order_by(s.at_ms, s.id)
            .limit(MAX_SAMPLES)
        )
    ]
    logged = (
        await conn.execute(
            select(func.min(s.at_ms), func.max(s.at_ms)).where(s.issue_id == issue_id)
        )
    ).one()
    last_hour = now_ms - now_ms % _HOUR_MS
    first_hour = last_hour - (DETAIL_HOURS - 1) * _HOUR_MS
    counted = (await hour_counts(conn, [issue_id], first_hour, last_hour)).get(issue_id, {})
    hours = [
        HourCount(hour, counted.get(hour, 0)) for hour in range(first_hour, last_hour + 1, _HOUR_MS)
    ]
    e = issue_events.c
    newest = (e.at_ms.desc(), e.id.desc())
    found = [
        *await conn.execute(
            select(e.id, e.at_ms, e.type, e.detail)
            .where(e.issue_id == issue_id, e.type.not_in(ASSISTANT_EVENTS))
            .order_by(*newest)
            .limit(MAX_EVENTS)
        ),
        *await conn.execute(
            select(e.id, e.at_ms, e.type, e.detail)
            .where(e.issue_id == issue_id, e.type.in_(ASSISTANT_EVENTS))
            .order_by(*newest)
            .limit(MAX_ASSISTANT_EVENTS)
        ),
    ]
    events = [
        IssueEvent(row.at_ms, row.type, dict(row.detail))
        for row in sorted(found, key=lambda row: (row.at_ms, row.id), reverse=True)
    ]
    changes: list[StreamChange] = []
    if row.stream_id is not None:
        ch = stream_changes.c
        changes = [
            StreamChange(at_ms, kind, dict(detail))
            for at_ms, kind, detail in await conn.execute(
                select(ch.at_ms, ch.kind, ch.detail)
                .where(
                    ch.stream_id == row.stream_id,
                    ch.kind != "pinned",
                    ch.at_ms >= row.first_seen_ms - CHANGES_BEFORE_MS,
                )
                .order_by(ch.at_ms.desc(), ch.id.desc())
                .limit(MAX_CHANGES)
            )
        ]
    related: list[IssueRow] = []
    # The count is worked out by the same rule, so none means there is nothing to list.
    if row.topic and row.related:
        c = issues.c
        found_related = await conn.execute(
            _row_query(now_ms)
            .where(
                func.lower(c.topic) == func.lower(row.topic),
                not_(source_wide(c)),
                c.status != _RESOLVED,
                c.id != row.id,
            )
            .order_by(c.last_seen_ms.desc(), c.id.desc())
            .limit(MAX_RELATED)
        )
        related = [_issue_row(r, now_ms) for r in found_related]
    episodes = await _episodes(conn, issue_id, now_ms) if row.kind == "observation" else None
    return IssueDetail(
        issue=(await _with_activity(conn, [_issue_row(row, now_ms)], now_ms))[0],
        samples=samples,
        hours=hours,
        baseline_per_hour=row.baseline_per_hour,
        events=events,
        changes=changes,
        first_logged_ms=logged[0],
        last_logged_ms=logged[1],
        verdict=row.verdict,
        source_first_read_ms=row.first_read_ms,
        source_kind=row.source_kind,
        network=row.network,
        image=row.image,
        related=related,
        windows=await windows_for(conn, issue_id),
        linked=(await linked_changes(conn, [issue_id])).get(issue_id, []),
        spike=(await spikes_for(conn, [issue_id])).get(issue_id),
        episodes=episodes,
        episode_sentence=None
        if episodes is None
        else episode_sentence(
            row.key.removeprefix("obs:"), episodes["day"], "in the last 24 hours"
        ),
    )


async def _episodes(conn: AsyncConnection, issue_id: int, now_ms: int) -> dict[str, Episodes]:
    # An episode seen this very pass ends at now, which the period holds.
    end_ms = now_ms + 1
    return {
        name: (await spell_summaries(conn, [issue_id], end_ms - span, end_ms)).get(
            issue_id, Episodes()
        )
        for name, span in (("day", 24 * _HOUR_MS), ("week", 7 * 24 * _HOUR_MS))
    }


@dataclass(frozen=True)
class LogTarget:
    source_id: int
    container_id: str
    gone: bool
    # Whether the stream's source is turned on, and so being read at all.
    enabled: bool
    # Why the stream's logs are not read, or None when they are.
    no_logs: str | None
    source_kind: str
    # The stream's key, which its fingerprints are made with.
    stream_key: str = ""


async def log_target(conn: AsyncConnection, stream_id: int) -> LogTarget | None:
    """What the logs view needs to read a stream from its source, or None for no such stream."""
    c = streams.c
    row = (
        await conn.execute(
            select(
                c.source_id,
                c.key,
                c.container_id,
                c.gone,
                c.ignored,
                c.logs_available,
                c.log_driver,
                sources.c.enabled,
                sources.c.kind,
            )
            .join(sources, sources.c.id == c.source_id)
            .where(c.id == stream_id)
        )
    ).one_or_none()
    if row is None:
        return None
    return LogTarget(
        source_id=row.source_id,
        container_id=row.container_id,
        gone=row.gone,
        enabled=row.enabled,
        no_logs=no_logs_reason(
            ignored=row.ignored, logs_available=row.logs_available, log_driver=row.log_driver
        ),
        source_kind=row.kind,
        stream_key=row.key,
    )
