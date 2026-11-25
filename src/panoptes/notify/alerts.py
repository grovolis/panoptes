"""Alerts: the verdicts that alert, planned into messages at the end of each pass.

Everything on one place (a stream, or the source for an issue of the source as a whole) that
alerts in one pass is one message, and places whose issues share a topic, on any host, are one
message together, since a topic names one problem. Within the cool-down after a message about a
place, what else alerts there is added to that message without a new one, and so is a place on
the same host whose every waiting issue has a topic the message holds there; a host the message
does not name yet always gets a message. A merged message names every host and place first.
At most `alerts_per_hour` messages are made in any rolling hour; places past that are held, and
the first pass with room makes one roll-up message covering every held place. What the owner
changed after the verdict is read again first: an issue now muted, no longer an alert or resolved
is dropped.
"""

import logging
import traceback
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import ColumnElement, and_, delete, func, not_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import (
    alert_queue,
    issues,
    notification_issues,
    notifications,
    sources,
    streams,
)
from panoptes.notify.message import Item, ItemGroup, Message, Section
from panoptes.pipeline.lifecycle import Status
from panoptes.store.buckets import source_wide
from panoptes.store.notify import channels_for, create_notification, get_notification_settings
from panoptes.store.views import source_label
from panoptes.triage.response import tidy
from panoptes.triage.severity import Severity

logger = logging.getLogger(__name__)

MAX_SUMMARY = 200
MAX_CAUSE = 400
MAX_NEXT_STEP = 400
MAX_ISSUES = 10
MAX_PLACES = 20
_HOUR_MS = 3_600_000
_MINUTE_MS = 60_000
_NO_WORDS = "A problem needs attention."
FOOTER = "Sent because this channel takes alerts. Change it in Settings, Notifications."


@dataclass(frozen=True)
class AlertIssue:
    id: int
    summary: str
    cause: str
    next_step: str
    topic: str | None = None


@dataclass(frozen=True)
class AlertPlace:
    name: str
    source_name: str
    issues: Sequence[AlertIssue]


@dataclass(frozen=True)
class AlertTally:
    # Messages made, roll-ups included.
    messages: int = 0
    # Issues added to a message in its cool-down.
    cool_down: int = 0
    # Places the hourly cap holds back.
    held: int = 0
    # Issues the owner muted, pinned below alert or resolved since their verdict.
    dropped: int = 0
    errors: tuple[str, ...] = ()


def _issue_link(base_url: str | None, issue_id: int) -> str | None:
    return None if base_url is None else f"{base_url}/issues/{issue_id}"


def _summary(issue: AlertIssue) -> str:
    return tidy(issue.summary, MAX_SUMMARY) or _NO_WORDS


def alert_message(
    place_name: str, source_name: str, issues: Sequence[AlertIssue], base_url: str | None
) -> Message:
    """One place's alert: each issue's summary, likely cause and next step, at most ten of them,
    and, when the hub's address is known, a link to the issue, or for several a list of them."""
    if len(issues) == 1:
        title = f"{place_name}: {_summary(issues[0])}"
    else:
        title = f"{len(issues)} problems on {place_name}"
    single = len(issues) == 1
    sections: list[Section] = []
    for issue in issues[:MAX_ISSUES]:
        sections += [
            Section("Summary", _summary(issue), True),
            Section("Likely cause", tidy(issue.cause, MAX_CAUSE), True),
            Section("Next step", tidy(issue.next_step, MAX_NEXT_STEP), True),
        ]
    if len(issues) > MAX_ISSUES:
        sections.append(Section(None, f"And {len(issues) - MAX_ISSUES} more.", False))
    if place_name != source_name:
        sections.append(Section(None, f"On {source_name}.", True))
    if single:
        return Message(title, tuple(sections), _issue_link(base_url, issues[0].id), footer=FOOTER)
    items: tuple[ItemGroup, ...] = ()
    if base_url is not None:
        # A link to each problem's page; a single problem's is the message's own link.
        where = place_name if place_name == source_name else f"{place_name} on {source_name}"
        items = (
            (
                "Problems",
                tuple(
                    Item(_summary(issue), where, "", _issue_link(base_url, issue.id))
                    for issue in issues[:MAX_ISSUES]
                ),
            ),
        )
    return Message(title, tuple(sections), None, items=items, footer=FOOTER)


def _where(place: AlertPlace) -> str:
    return place.name if place.name == place.source_name else f"{place.name} on {place.source_name}"


def _listed(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _hosts_line(places: Sequence[AlertPlace]) -> str:
    """Every host the places are on, each with its streams: "On nas-a (backup) and box-b."."""
    streams: dict[str, list[str]] = {}
    for place in places:
        named = streams.setdefault(place.source_name, [])
        if place.name != place.source_name and place.name not in named:
            named.append(place.name)
    return (
        "On "
        + _listed(
            [f"{host} ({', '.join(names)})" if names else host for host, names in streams.items()]
        )
        + "."
    )


def _round_robin(places: Sequence[AlertPlace]) -> list[tuple[AlertPlace, AlertIssue]]:
    """Every issue, taking one from each place in turn, so that the first `MAX_ISSUES` reach
    every place there is room for and a place with many issues never crowds out another."""
    taken: list[tuple[AlertPlace, AlertIssue]] = []
    depth = 0
    while len(taken) < sum(len(place.issues) for place in places):
        taken += [(place, place.issues[depth]) for place in places if depth < len(place.issues)]
        depth += 1
    return taken


def merged_alert_message(places: Sequence[AlertPlace], base_url: str | None) -> Message:
    """One alert for places whose issues share a topic: every host and place first, in one line
    that comes before anything a small limit could cut, then each issue's summary, likely cause
    and next step with the place it is on, at most ten of them taken a place at a time, and a link
    to each when the hub's address is known."""
    found = _round_robin(places)
    hosts = list(dict.fromkeys(place.source_name for place in places))
    if len(hosts) == 1:
        title = f"{len(found)} problems on {hosts[0]}"
    else:
        title = f"{len(found)} problems on {len(hosts)} hosts"
    sections = [Section(None, _hosts_line(places), True)]
    for place, issue in found[:MAX_ISSUES]:
        sections += [
            Section("Summary", _summary(issue), True),
            Section("Likely cause", tidy(issue.cause, MAX_CAUSE), True),
            Section("Next step", tidy(issue.next_step, MAX_NEXT_STEP), True),
            Section(None, f"On {_where(place)}.", True),
        ]
    if len(found) > MAX_ISSUES:
        sections.append(Section(None, f"And {len(found) - MAX_ISSUES} more.", False))
    items: tuple[ItemGroup, ...] = ()
    if base_url is not None:
        items = (
            (
                "Problems",
                tuple(
                    Item(_summary(issue), _where(place), "", _issue_link(base_url, issue.id))
                    for place, issue in found[:MAX_ISSUES]
                ),
            ),
        )
    return Message(title, tuple(sections), None, items=items, footer=FOOTER)


def rollup_message(places: Sequence[AlertPlace], base_url: str | None) -> Message:
    """One message for every place the hourly cap held back, a line for each of at most twenty."""
    count = sum(len(place.issues) for place in places)
    problems = "problem" if count == 1 else "problems"
    sections: list[Section] = []
    for place in places[:MAX_PLACES]:
        where = place.name
        if place.name != place.source_name:
            where = f"{place.name} on {place.source_name}"
        line = f"{where}: {_summary(place.issues[0])}"
        if len(place.issues) > 1:
            line += f" (and {len(place.issues) - 1} more)"
        sections.append(Section(None, line, True))
    if len(places) > MAX_PLACES:
        sections.append(Section(None, f"And {len(places) - MAX_PLACES} more streams.", False))
    link = None if base_url is None else f"{base_url}/issues"
    return Message(
        f"{count} more {problems} in the last hour", tuple(sections), link, footer=FOOTER
    )


@dataclass
class _Place:
    source_id: int
    stream_id: int | None
    name: str
    source_name: str
    issues: list[AlertIssue] = field(default_factory=list)
    first_queued_ms: int = 0
    held: bool = False
    # The topics, in lower case, of its issues that are not of the source as a whole: what links
    # it to places on other hosts.
    topics: set[str] = field(default_factory=set)
    # Whether every issue queued here has such a topic, which a cool-down by topic needs, so that
    # a topic never carries an unrelated problem of the place into a message without its own.
    all_topical: bool = True

    @property
    def where(self) -> ColumnElement[bool]:
        """The issues of this place, as SQL."""
        if self.stream_id is not None:
            return issues.c.stream_id == self.stream_id
        return and_(issues.c.source_id == self.source_id, issues.c.stream_id.is_(None))

    def ids(self) -> list[int]:
        return [issue.id for issue in self.issues]

    def shown(self) -> AlertPlace:
        return AlertPlace(self.name, self.source_name, self.issues)


@dataclass
class _Group:
    """Whole places that make one message."""

    places: list[_Place]

    @property
    def held(self) -> bool:
        return any(place.held for place in self.places)

    @property
    def order(self) -> tuple[int, int, int]:
        first = min(self.places, key=lambda p: (p.first_queued_ms, p.source_id, p.stream_id or 0))
        return (first.first_queued_ms, first.source_id, first.stream_id or 0)

    def ids(self) -> list[int]:
        return [issue_id for place in self.places for issue_id in place.ids()]


def _merge_by_topic(places: list[_Place]) -> list[_Group]:
    """The places joined, directly or through a chain, by a topic their issues share, each group
    in the order its first place came and its places in theirs: the queue's order, hard rules
    first, so that a merged message never buries one."""
    parent = list(range(len(places)))

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    first_with: dict[str, int] = {}
    for n, place in enumerate(places):
        for topic in sorted(place.topics):
            other = first_with.setdefault(topic, n)
            parent[root(n)] = root(other)
    groups: dict[int, _Group] = {}
    for n, place in enumerate(places):
        groups.setdefault(root(n), _Group([])).places.append(place)
    return list(groups.values())


@asynccontextmanager
async def _write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction that holds SQLite's writer lock from its start, so that what the owner
    changes is either read here or waits until the plan is written."""
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


async def plan_alerts(engine: AsyncEngine, now_ms: int) -> AlertTally:
    """Turn the alerts waiting in the queue into messages, in one transaction. Never raises: a
    failure is a sentence in the tally's errors, and the queue is left for the next pass."""
    try:
        async with _write_locked(engine) as conn:
            return await _plan(conn, now_ms)
    except Exception as exc:
        return AlertTally(errors=(f"Alerts could not be planned. {_unexpected(exc)}",))


async def _plan(conn: AsyncConnection, now_ms: int) -> AlertTally:
    settings = await get_notification_settings(conn)
    places, dropped = await _read_queue(conn, now_ms)
    if dropped:
        await _dequeue(conn, dropped)
    if not places:
        return AlertTally(dropped=len(dropped))
    channels = await channels_for(conn, "alert")
    cool_down = 0
    # The cool-down is settled place by place before any merging, so that a topic never carries a
    # host into a message that does not name it.
    if settings.cool_down_minutes:
        since = now_ms - settings.cool_down_minutes * _MINUTE_MS
        for place in list(places):
            notification_id = await _cooling(conn, place, since)
            if notification_id is not None:
                await _attach(conn, notification_id, place.ids())
                cool_down += len(place.issues)
                places.remove(place)
    # Merged before the held and fresh are told apart, so that a place sharing a topic with a held
    # one goes in the roll-up with it rather than ahead of it.
    groups = _merge_by_topic(places)
    room = settings.alerts_per_hour - await _sent_in_hour(conn, now_ms)
    held = [group for group in groups if group.held]
    fresh = sorted((group for group in groups if not group.held), key=lambda g: g.order)
    messages = 0
    # The held places have waited longest, so they take the first free slot.
    if held and room > 0:
        waited = [place for group in held for place in group.places]
        rollup = rollup_message([place.shown() for place in waited], settings.base_url)
        await _notify(conn, rollup, now_ms, channels, waited, source_id=None, stream_id=None)
        messages += 1
        room -= 1
        held = []
    for group in fresh:
        if room <= 0:
            held.append(group)
            continue
        if len(group.places) == 1:
            [place] = group.places
            message = alert_message(place.name, place.source_name, place.issues, settings.base_url)
            source_id, stream_id = place.source_id, place.stream_id
        else:
            message = merged_alert_message(
                [place.shown() for place in group.places], settings.base_url
            )
            source_id, stream_id = None, None
        await _notify(
            conn,
            message,
            now_ms,
            channels,
            group.places,
            source_id=source_id,
            stream_id=stream_id,
        )
        messages += 1
        room -= 1
    # Every issue of a place left held is marked, a newcomer to a place held before included, so
    # that the place stays held if its earlier issues are dropped.
    held_places = [place for group in held for place in group.places]
    for place in held_places:
        await _hold(conn, place.ids(), now_ms)
    return AlertTally(messages, cool_down, len(held_places), len(dropped))


async def _read_queue(conn: AsyncConnection, now_ms: int) -> tuple[list[_Place], list[int]]:
    """The waiting issues by place, in the order a message lists them, and those to drop."""
    q, i = alert_queue.c, issues.c
    rows = await conn.execute(
        select(
            q.issue_id,
            q.queued_ms,
            q.held_since_ms,
            i.source_id,
            i.stream_id,
            i.title,
            i.status,
            i.severity,
            i.muted_until_ms,
            i.verdict,
            i.topic,
            func.lower(i.topic).label("topic_key"),
            source_wide(i).label("source_wide"),
            sources.c.kind.label("source_kind"),
            sources.c.name.label("source_name"),
            streams.c.name.label("stream_name"),
        )
        .join(issues, i.id == q.issue_id)
        .join(sources, sources.c.id == i.source_id)
        .outerjoin(streams, streams.c.id == i.stream_id)
        .order_by(i.hard_rule.desc(), q.queued_ms, q.issue_id)
    )
    places: dict[tuple[int, int | None], _Place] = {}
    dropped: list[int] = []
    for row in rows:
        if (
            (row.muted_until_ms or 0) > now_ms
            or row.severity != Severity.ALERT
            or row.status == Status.RESOLVED
        ):
            dropped.append(row.issue_id)
            continue
        key = (row.source_id, row.stream_id)
        place = places.get(key)
        if place is None:
            source_name = source_label(row.source_kind, row.source_name)
            place = _Place(
                row.source_id,
                row.stream_id,
                row.stream_name or source_name,
                source_name,
                first_queued_ms=row.queued_ms,
            )
            places[key] = place
        place.first_queued_ms = min(place.first_queued_ms, row.queued_ms)
        place.held = place.held or row.held_since_ms is not None
        place.issues.append(_alert_issue(row.issue_id, row.title, row.verdict, row.topic))
        # Lowered by SQLite, as the folds compare topics, so that both agree on what is shared.
        if row.topic_key and not row.source_wide:
            place.topics.add(row.topic_key)
        else:
            place.all_topical = False
    return list(places.values()), dropped


def _alert_issue(issue_id: int, title: str, verdict: object, topic: str | None) -> AlertIssue:
    body = verdict if isinstance(verdict, dict) else {}

    def text(name: str) -> str:
        value = body.get(name)
        return value if isinstance(value, str) else ""

    return AlertIssue(
        issue_id, text("summary") or title, text("cause"), text("next_step"), topic or None
    )


async def _cooling(conn: AsyncConnection, place: _Place, since_ms: int) -> int | None:
    """The latest alert message made after `since_ms` about this place, or, when every issue
    queued here has a topic, one that holds each of those topics on an issue of this place's
    source, not of the source as a whole, if any."""
    n, ni = notifications.c, notification_issues.c
    i = issues.c
    recent = and_(n.kind == "alert", n.created_ms > since_ms)
    latest = (n.created_ms.desc(), n.id.desc())
    found = await conn.execute(
        select(n.created_ms, n.id)
        .join(notification_issues, ni.notification_id == n.id)
        .join(issues, issues.c.id == ni.issue_id)
        .where(recent, place.where)
        .order_by(*latest)
        .limit(1)
    )
    candidates = list(found)
    if place.topics and place.all_topical:
        topic = func.lower(i.topic)
        found = await conn.execute(
            select(n.created_ms, n.id)
            .join(notification_issues, ni.notification_id == n.id)
            .join(issues, issues.c.id == ni.issue_id)
            .where(
                recent,
                i.source_id == place.source_id,
                topic.in_(sorted(place.topics)),
                not_(source_wide(i)),
            )
            .group_by(n.id)
            .having(func.count(topic.distinct()) == len(place.topics))
            .order_by(*latest)
            .limit(1)
        )
        candidates += list(found)
    if not candidates:
        return None
    return int(max(candidates, key=lambda row: (row.created_ms, row.id)).id)


async def _attach(conn: AsyncConnection, notification_id: int, issue_ids: Sequence[int]) -> None:
    await conn.execute(
        sqlite_insert(notification_issues).on_conflict_do_nothing(),
        [
            {"notification_id": notification_id, "issue_id": issue_id, "role": "cool_down"}
            for issue_id in issue_ids
        ],
    )
    await _dequeue(conn, issue_ids)


async def _sent_in_hour(conn: AsyncConnection, now_ms: int) -> int:
    n = notifications.c
    found = await conn.execute(
        select(func.count())
        .select_from(notifications)
        .where(n.kind == "alert", n.created_ms > now_ms - _HOUR_MS)
    )
    return int(found.scalar_one())


async def _notify(
    conn: AsyncConnection,
    message: Message,
    now_ms: int,
    channels: Sequence[int],
    places: Sequence[_Place],
    *,
    source_id: int | None,
    stream_id: int | None,
) -> None:
    ids = [issue_id for place in places for issue_id in place.ids()]
    await create_notification(
        conn,
        "alert",
        message,
        now_ms=now_ms,
        channels=channels,
        source_id=source_id,
        stream_id=stream_id,
        issues=dict.fromkeys(ids, "sent"),
    )
    await _dequeue(conn, ids)


async def _hold(conn: AsyncConnection, issue_ids: Sequence[int], now_ms: int) -> None:
    q = alert_queue.c
    await conn.execute(
        update(alert_queue)
        .where(q.issue_id.in_(issue_ids), q.held_since_ms.is_(None))
        .values(held_since_ms=now_ms)
    )


async def _dequeue(conn: AsyncConnection, issue_ids: Sequence[int]) -> None:
    await conn.execute(delete(alert_queue).where(alert_queue.c.issue_id.in_(issue_ids)))


def _unexpected(exc: Exception) -> str:
    # Any message might quote a log line or the model's words, so only the type and the place
    # are kept.
    frames = traceback.extract_tb(exc.__traceback__)
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
    logger.error("Planning alerts failed with %s at %s.", type(exc).__name__, place)
    return (
        f"An unexpected error ({type(exc).__name__}) stopped it; the alerts wait for the next "
        "run, and the hub's log says where it happened."
    )
