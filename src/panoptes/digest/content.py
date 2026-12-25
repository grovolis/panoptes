"""What a digest reports: the issues that were new, got worse, stayed open or were fixed in its
period, with counts for each source and stream.

An issue whose severity is `ignore`, or that is muted at the end of the period, is counted and
not listed. An issue its source's first read found is of the baseline: it is listed as open and
marked as already there, never as new, since it was there before Panoptes watched and the first
look told of it, unless it came back or got worse after that read, which is a real change.

The maintenance windows settled in the period lead the digest, each with how many issues followed
it and how many stopped. An issue that the maintenance rule resolved early, whose window is one of
those, is counted in its window's line and not listed as fixed, so that the list does not repeat
what the line says; its source's counts leave it out too, so that they agree with the list.

A line of the list is a problem, not an issue: within each category the issues that share a
topic, whatever its case, are one line, told by the first of them in the list's order, with how
many issues, hosts and streams it holds and their occurrences added up, so that a topic never
repeats in a category. An issue with no topic is a line of its own. The sources' counts still
count issues, and a category's lines hold every issue those counts give it.
"""

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    issue_events,
    issue_hours,
    issues,
    maintenance_windows,
    sources,
    streams,
    suggestions,
)
from panoptes.learning.alone import TRIAL_MS
from panoptes.learning.alone import state as alone_state
from panoptes.learning.calls import int_or_none
from panoptes.learning.upgrades import KIND as UPGRADE_KIND
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.observations import Episodes
from panoptes.store import drops
from panoptes.store.maintenance import EventRef, settle_counts
from panoptes.store.spells import summaries as spell_summaries
from panoptes.store.suggestions import PANOPTES
from panoptes.store.suggestions import Status as SuggestionStatus
from panoptes.store.triage import source_names

Category = Literal["new", "worse", "open", "fixed"]
CATEGORIES: tuple[Category, ...] = ("new", "worse", "open", "fixed")
_HOUR_MS = 3_600_000
_SEVERITY_ORDER = {"alert": 0, "digest": 1}
_RESOLVED = str(Status.RESOLVED)


@dataclass(frozen=True)
class DigestItem:
    issue_id: int
    title: str
    source: str
    # None for an issue of the source as a whole.
    stream: str | None
    category: Category
    # None until the issue has a verdict.
    severity: str | None
    # Occurrences in the period, by the hour; for an observation, the episodes that began in it.
    count: int
    # The verdict's summary, empty when there is none.
    summary: str
    flapping: bool
    # Found by its source's first read: there before Panoptes watched.
    already_there: bool
    # "log" or "observation"; a stored digest from before this field is read as "log".
    kind: str = "log"
    # The model's name for the underlying problem, None until it has given one.
    topic: str | None = None
    # A line for several issues of one topic: how many, on how many hosts and streams (the host
    # as a whole counting as none), and every one of them, this line's `issue_id` first.
    issues: int = 1
    hosts: int = 1
    streams: int = 1
    issue_ids: tuple[int, ...] = ()

    @property
    def members(self) -> tuple[int, ...]:
        return self.issue_ids or (self.issue_id,)

    # An observation's longest episode and all of them together, within the period.
    longest_ms: int = 0
    held_ms: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "issue_id": self.issue_id,
            "title": self.title,
            "source": self.source,
            "stream": self.stream,
            "category": self.category,
            "severity": self.severity,
            "count": self.count,
            "summary": self.summary,
            "flapping": self.flapping,
            "already_there": self.already_there,
            "kind": self.kind,
            "topic": self.topic,
            "issues": self.issues,
            "hosts": self.hosts,
            "streams": self.streams,
            "issue_ids": list(self.members),
            "longest_ms": self.longest_ms,
            "held_ms": self.held_ms,
        }


@dataclass(frozen=True)
class DigestWindow:
    """A maintenance window settled in the period, as `settle_counts` counted it."""

    id: int
    events: Sequence[EventRef]
    began: int
    stopped: int
    still: int
    hosts: int


@dataclass(frozen=True)
class DigestDrop:
    """A drop of the network that settled in the period, in Panoptes's own title for it, which
    names no host, with how many issues began with it and how many of them stopped."""

    title: str
    began: int
    stopped: int


@dataclass(frozen=True)
class DigestUpgrade:
    """What an upgrade of a stream changed, as its newest open suggestion of the period counted."""

    stream: str
    host: str
    new: int
    gone: int


@dataclass(frozen=True)
class DigestAlone:
    """What Panoptes decided without the owner in a period, as counts."""

    # Changes it made that are no trial, and trials it began.
    applied: int = 0
    trials: int = 0
    # Trials that ended kept, by the owner or at their term, and trials taken back because what
    # they held got worse.
    kept: int = 0
    taken_back: int = 0

    @property
    def any(self) -> bool:
        return bool(self.applied or self.trials or self.kept or self.taken_back)


@dataclass(frozen=True)
class DigestInput:
    start_ms: int
    end_ms: int
    # The ones that alert first, then by category, the latest seen first.
    items: Sequence[DigestItem]
    # Source name, then stream name ("" for the source as a whole), then category: how many.
    counts: Mapping[str, Mapping[str, Mapping[str, int]]]
    muted: int
    ignored: int
    # The windows settled in the period, in the order they settled.
    maintenance: Sequence[DigestWindow] = ()
    # Every source's name when there is maintenance, which Strict hides in an event's words.
    source_names: Sequence[str] = ()
    # Suggestions made in the period and still open, other than the upgrades below, which the
    # message tells of on their own. Only the message mentions either: they are not news about
    # the watched systems, so they neither make a digest non-empty nor reach the model.
    suggestions: int = 0
    upgrades: Sequence[DigestUpgrade] = ()
    # The first night Panoptes could change things alone fell in the period, so the message
    # says once what begins and where to turn it off. Like the suggestions, it is not news.
    alone_begins: bool = False
    # What it then did without the owner in the period, which the message says in a sentence.
    alone: DigestAlone = DigestAlone()
    # The drops of the network that settled in the period and set something off. Only the message
    # mentions them: what they set off is in the items.
    drops: Sequence[DigestDrop] = ()

    @property
    def empty(self) -> bool:
        return not self.items and not self.maintenance


def _category(row: Any, start_ms: int, end_ms: int) -> tuple[Category, bool] | None:
    """The issue's category in the period and whether it is told as already there when Panoptes
    started watching, or None when it has nothing to report there. Only the digest of the period
    the host's first read ended in tells it so, and never of a change after that read."""
    baseline = bool(row.baseline)
    first_read_ms = row.first_read_ms
    there = baseline and (first_read_ms is None or first_read_ms >= start_ms)

    def news(at_ms: int | None) -> bool:
        return (
            at_ms is not None
            and start_ms <= at_ms < end_ms
            and (not baseline or (first_read_ms is not None and at_ms > first_read_ms))
        )

    if row.status == _RESOLVED:
        resolved = row.resolved_ms
        if resolved is not None and start_ms <= resolved < end_ms:
            return "fixed", there
        return None
    # News of a baseline issue is a change after its host's first read.
    if news(row.episode_started_ms):
        return "new", False
    if news(row.escalated_ms):
        return "worse", False
    return "open", there


async def _windows(conn: AsyncConnection, start_ms: int, end_ms: int) -> list[DigestWindow]:
    ids = (
        await conn.execute(
            select(maintenance_windows.c.id)
            .where(
                maintenance_windows.c.settled_ms >= start_ms,
                maintenance_windows.c.settled_ms < end_ms,
            )
            .order_by(maintenance_windows.c.settled_ms, maintenance_windows.c.id)
        )
    ).scalars()
    found = []
    for window_id in list(ids):
        counted = await settle_counts(conn, window_id)
        # A window nothing followed explains nothing, so it is no news of its own.
        if counted.began == 0:
            continue
        found.append(
            DigestWindow(
                counted.id,
                counted.events,
                counted.began,
                counted.stopped,
                counted.still,
                counted.hosts,
            )
        )
    return found


async def _drops(conn: AsyncConnection, start_ms: int, end_ms: int) -> list[DigestDrop]:
    found = []
    for drop in await drops.settled_in(conn, start_ms, end_ms):
        began, stopped = await drops.counts(conn, drop.story_id)
        if began:
            found.append(DigestDrop(drop.title, began, stopped))
    return found


async def _resolved_by_maintenance(conn: AsyncConnection, issue_ids: Sequence[int]) -> set[int]:
    """The issues whose latest `resolved` event was the maintenance rule's."""
    if not issue_ids:
        return set()
    latest = (
        select(func.max(issue_events.c.id))
        .where(issue_events.c.type == "resolved", issue_events.c.issue_id.in_(issue_ids))
        .group_by(issue_events.c.issue_id)
    )
    rows = await conn.execute(
        select(issue_events.c.issue_id, issue_events.c.detail).where(issue_events.c.id.in_(latest))
    )
    return {
        row.issue_id
        for row in rows
        if isinstance(row.detail, dict) and row.detail.get("by") == "maintenance"
    }


async def _alone_begins(conn: AsyncConnection, start_ms: int, end_ms: int) -> bool:
    since = (await alone_state(conn)).since_ms
    return since is not None and start_ms <= since < end_ms


async def _alone(conn: AsyncConnection, start_ms: int, end_ms: int) -> DigestAlone:
    s = suggestions.c

    def within(at: Any) -> Any:
        return and_(at >= start_ms, at < end_ms)

    def count(*where: Any) -> Any:
        return func.coalesce(func.sum(case((and_(*where), 1), else_=0)), 0)

    accepted = s.status == SuggestionStatus.ACCEPTED
    row = (
        await conn.execute(
            select(
                count(accepted, s.trial_until_ms.is_(None), within(s.decided_ms)),
                # When a trial began is read from its term, since taking one back moves the
                # time it was decided.
                count(s.trial_until_ms.is_not(None), within(s.trial_until_ms - TRIAL_MS)),
                count(s.trial_end.in_(("kept", "clean")), within(s.trial_ended_ms)),
                count(s.trial_end == "worse", within(s.trial_ended_ms)),
            ).where(s.decided_by == PANOPTES)
        )
    ).one()
    return DigestAlone(*(int(n) for n in row))


async def _new_suggestions(conn: AsyncConnection, start_ms: int, end_ms: int) -> int:
    count = await conn.scalar(
        select(func.count()).where(
            suggestions.c.status == SuggestionStatus.OPEN,
            suggestions.c.kind != UPGRADE_KIND,
            suggestions.c.created_ms >= start_ms,
            suggestions.c.created_ms < end_ms,
        )
    )
    return count or 0


async def _upgrades(conn: AsyncConnection, start_ms: int, end_ms: int) -> tuple[DigestUpgrade, ...]:
    """One for each stream with an open upgrade suggestion made in the period, counted from the
    newest, which is the latest judgement of what changed."""
    s = suggestions.c
    rows = await conn.execute(
        select(
            s.evidence,
            streams.c.id.label("stream_id"),
            streams.c.name,
            sources.c.name.label("host"),
        )
        .select_from(
            suggestions.join(streams, streams.c.id == s.stream_id).join(
                sources, sources.c.id == streams.c.source_id
            )
        )
        .where(
            s.kind == UPGRADE_KIND,
            s.status == SuggestionStatus.OPEN,
            s.created_ms >= start_ms,
            s.created_ms < end_ms,
        )
        .order_by(s.created_ms, s.id)
    )
    # Oldest first, so that a stream's later suggestion replaces its earlier one.
    newest: dict[int, DigestUpgrade] = {}
    for row in rows:
        evidence = row.evidence if isinstance(row.evidence, dict) else {}
        newest[row.stream_id] = DigestUpgrade(
            row.name,
            row.host,
            int_or_none(evidence.get("new")) or 0,
            int_or_none(evidence.get("gone")) or 0,
        )
    return tuple(newest.values())


def by_problem(each: Sequence[DigestItem]) -> list[DigestItem]:
    """The items of one issue each, ranked, as lines of problems: those of a category sharing a
    topic joined into the first of them, which keeps its place in the ranking."""
    groups: dict[tuple[str, ...], list[DigestItem]] = {}
    for item in each:
        topic = (item.topic or "").strip().casefold()
        key = (item.category, topic) if topic else ("issue", str(item.issue_id))
        groups.setdefault(key, []).append(item)
    lines = []
    for members in groups.values():
        first = members[0]
        if len(members) == 1:
            lines.append(dataclasses.replace(first, issue_ids=(first.issue_id,)))
            continue
        logs = [item for item in members if item.kind != "observation"]
        seen = [item for item in members if item.kind == "observation"]
        lines.append(
            dataclasses.replace(
                first,
                # Occurrences of logs and episodes of observations are not one count: a line of
                # observations alone counts their episodes, with the longest and the time held.
                count=sum(item.count for item in logs or seen),
                longest_ms=max((item.longest_ms for item in seen), default=0),
                held_ms=sum(item.held_ms for item in seen),
                flapping=any(item.flapping for item in members),
                already_there=all(item.already_there for item in members),
                kind="log" if logs else first.kind,
                issues=len(members),
                hosts=len({item.source for item in members}),
                streams=len({(item.source, item.stream) for item in members if item.stream}),
                issue_ids=tuple(item.issue_id for item in members),
            )
        )
    return lines


async def digest_input(conn: AsyncConnection, start_ms: int, end_ms: int) -> DigestInput:
    windows = await _windows(conn, start_ms, end_ms)
    i = issues.c
    occurrences = (
        select(func.coalesce(func.sum(issue_hours.c.count), 0))
        .where(
            issue_hours.c.issue_id == i.id,
            issue_hours.c.hour_ms >= start_ms - start_ms % _HOUR_MS,
            issue_hours.c.hour_ms < end_ms,
        )
        .scalar_subquery()
    )
    rows = await conn.execute(
        select(
            i.id,
            i.title,
            i.kind,
            sources.c.name.label("source"),
            sources.c.first_read_ms,
            streams.c.name.label("stream"),
            i.status,
            i.severity,
            i.verdict,
            i.flapping,
            i.baseline,
            i.episode_started_ms,
            i.escalated_ms,
            i.resolved_ms,
            i.muted_until_ms,
            i.last_seen_ms,
            i.maintenance_id,
            i.topic,
            occurrences.label("occurrences"),
        )
        .select_from(
            issues.join(sources, sources.c.id == i.source_id).outerjoin(
                streams, streams.c.id == i.stream_id
            )
        )
        .where(
            i.first_seen_ms < end_ms,
            or_(
                i.status != _RESOLVED,
                and_(i.resolved_ms >= start_ms, i.resolved_ms < end_ms),
            ),
        )
    )
    found_rows = list(rows)
    in_windows = {window.id for window in windows}
    by_maintenance = await _resolved_by_maintenance(
        conn,
        [r.id for r in found_rows if r.status == _RESOLVED and r.maintenance_id in in_windows],
    )
    held = await spell_summaries(
        conn, [r.id for r in found_rows if r.kind == "observation"], start_ms, end_ms
    )
    found: list[tuple[tuple[int, int, int, int], DigestItem]] = []
    muted = ignored = 0
    for row in found_rows:
        placed = _category(row, start_ms, end_ms)
        if placed is None:
            continue
        # Its window's line counts it, and only a line told in this digest does.
        if row.id in by_maintenance:
            continue
        if row.muted_until_ms is not None and row.muted_until_ms > end_ms:
            muted += 1
            continue
        if row.severity == "ignore":
            ignored += 1
            continue
        category, baseline = placed
        verdict = row.verdict if isinstance(row.verdict, dict) else {}
        summary = verdict.get("summary")
        episodes = held.get(row.id, Episodes())
        item = DigestItem(
            issue_id=row.id,
            title=row.title,
            source=row.source,
            stream=row.stream,
            category=category,
            severity=row.severity,
            count=episodes.times if row.kind == "observation" else int(row.occurrences),
            summary=summary if isinstance(summary, str) else "",
            flapping=bool(row.flapping),
            already_there=baseline,
            kind=row.kind,
            topic=row.topic,
            longest_ms=episodes.longest_ms,
            held_ms=episodes.held_ms,
        )
        order = (
            _SEVERITY_ORDER.get(row.severity or "", 2),
            CATEGORIES.index(category),
            -row.last_seen_ms,
            row.id,
        )
        found.append((order, item))
    found.sort(key=lambda pair: pair[0])
    each = [item for _, item in found]
    counts: dict[str, dict[str, dict[str, int]]] = {}
    for item in each:
        by_stream = counts.setdefault(item.source, {}).setdefault(item.stream or "", {})
        by_stream[item.category] = by_stream.get(item.category, 0) + 1
    items = by_problem(each)
    return DigestInput(
        start_ms,
        end_ms,
        tuple(items),
        counts,
        muted,
        ignored,
        tuple(windows),
        tuple(await source_names(conn)) if windows else (),
        await _new_suggestions(conn, start_ms, end_ms),
        await _upgrades(conn, start_ms, end_ms),
        await _alone_begins(conn, start_ms, end_ms),
        await _alone(conn, start_ms, end_ms),
        await _drops(conn, start_ms, end_ms),
    )
