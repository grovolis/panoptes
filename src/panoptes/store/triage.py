"""Verdicts in the database: the issues waiting for one, settling them, writing what triage
decided, and keeping each issue's effective severity in step with the owner's pins."""

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Text, and_, case, cast, func, insert, literal, not_, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    alert_queue,
    issue_events,
    issue_hours,
    issue_samples,
    issues,
    settings,
    sources,
    streams,
    watches,
)
from panoptes.db.schema import stream_changes as stream_changes_table
from panoptes.pipeline.lifecycle import AWAITING_VERDICT, Status
from panoptes.pipeline.types import Level
from panoptes.store.buckets import source_wide
from panoptes.store.conversations import follow_merge, topic_key
from panoptes.store.maintenance import mark_alert_held
from panoptes.triage.actions import Action
from panoptes.triage.request import Change, Sample, TidyTopic
from panoptes.triage.severity import EVERY_RETURN, SWEPT, Severity

# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500
_UNSETTLED = (str(Status.NEW), str(Status.RETURNED))
_PENDING = tuple(str(status) for status in AWAITING_VERDICT)
# Far above what a small setup has waiting; the rest wait for a later pass.
MAX_PENDING = 10_000
# Panoptes's own bookkeeping, and the owner's choices, which say nothing about why something
# broke.
_UNTOLD_CHANGES = ("checkpoint_reset", "pinned")


@dataclass(frozen=True)
class PendingIssue:
    id: int
    source_id: int
    source_name: str
    # When the source's first read was, null while it has none.
    source_first_read_ms: int | None
    # None for an observation about the source as a whole.
    stream_id: int | None
    stream_name: str | None
    image: str | None
    stream_pin: str | None
    stream_pin_origin: str | None
    kind: str
    key: str
    title: str
    level: str | None
    hard_rule: bool
    status: Status
    flapping: bool
    baseline: bool
    first_seen_ms: int
    last_seen_ms: int
    count: int
    baseline_per_hour: float | None
    muted_until_ms: int | None
    pin: str | None
    # Occurrences in the hour the pass runs in.
    this_hour: int
    # When the current episode began, and when it last got worse.
    episode_started_ms: int
    escalated_ms: int | None


def _level(value: int | None) -> str | None:
    try:
        return None if value is None else Level(value).name.lower()
    except ValueError:
        return None


def _pending_select(hour_ms: int) -> Any:
    i = issues.c
    this_hour = (
        select(issue_hours.c.count)
        .where(issue_hours.c.issue_id == i.id, issue_hours.c.hour_ms == hour_ms)
        .scalar_subquery()
    )
    return (
        select(
            i.id,
            i.source_id,
            sources.c.name.label("source_name"),
            sources.c.first_read_ms,
            i.stream_id,
            streams.c.name.label("stream_name"),
            streams.c.image,
            streams.c.pin.label("stream_pin"),
            streams.c.pin_origin.label("stream_pin_origin"),
            i.kind,
            i.key,
            i.title,
            i.level,
            i.hard_rule,
            i.status,
            i.flapping,
            i.baseline,
            i.first_seen_ms,
            i.last_seen_ms,
            i.count.label("occurrences"),
            i.baseline_per_hour,
            i.muted_until_ms,
            i.pin,
            func.coalesce(this_hour, 0).label("this_hour"),
            i.episode_started_ms,
            i.escalated_ms,
        )
        .join(sources, sources.c.id == i.source_id)
        .outerjoin(streams, streams.c.id == i.stream_id)
    )


def _pending(row: Any) -> PendingIssue:
    return PendingIssue(
        id=row.id,
        source_id=row.source_id,
        source_name=row.source_name,
        source_first_read_ms=row.first_read_ms,
        stream_id=row.stream_id,
        stream_name=row.stream_name,
        image=row.image,
        stream_pin=row.stream_pin,
        stream_pin_origin=row.stream_pin_origin,
        kind=row.kind,
        key=row.key,
        title=row.title,
        level=_level(row.level),
        hard_rule=row.hard_rule,
        status=Status(row.status),
        flapping=row.flapping,
        baseline=row.baseline,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        count=row.occurrences,
        baseline_per_hour=row.baseline_per_hour,
        muted_until_ms=row.muted_until_ms,
        pin=row.pin,
        this_hour=row.this_hour,
        episode_started_ms=row.episode_started_ms,
        escalated_ms=row.escalated_ms,
    )


async def pending_issues(conn: AsyncConnection, hour_ms: int) -> list[PendingIssue]:
    """The issues waiting for a verdict (new, returned, worse and untriaged), hard rules first and
    then the oldest, at most `MAX_PENDING`, with what triage needs to decide about them."""
    i = issues.c
    rows = await conn.execute(
        _pending_select(hour_ms)
        .where(i.status.in_(_PENDING))
        .order_by(i.hard_rule.desc(), i.first_seen_ms, i.id)
        .limit(MAX_PENDING)
    )
    return [_pending(row) for row in rows]


# The topics a request names, newest first: enough to reuse, few enough to read.
MAX_TOPICS = 60


async def open_topics(conn: AsyncConnection, limit: int | None = MAX_TOPICS) -> list[str]:
    """The hub's topics among its issues not resolved, newest first, each once whatever its case,
    at most `limit` (None for all of them). An observation of a source as a whole joins no topic,
    so its topics are left out."""
    i = issues.c
    newest = func.max(i.last_seen_ms)
    query = (
        select(func.min(i.topic))
        .where(
            i.status != str(Status.RESOLVED),
            i.topic.is_not(None),
            i.topic != "",
            not_(source_wide(i)),
        )
        .group_by(func.lower(i.topic))
        .order_by(newest.desc(), func.lower(i.topic))
    )
    rows = await conn.execute(query if limit is None else query.limit(limit))
    return list(rows.scalars())


async def tidy_examples(conn: AsyncConnection, topics: Sequence[str]) -> list[TidyTopic]:
    """Each topic with the title of its most recently seen issue not resolved, in the order
    given; a topic no such issue holds, other than an observation of a source as a whole, is
    left out."""
    if not topics:
        return []
    i = issues.c
    newest = (
        func.row_number()
        .over(partition_by=func.lower(i.topic), order_by=(i.last_seen_ms.desc(), i.id.desc()))
        .label("newest")
    )
    ranked = (
        select(i.topic, i.title, newest)
        .where(
            func.lower(i.topic).in_([func.lower(literal(topic)) for topic in topics]),
            i.status != str(Status.RESOLVED),
            not_(source_wide(i)),
        )
        .subquery()
    )
    rows = await conn.execute(select(ranked.c.topic, ranked.c.title).where(ranked.c.newest == 1))
    titles: dict[str, str] = {}
    for row in rows:
        titles.setdefault(row.topic.lower(), row.title)
    return [TidyTopic(topic, titles[topic.lower()]) for topic in topics if topic.lower() in titles]


async def merge_topics(conn: AsyncConnection, merges: Mapping[str, str]) -> int:
    """Give every issue holding each topic, in any case, on any source and in any status, the
    topic it was merged into; how many issues changed. Resolved ones too, so that one coming
    back keeps the merged topic. An observation of a source as a whole keeps its own. A watch on a
    merged topic follows it, and what it now matches is judged again under it."""
    i = issues.c
    changed = 0
    followed: set[str] = set()
    for source, target in merges.items():
        result = await conn.execute(
            update(issues)
            .where(func.lower(i.topic) == func.lower(source), not_(source_wide(i)))
            .values(topic=topic_text(target))
        )
        changed += result.rowcount
        await follow_merge(
            conn, await topic_key(conn, source), await topic_key(conn, topic_text(target))
        )
        moved = await conn.execute(
            update(watches)
            .where(func.lower(watches.c.topic) == func.lower(source))
            .values(topic=topic_text(target))
        )
        if moved.rowcount:
            followed.add(topic_text(target).lower())
    if followed:
        await refresh_severity(
            conn,
            (
                await conn.execute(
                    select(i.id).where(
                        func.lower(i.topic).in_(followed), i.status != str(Status.RESOLVED)
                    )
                )
            )
            .scalars()
            .all(),
        )
    return changed


# Whether the first tidy-up after the upgrade, which treats every open topic as new, is done.
TIDY_FIRST = "topics.tidy_first"


@dataclass(frozen=True)
class TidyFirst:
    done: bool = False
    attempts: int = 0


async def read_tidy_first(conn: AsyncConnection) -> TidyFirst:
    """Not done, with no attempt, when the row is absent or not one Panoptes wrote."""
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == TIDY_FIRST))
    ).scalar()
    try:
        value = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return TidyFirst()
    if not isinstance(value, dict):
        return TidyFirst()
    done, attempts = value.get("done"), value.get("attempts")
    if not isinstance(done, bool) or type(attempts) is not int or attempts < 0:
        return TidyFirst()
    return TidyFirst(done, attempts)


async def source_names(conn: AsyncConnection) -> list[str]:
    """Every source's name, which Strict hides in a topic another source's model may have
    written it into."""
    rows = await conn.execute(select(sources.c.name).order_by(sources.c.id))
    return [name for name in rows.scalars() if name]


async def stream_names(conn: AsyncConnection) -> list[str]:
    """Every stream's name, once each, gone streams' too, since an old issue may still name one:
    any left out would be shown under Strict."""
    rows = await conn.execute(select(streams.c.name).distinct().order_by(streams.c.name))
    return [name for name in rows.scalars() if name]


async def topic_less_issues(
    conn: AsyncConnection, hour_ms: int, now_ms: int, limit: int
) -> list[PendingIssue]:
    """Open issues a model assessed before topics were asked for, the most recently seen first,
    at most `limit`. One the owner pinned to ignore, on its own or through its stream, or muted is
    never sent, as a pass sends neither."""
    i = issues.c
    rows = await conn.execute(
        _pending_select(hour_ms)
        .where(
            i.status == str(Status.OPEN),
            i.topic.is_(None),
            func.json_extract(i.verdict, "$.by") == "model",
            func.coalesce(i.pin, streams.c.pin, "") != "ignore",
            or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
        )
        .order_by(i.last_seen_ms.desc(), i.id.desc())
        .limit(max(0, limit))
    )
    return [_pending(row) for row in rows]


async def retry_issues(
    conn: AsyncConnection, hour_ms: int, now_ms: int, limit: int
) -> list[PendingIssue]:
    """Open issues whose triage answer was unusable twice and that have not been sent again
    since, the most recently seen first, at most `limit`. The model was paid but never judged
    them; the owner's ignore and mute are kept as a pass keeps them."""
    i = issues.c
    rows = await conn.execute(
        _pending_select(hour_ms)
        .where(
            i.status == str(Status.OPEN),
            func.json_extract(i.verdict, "$.by") == "fallback",
            func.coalesce(func.json_extract(i.verdict, "$.retried"), 0) == 0,
            func.coalesce(i.pin, streams.c.pin, "") != "ignore",
            or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
        )
        .order_by(i.last_seen_ms.desc(), i.id.desc())
        .limit(max(0, limit))
    )
    return [_pending(row) for row in rows]


async def keep_topic(conn: AsyncConnection, issue_id: int, topic: str) -> bool:
    """Give an open issue with no topic yet the one named for it, leaving its verdict as it
    is; whether it was written. One changed meanwhile keeps what it has."""
    i = issues.c
    result = await conn.execute(
        update(issues)
        .where(i.id == issue_id, i.topic.is_(None), i.status == str(Status.OPEN))
        .values(topic=topic_text(topic))
    )
    return result.rowcount > 0


async def give_up_topics(conn: AsyncConnection, issue_ids: Collection[int]) -> None:
    """Mark issues whose topic could not be had as having none, so that they are not paid for
    again on every pass."""
    for chunk in _chunks(issue_ids):
        await conn.execute(
            update(issues).where(issues.c.id.in_(chunk), issues.c.topic.is_(None)).values(topic="")
        )


async def issue_for_triage(
    conn: AsyncConnection, issue_id: int, hour_ms: int
) -> PendingIssue | None:
    """One issue in any status, with what triage needs, for an assessment the owner asked for."""
    row = (await conn.execute(_pending_select(hour_ms).where(issues.c.id == issue_id))).first()
    return None if row is None else _pending(row)


async def recent_samples(
    conn: AsyncConnection, issue_ids: Collection[int], per_issue: int
) -> dict[int, list[Sample]]:
    """Each issue's newest `per_issue` samples, oldest first."""
    c = issue_samples.c
    found: dict[int, list[Sample]] = {}
    for chunk in _chunks(issue_ids):
        rows = await conn.execute(
            select(c.issue_id, c.at_ms, c.text, c.context)
            .where(c.issue_id.in_(chunk))
            .order_by(c.issue_id, c.at_ms.desc(), c.id.desc())
        )
        for row in rows:
            kept = found.setdefault(row.issue_id, [])
            if len(kept) < per_issue:
                context = row.context if isinstance(row.context, list) else []
                kept.append(Sample(row.at_ms, row.text, [str(line) for line in context]))
    return {issue_id: kept[::-1] for issue_id, kept in found.items()}


async def recent_changes(
    conn: AsyncConnection, stream_ids: Collection[int], per_stream: int
) -> dict[int, list[Change]]:
    """Each stream's newest `per_stream` changes, oldest first."""
    c = stream_changes_table.c
    found: dict[int, list[Change]] = {}
    for chunk in _chunks(stream_ids):
        rows = await conn.execute(
            select(c.stream_id, c.at_ms, c.kind, c.detail)
            .where(c.stream_id.in_(chunk), c.kind.not_in(_UNTOLD_CHANGES))
            .order_by(c.stream_id, c.at_ms.desc(), c.id.desc())
        )
        for row in rows:
            kept = found.setdefault(row.stream_id, [])
            if len(kept) < per_stream:
                detail = row.detail if isinstance(row.detail, dict) else {}
                kept.append(
                    Change(row.at_ms, row.kind, {str(k): str(v) for k, v in detail.items()})
                )
    return {stream_id: kept[::-1] for stream_id, kept in found.items()}


# Of a model's summary, what a verdict's event keeps.
SAID_CHARS = 200


@dataclass(frozen=True)
class Verdict:
    # The pins over `base` when triage decided; what is stored is the pins when it is written.
    severity: Severity
    model_severity: Severity | None
    summary: str
    cause: str
    next_step: str
    # `model`, `template`, `rule`, `owner` or `fallback`.
    by: str
    note: str | None
    model: str | None
    # The severity before any pin, kept so that a pin can change without another triage.
    base: Severity
    # What the model suggested the owner does, for a verdict a model wrote.
    action: Action | None = None
    action_reason: str = ""
    # The model's name for the underlying problem; None for a verdict no model wrote, which
    # leaves the issue's topic as it was.
    topic: str | None = None
    # A fallback written after the one retry, which no pass sends again.
    retried: bool = False
    # What a model was given to go by beyond the problem itself: how many earlier times of the
    # issue and how many facts its request told of. None for a verdict no model wrote.
    given: Mapping[str, int] | None = None


def topic_text(topic: str) -> str:
    """A topic as kept and compared: its words, one space apart."""
    return " ".join(topic.split())


@dataclass(frozen=True)
class Written:
    """What a kept verdict came to: the severity stored and whether it alerts."""

    severity: Severity
    alert: bool


def watch_matches(topic: str | None = None, by: Any = watches) -> Any:
    """Whether a watch matches the issue row in hand, as SQL over both tables. `topic` stands in
    for the row's own when a statement is writing a new one. A topic is compared in any case, and
    an issue with none, or with "", matches no topic's watch. `by` is another table of the same
    columns, for watches not made yet."""
    w, i = by.c, issues.c
    named = func.lower(i.topic if topic is None else literal(topic))
    return or_(
        and_(
            w.scope == "issue",
            w.source_id == i.source_id,
            w.stream_id.is_not_distinct_from(i.stream_id),
            w.kind == i.kind,
            w.key == i.key,
        ),
        and_(w.scope == "topic_host", w.source_id == i.source_id, func.lower(w.topic) == named),
        and_(w.scope == "topic", func.lower(w.topic) == named),
        and_(w.scope == "stream", w.stream_id == i.stream_id),
    )


def _rank(severity: Any) -> Any:
    return case((severity == "alert", 2), (severity == "digest", 1), else_=0)


def _watched(below: Any, topic: str | None) -> Any:
    """`below`, unless the loudest watch that matches is louder, as `watch_over` and `pinned`
    decide it: one that the sweep alerts, or on a flapping issue one that did not ask for every
    return, is held to the digest."""
    w, i = watches.c, issues.c
    held = or_(w.cadence.in_(SWEPT), and_(i.flapping, w.cadence != EVERY_RETURN))
    each = case((and_(w.loud == "alert", not_(held)), 2), else_=1)
    loudest = select(func.max(each)).where(watch_matches(topic)).scalar_subquery()
    return case(
        (and_(loudest == 2, _rank(below) < 2), "alert"),
        (and_(loudest == 1, _rank(below) < 1), "digest"),
        else_=below,
    )


def _effective(base: object, *, topic: str | None = None) -> object:
    """The issue's pin, else the loudest of its watches and its stream's pin or else `base`, as
    SQL over the row being updated. A stream pin from a suggestion applies only to a log issue
    that is not a hard rule, and one on trial not to an issue that got worse in this episode
    either, as in `stream_pin_over`."""
    own = streams.c.id == issues.c.stream_id
    stream_pin = select(streams.c.pin).where(own).scalar_subquery()
    origin = select(streams.c.pin_origin).where(own).scalar_subquery()
    spared = or_(issues.c.kind != "log", issues.c.hard_rule)
    worse = issues.c.escalated_ms.is_not(None)
    applied = case(
        (and_(origin == "suggestion", spared), None),
        (and_(origin == "trial", or_(spared, worse)), None),
        else_=stream_pin,
    )
    return func.coalesce(issues.c.pin, _watched(func.coalesce(applied, base), topic))


def _chunks(ids: Collection[int]) -> list[list[int]]:
    wanted = list(ids)
    return [wanted[start : start + _CHUNK] for start in range(0, len(wanted), _CHUNK)]


async def settle_untriaged(conn: AsyncConnection, issue_ids: Collection[int] | None = None) -> int:
    """Settle new and returned issues as untriaged, all of them or only those named; how many."""
    where = [issues.c.status.in_(_UNSETTLED)]
    if issue_ids is None:
        result = await conn.execute(
            update(issues).where(*where).values(status=str(Status.UNTRIAGED))
        )
        return result.rowcount
    settled = 0
    for chunk in _chunks(issue_ids):
        result = await conn.execute(
            update(issues)
            .where(*where, issues.c.id.in_(chunk))
            .values(status=str(Status.UNTRIAGED))
        )
        settled += result.rowcount
    return settled


async def write_verdict(
    conn: AsyncConnection,
    issue_id: int,
    read_status: str,
    verdict: Verdict,
    *,
    reason: str,
    baseline: bool,
    now_ms: int,
    queue_alert: bool = True,
) -> Written | None:
    """Keep a verdict, only if the issue's status is still the one triage read, and say what was
    kept, or None if it was not. A pending issue becomes open. Whether it alerts is decided from
    the issue as the write finds it: its severity under the pins as they are now, and its mute;
    one that alerts waits in the alert queue for the end of the pass."""
    status = Status(read_status)
    settled = Status.OPEN if status in AWAITING_VERDICT else status
    before = await conn.scalar(select(issues.c.severity).where(issues.c.id == issue_id))
    body = {
        "summary": verdict.summary,
        "cause": verdict.cause,
        "next_step": verdict.next_step,
        "by": verdict.by,
        "model_severity": None if verdict.model_severity is None else str(verdict.model_severity),
        "note": verdict.note,
        "model": verdict.model,
        "at_ms": now_ms,
        "base": str(verdict.base),
        "action": None if verdict.action is None else str(verdict.action),
        "action_reason": verdict.action_reason,
        **({"retried": True} if verdict.retried else {}),
        **({} if verdict.given is None else {"given": dict(verdict.given)}),
    }
    # The pins are read in the same statement, so that one set meanwhile is not written over.
    result = await conn.execute(
        update(issues)
        .where(issues.c.id == issue_id, issues.c.status == str(status))
        .values(
            status=str(settled),
            verdict=body,
            # The topic is written by this same statement, whose SET reads the row as it was.
            severity=_effective(
                str(verdict.base),
                topic=None if verdict.topic is None else topic_text(verdict.topic),
            ),
            triaged_ms=now_ms,
            **({} if verdict.topic is None else {"topic": topic_text(verdict.topic)}),
        )
        .returning(issues.c.severity, issues.c.muted_until_ms)
    )
    row = result.first()
    if row is None:
        return None
    severity = Severity(row.severity)
    muted = (row.muted_until_ms or 0) > now_ms
    # The baseline was there before anyone was watching, and a mute set during the request is
    # the owner's last word.
    # An assessment the owner asked for is one they are already looking at.
    alert = severity is Severity.ALERT and not baseline and not muted and queue_alert
    detail = {
        "severity": str(severity),
        # What the model said before any pin, which a later pass may reuse (`reusable_verdicts`).
        "model_severity": None if verdict.model_severity is None else str(verdict.model_severity),
        "by": verdict.by,
        "reason": reason,
        "baseline": baseline,
        "alert": alert,
        # What the issue's history tells an assistant: the severity it moved from, which model
        # judged it and, for a model's verdict alone, its words, cut short.
        **({} if before is None else {"before": before}),
        **({} if verdict.model is None else {"model": verdict.model}),
        **({"said": verdict.summary[:SAID_CHARS]} if verdict.by == "model" else {}),
    }
    await conn.execute(
        insert(issue_events).values(issue_id=issue_id, at_ms=now_ms, type="verdict", detail=detail)
    )
    if alert:
        # Planned into a message at the end of the pass. An issue already waiting keeps its
        # place in the queue.
        await conn.execute(
            sqlite_insert(alert_queue)
            .values(issue_id=issue_id, queued_ms=now_ms)
            .on_conflict_do_nothing()
        )
        # Marked in the same transaction, so that the summary after the window can tell that
        # something would have alerted even if the issue is resolved meanwhile.
        await mark_alert_held(conn, issue_id, now_ms)
    return Written(severity, alert)


ROUTINE = {"by": "routine"}


async def settle_routine(conn: AsyncConnection, issue_ids: Collection[int], now_ms: int) -> int:
    """Resolve those of these issues, each a first sighting below the triage level, that were
    judged noise; return how many. Its lines are candidates only the first time, so it would
    otherwise wait open a day for no one, and they go on being counted in the stream's pattern
    index. A resolve of its own, not the owner's, which the owner's reasons and learning never
    read as theirs."""
    settled = 0
    i = issues.c
    for chunk in _chunks(issue_ids):
        ids = (
            (
                await conn.execute(
                    update(issues)
                    .where(
                        i.id.in_(chunk),
                        i.kind == "log",
                        i.status == str(Status.OPEN),
                        i.severity == str(Severity.IGNORE),
                    )
                    .values(status=str(Status.RESOLVED), resolved_ms=now_ms, clear_runs=0)
                    .returning(i.id)
                )
            )
            .scalars()
            .all()
        )
        if ids:
            await conn.execute(
                insert(issue_events),
                [
                    {"issue_id": issue_id, "at_ms": now_ms, "type": "resolved", "detail": ROUTINE}
                    for issue_id in ids
                ],
            )
        settled += len(ids)
    return settled


@dataclass(frozen=True)
class Reusable:
    """An issue's last verdict, which the model gave alike the last two times it was asked."""

    severity: Severity
    summary: str
    cause: str
    next_step: str
    action: str | None
    action_reason: str
    topic: str
    model: str | None


# The model's verdicts are the ones that agree or not; a reused one says nothing new.
_ASKED = "model"
REUSE_AFTER = 2


async def reusable_verdicts(
    conn: AsyncConnection, issue_ids: Collection[int]
) -> dict[int, Reusable]:
    """Of these issues, those whose last `REUSE_AFTER` verdicts from the model agree, each with
    the last verdict's words. A verdict from before the model's own severity was recorded is read
    by the severity it set, which is the model's unless a pin changed it."""
    found: dict[int, Reusable] = {}
    e = issue_events.c
    for chunk in _chunks(issue_ids):
        said: dict[int, list[str | None]] = {}
        rows = await conn.execute(
            select(e.issue_id, e.detail)
            .where(e.issue_id.in_(chunk), e.type == "verdict")
            .order_by(e.issue_id, e.at_ms.desc(), e.id.desc())
        )
        for issue_id, detail in rows:
            if detail.get("by") != _ASKED:
                continue
            kept = said.setdefault(issue_id, [])
            if len(kept) < REUSE_AFTER:
                kept.append(detail.get("model_severity") or detail.get("severity"))
        agreed = {
            issue_id
            for issue_id, severities in said.items()
            if len(severities) == REUSE_AFTER and len(set(severities)) == 1 and severities[0]
        }
        if not agreed:
            continue
        i = issues.c
        for issue_id, body, topic in await conn.execute(
            select(i.id, i.verdict, i.topic).where(i.id.in_(agreed))
        ):
            if not body or body.get("by") not in (_ASKED, "reused"):
                continue
            model_severity = body.get("model_severity")
            if model_severity is None or model_severity != said[issue_id][0]:
                continue
            found[issue_id] = Reusable(
                severity=Severity(model_severity),
                summary=body.get("summary") or "",
                cause=body.get("cause") or "",
                next_step=body.get("next_step") or "",
                action=body.get("action"),
                action_reason=body.get("action_reason") or "",
                topic=topic or "",
                model=body.get("model"),
            )
    return found


async def refresh_severity(conn: AsyncConnection, issue_ids: Collection[int]) -> None:
    """Derive the severity again from each verdict's base and the pins as they are now. An issue
    with no verdict keeps none, and so does one that got worse or came back since its verdict,
    which waits for a new one."""
    base = issues.c.verdict["base"].as_string()
    for chunk in _chunks(issue_ids):
        await conn.execute(
            update(issues)
            .where(
                issues.c.id.in_(chunk),
                issues.c.verdict.is_not(None),
                issues.c.severity.is_not(None),
            )
            .values(severity=_effective(base))
        )
