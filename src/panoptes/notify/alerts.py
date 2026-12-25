"""Alerts: the verdicts that alert, planned into messages at the end of each pass.

Everything on one place (a stream, or the source for an issue of the source as a whole) that
alerts in one pass is one message, and places whose issues share a topic, on any host, are one
message together, since a topic names one problem; so are places whose issues are members of one
story, since a story is one incident. Within the cool-down after a message about a place, what
else alerts there is added to that message without a new one, and so is an issue of a story a
message in the cool-down already told, wherever it is; a topic alone never cools a place. A
merged message names every host and place first. A message is told as its problems, not its
issues: those sharing a topic, or with none those of one place, are one line, counted, with its
issues named compactly.
At most `alerts_per_hour` messages are made in any rolling hour; places past that are held, and
the first pass with room makes one roll-up message covering every held place. What the owner
changed after the verdict is read again first: an issue now muted, no longer an alert or resolved
is dropped.
"""

import logging
import traceback
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, tzinfo
from pathlib import Path

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import (
    alert_queue,
    issues,
    network_drops,
    notification_issues,
    notifications,
    sources,
    story_members,
    streams,
)
from panoptes.digest.schedule import digest_zone
from panoptes.notify.message import Item, ItemGroup, Message, Section
from panoptes.pipeline.drops import LATELY_MS, STOPPED_MS, until
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.maintenance import GRACE_MS
from panoptes.store import drops, spells, watches
from panoptes.store.buckets import source_wide
from panoptes.store.first_look import due_first_looks, mark_first_look, read_first_look
from panoptes.store.maintenance import due_windows, mark_settled, settle_counts, unsettled_windows
from panoptes.store.notify import (
    NotificationSettings,
    channels_for,
    create_notification,
    get_notification_settings,
)
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.stories import in_story
from panoptes.store.views import source_label
from panoptes.triage.response import tidy
from panoptes.triage.severity import Severity

logger = logging.getLogger(__name__)

MAX_SUMMARY = 200
MAX_CAUSE = 400
MAX_NEXT_STEP = 400
MAX_ISSUES = 10
MAX_PLACES = 20
# A problem's issues named in its line, and how long each name may be.
MAX_SHOWN_NAMES = 3
MAX_NAMED = 60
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
    # For an observation that began more than once in the last day, how often and for how long,
    # in Panoptes's own words.
    episodes: str | None = None
    # For an alert a watch sent after the verdict's, why it came, in Panoptes's own words.
    again: str | None = None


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


def issue_link(base_url: str | None, issue_id: int) -> str | None:
    return None if base_url is None else f"{base_url}/issues/{issue_id}"


def summary_of(issue: AlertIssue) -> str:
    return tidy(issue.summary, MAX_SUMMARY) or _NO_WORDS


@dataclass(frozen=True)
class AlertProblem:
    """The issues of a message that are one problem: those sharing a topic, or, where there is
    none, those of one place; the first is the one the problem is told by."""

    members: tuple[tuple[AlertPlace, AlertIssue], ...]
    topic: str | None

    @property
    def first(self) -> AlertIssue:
        return self.members[0][1]

    @property
    def label(self) -> str:
        """What the problem is: its topic when it holds several issues, else its summary."""
        if self.topic and len(self.members) > 1:
            return tidy(self.topic, MAX_SUMMARY) or summary_of(self.first)
        return summary_of(self.first)

    def places(self) -> list[str]:
        return list(dict.fromkeys(where_of(place) for place, _ in self.members))


def problems_of(places: Sequence[AlertPlace]) -> list[AlertProblem]:
    """The issues of the places as problems, in the order their first issue comes when the places
    are taken in turn, so that a place with many problems never crowds out another's first."""
    found: dict[tuple[str, ...], list[tuple[AlertPlace, AlertIssue]]] = {}
    for place, issue in _round_robin(places):
        topic = (issue.topic or "").strip().casefold()
        if not topic:
            key: tuple[str, ...] = ("place", where_of(place))
        elif place.name == place.source_name:
            # A topic of a whole host names that host's problem, never another place's.
            key = ("topic", topic, where_of(place))
        else:
            key = ("topic", topic)
        found.setdefault(key, []).append((place, issue))
    return [AlertProblem(tuple(members), members[0][1].topic or None) for members in found.values()]


def _members_line(problem: AlertProblem, *, one_place: bool) -> str | None:
    """The problem's issues named compactly: by place when they are on several, else by what
    each says. A problem of one issue needs no line in a message about one place."""
    count = len(problem.members)
    places = problem.places()
    if count == 1:
        return None if one_place else f"On {places[0]}."
    if len(places) > 1:
        shown = places[:MAX_SHOWN_NAMES]
        rest = len(places) - len(shown)
        if not rest:
            return f"{count} issues, on {_listed(shown)}."
        more = "place" if rest == 1 else "places"
        return f"{count} issues, on {', '.join(shown)} and {rest} more {more}."
    said = list(dict.fromkeys(summary_of(issue) for _, issue in problem.members))
    shown = [tidy(word, MAX_NAMED) for word in said[:MAX_SHOWN_NAMES]]
    rest = count - len(shown)
    tail = f" and {rest} more" if rest else ""
    where = "" if one_place else f" on {places[0]}"
    line = f"{count} issues{where}: {'; '.join(shown)}{tail}"
    # A summary is a sentence, whose own full stop ends the line.
    return line if line.endswith((".", "!", "?")) else f"{line}."


def _count(problem: AlertProblem) -> str:
    return "" if len(problem.members) == 1 else f"{len(problem.members)} issues"


def _how_often(issue: AlertIssue) -> list[Section]:
    found = [] if issue.episodes is None else [Section("How often", issue.episodes, False)]
    if issue.again is not None:
        found.append(Section("Why again", issue.again, False))
    return found


def alert_message(
    place_name: str, source_name: str, issues: Sequence[AlertIssue], base_url: str | None
) -> Message:
    """One place's alert, as its problems: see `problems_message`."""
    return problems_message([AlertPlace(place_name, source_name, issues)], base_url)


def merged_alert_message(places: Sequence[AlertPlace], base_url: str | None) -> Message:
    """One alert for places joined by a topic or a story: see `problems_message`."""
    return problems_message(places, base_url)


def problems_message(places: Sequence[AlertPlace], base_url: str | None) -> Message:
    """An alert told as its problems rather than its issues. Several places are named first, in
    one line that comes before anything a small limit could cut. Then each problem, at most ten:
    its first issue's summary, likely cause and next step, and a line counting and naming its
    issues; and, when the hub's address is known, a link to each problem's first issue, whose
    page shows the rest of its topic. A message of one problem links to that issue itself."""
    problems = problems_of(places)
    one_place = len(places) == 1
    hosts = list(dict.fromkeys(place.source_name for place in places))
    where = places[0].name if one_place else hosts[0] if len(hosts) == 1 else f"{len(hosts)} hosts"
    if len(problems) == 1:
        [problem] = problems
        count = f" ({_count(problem)})" if len(problem.members) > 1 else ""
        title = (
            f"{where}: {problem.label}{count}"
            if one_place
            else f"{problem.label} on {where}{count}"
        )
    else:
        title = f"{len(problems)} problems on {where}"
    sections: list[Section] = []
    if not one_place:
        sections.append(Section(None, _hosts_line(places), True))
    for problem in problems[:MAX_ISSUES]:
        issue = problem.first
        sections += [
            Section("Summary", summary_of(issue), True),
            Section("Likely cause", tidy(issue.cause, MAX_CAUSE), True),
            Section("Next step", tidy(issue.next_step, MAX_NEXT_STEP), True),
            *_how_often(issue),
        ]
        line = _members_line(problem, one_place=one_place)
        if line is not None:
            sections.append(Section(None, line, True))
    if len(problems) > MAX_ISSUES:
        more = len(problems) - MAX_ISSUES
        sections.append(
            Section(None, f"And {more} more {'problem' if more == 1 else 'problems'}.", False)
        )
    if one_place and places[0].name != places[0].source_name:
        sections.append(Section(None, f"On {places[0].source_name}.", True))
    if len(problems) == 1:
        return Message(
            title, tuple(sections), issue_link(base_url, problems[0].first.id), footer=FOOTER
        )
    items: tuple[ItemGroup, ...] = ()
    if base_url is not None:
        items = (
            (
                "Problems",
                tuple(
                    Item(
                        problem.label,
                        _listed(problem.places()),
                        _count(problem),
                        issue_link(base_url, problem.first.id),
                    )
                    for problem in problems[:MAX_ISSUES]
                ),
            ),
        )
    return Message(title, tuple(sections), None, items=items, footer=FOOTER)


def where_of(place: AlertPlace) -> str:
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


def rollup_message(places: Sequence[AlertPlace], base_url: str | None) -> Message:
    """One message for every place the hourly cap held back, a line for each of at most twenty
    of their problems."""
    problems = problems_of(places)
    count = len(problems)
    sections: list[Section] = []
    for problem in problems[:MAX_PLACES]:
        line = f"{_listed(problem.places())}: {problem.label}"
        if len(problem.members) > 1:
            line += f" ({_count(problem)})"
        sections.append(Section(None, line, True))
    if count > MAX_PLACES:
        more = count - MAX_PLACES
        sections.append(
            Section(None, f"And {more} more {'problem' if more == 1 else 'problems'}.", False)
        )
    link = None if base_url is None else f"{base_url}/issues"
    problems_word = "problem" if count == 1 else "problems"
    return Message(
        f"{count} more {problems_word} in the last hour", tuple(sections), link, footer=FOOTER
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
    # The stories each of its issues is a member of at its present onset: one incident, whichever
    # place or topic its members have.
    stories: dict[int, set[int]] = field(default_factory=dict)

    def links(self) -> list[tuple[str, str]]:
        """What joins it to other places in one message: its topics and its issues' stories."""
        held = {story for issue in self.issues for story in self.stories.get(issue.id, ())}
        return sorted(
            [("topic", topic) for topic in self.topics] + [("story", str(story)) for story in held]
        )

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


def _merge(places: list[_Place]) -> list[_Group]:
    """The places joined, directly or through a chain, by a topic or a story their issues share,
    each group
    in the order its first place came and its places in theirs: the queue's order, hard rules
    first, so that a merged message never buries one."""
    parent = list(range(len(places)))

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    first_with: dict[tuple[str, str], int] = {}
    for n, place in enumerate(places):
        for link in place.links():
            other = first_with.setdefault(link, n)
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


async def plan_alerts(
    engine: AsyncEngine, now_ms: int, *, quiet_ms: int | None = None
) -> AlertTally:
    """Turn the alerts waiting in the queue into messages, in one transaction. Never raises: a
    failure is a sentence in the tally's errors, and the queue is left for the next pass.

    Quiet hours hold an alert while they end after `quiet_ms`, the time the pass judged what had
    stopped by, which is `now_ms` when it is not given."""
    try:
        async with _write_locked(engine) as conn:
            return await _plan(conn, now_ms, now_ms if quiet_ms is None else quiet_ms)
    except Exception as exc:
        return AlertTally(errors=(f"Alerts could not be planned. {_unexpected(exc)}",))


async def _plan(conn: AsyncConnection, now_ms: int, quiet_ms: int) -> AlertTally:
    settings = await get_notification_settings(conn)
    channels = await channels_for(conn, "alert")
    # First, so that what a window's message takes is gone from the queue read below and the
    # message counts against the hour before anything else.
    settled, settle_dropped = await _settle(conn, now_ms, settings, channels)
    dropped_net, drop_dropped = await _tell_drops(conn, now_ms, quiet_ms, settings, channels)
    settled += dropped_net
    settle_dropped += drop_dropped
    # What the owner's timed watches make due joins the queue before it is read, to be planned,
    # held and capped as any alert is.
    await watches.sweep(conn, now_ms)
    places, dropped = await _read_queue(conn, now_ms, quiet_ms=quiet_ms)
    if dropped:
        await _dequeue(conn, dropped)
    dropped_count = settle_dropped + len(dropped)
    if not places:
        # Last, so that what a first read found and the queue alerts on is told once, by its alert.
        looked = await _first_looks(conn, now_ms, settings, channels)
        return AlertTally(messages=settled + looked, dropped=dropped_count)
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
        # Then each issue of a story that an alert in the cool-down already told: it is the same
        # incident, so it joins that message rather than making another.
        for place in list(places):
            for issue in list(place.issues):
                notification_id = await _story_cooling(
                    conn, sorted(place.stories.get(issue.id, ())), since
                )
                if notification_id is None:
                    continue
                await _attach(conn, notification_id, [issue.id])
                cool_down += 1
                place.issues.remove(issue)
            if not place.issues:
                places.remove(place)
    # Merged before the held and fresh are told apart, so that a place sharing a topic with a held
    # one goes in the roll-up with it rather than ahead of it.
    groups = _merge(places)
    room = settings.alerts_per_hour - await _sent_in_hour(conn, now_ms)
    held = [group for group in groups if group.held]
    fresh = sorted((group for group in groups if not group.held), key=lambda g: g.order)
    messages = settled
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
    messages += await _first_looks(conn, now_ms, settings, channels)
    return AlertTally(messages, cool_down, len(held_places), dropped_count)


async def _settle(
    conn: AsyncConnection, now_ms: int, settings: NotificationSettings, channels: Sequence[int]
) -> tuple[int, int]:
    """Each window past its end and grace told in one message when it held an alert back, with
    the alerts it held that still stand; the messages made and the issues dropped."""
    # Imported here because the message is built from this module's pieces.
    from panoptes.notify.maintenance import maintenance_message

    made = dropped_count = 0
    zone = digest_zone_or_utc(settings)
    for window_id in await due_windows(conn, now_ms):
        window = await settle_counts(conn, window_id)
        # With its sources gone there is nothing to name; what it held goes out on its own.
        if window.would_alert == 0 or not window.events:
            await mark_settled(conn, window_id, now_ms, None)
            continue
        # Left for a pass with room; past its limit and grace its alerts go out as any other.
        if settings.alerts_per_hour - await _sent_in_hour(conn, now_ms) <= 0:
            continue
        places, dropped = await _read_queue(conn, now_ms, window_id=window_id)
        if dropped:
            await _dequeue(conn, dropped)
        dropped_count += len(dropped)
        # Once its hold has lapsed, what it held has gone out on its own, and a summary now would
        # only repeat those alerts.
        if not places and now_ms >= window.limit_ms + GRACE_MS:
            await mark_settled(conn, window_id, now_ms, None)
            continue
        message = maintenance_message(
            window, [place.shown() for place in places], settings.base_url, zone=zone
        )
        notification_id = await _notify(
            conn, message, now_ms, channels, places, source_id=None, stream_id=None
        )
        await mark_settled(conn, window_id, now_ms, notification_id)
        made += 1
    return made, dropped_count


async def _tell_drops(
    conn: AsyncConnection,
    now_ms: int,
    judged_ms: int,
    settings: NotificationSettings,
    channels: Sequence[int],
) -> tuple[int, int]:
    """One message for each drop of the network, in place of the alerts it holds: once every host
    is back, or once they have been away as long as a host may be before it is called out of
    reach. When the drop settles, what is still going is let out as an ordinary alert and the rest
    joins the message. The messages made and the issues dropped."""
    # Imported here because the message is built from this module's pieces.
    from panoptes.notify.drops import drop_message

    made = dropped_count = 0
    patience_ms = (await get_pipeline_settings(conn)).unreachable_after_minutes * _MINUTE_MS
    for drop in await drops.unsettled(conn):
        due = judged_ms >= until(drop.start_ms, drop.end_ms)
        tell = due or drop.end_ms is not None or judged_ms - drop.start_ms >= patience_ms
        if not tell:
            continue
        # Quiet hours hold what they would have held, drop or no drop.
        places, dropped = await _read_queue(
            conn, now_ms, drop_story=drop.story_id, quiet_ms=judged_ms
        )
        if dropped:
            await _dequeue(conn, dropped)
        dropped_count += len(dropped)
        ids = [issue_id for place in places for issue_id in place.ids()]
        after_ms = judged_ms - LATELY_MS if drop.end_ms is None else drop.end_ms + STOPPED_MS
        going = await drops.going(conn, ids, after_ms) if due else set()
        if drop.notified:
            if due:
                await _let_out(conn, drop, ids, going)
        elif places and settings.alerts_per_hour - await _sent_in_hour(conn, now_ms) > 0:
            began, _ = await drops.counts(conn, drop.story_id)
            message = drop_message(
                drop,
                [place.shown() for place in places],
                began,
                settings.base_url,
                going=going if due else None,
            )
            notification_id = await create_notification(
                conn,
                "alert",
                message,
                now_ms=now_ms,
                channels=channels,
                source_id=None,
                stream_id=None,
                issues=dict.fromkeys(ids, "sent"),
            )
            await drops.mark_told(conn, drop.id, notification_id)
            made += 1
            if due:
                # The message says itself what is still going, so nothing follows it.
                await _dequeue(conn, ids)
                await _end_quiet(conn, ids)
        # With no room under the hourly cap by then, its alerts go out as any others do.
        if due:
            await drops.settle_due(conn, [drop.id], now_ms)
    await drops.settle_lapsed(conn, judged_ms)
    return made, dropped_count


async def _let_out(
    conn: AsyncConnection, drop: drops.DropView, ids: Sequence[int], going: set[int]
) -> None:
    """Take from the queue what the drop's message told and has stopped, and leave the rest to
    alert as usual: what is still going, what the message never named, and what began again since
    it was made, as a host it may have called back does when it is lost once more."""
    i, n, ni = issues.c, notifications.c, notification_issues.c
    told = set(
        await conn.scalars(
            select(i.id)
            .join(notification_issues, ni.issue_id == i.id)
            .join(notifications, n.id == ni.notification_id)
            .where(
                i.id.in_(ids),
                n.id == await drops.told_by(conn, drop.id),
                i.onset_ms <= n.created_ms,
                # That a host is away is what the message said of it, for as long as it is.
                or_(i.key == drops.UNREACHABLE_KEY, i.id.not_in(going)),
            )
        )
    )
    if told:
        await _dequeue(conn, sorted(told))
        await _end_quiet(conn, sorted(told))


async def _first_looks(
    conn: AsyncConnection, now_ms: int, settings: NotificationSettings, channels: Sequence[int]
) -> int:
    """Each host's first look that is due, while the hour has room and a channel takes alerts;
    one left over waits for a pass with room, and every one for a channel, so that a first look
    made while the owner is still setting the hub up is not spent on nobody. It names no issue as
    alerted, so that it holds back no alert by the cool-down and counts as no delivered alert for
    learning. The messages made."""
    # Imported here because the message is built from this module's pieces.
    from panoptes.notify.first_look import first_look_message

    if not channels:
        return 0
    made = 0
    for source_id in await due_first_looks(conn, now_ms):
        if settings.alerts_per_hour - await _sent_in_hour(conn, now_ms) <= 0:
            break
        look = await read_first_look(conn, source_id, now_ms)
        if look is None:
            continue
        await create_notification(
            conn,
            "alert",
            first_look_message(look, settings.base_url),
            now_ms=now_ms,
            channels=channels,
            source_id=source_id,
            stream_id=None,
        )
        await mark_first_look(conn, source_id, now_ms)
        made += 1
    return made


def digest_zone_or_utc(settings: NotificationSettings) -> tzinfo:
    # The setting is checked when it is written, but the zones on the machine can change under
    # it with an upgrade, and a zone that cannot be read must never keep every alert waiting.
    try:
        return digest_zone(settings.digest_timezone)
    except KeyError, ValueError, OSError:
        return UTC


async def _read_queue(
    conn: AsyncConnection,
    now_ms: int,
    *,
    window_id: int | None = None,
    drop_story: int | None = None,
    quiet_ms: int | None = None,
) -> tuple[list[_Place], list[int]]:
    """The waiting issues by place, in the order a message lists them, and those to drop; with
    `window_id`, only those that window links, whether or not it is settled, and quiet hours hold
    none of them, since a window's link clears an issue's quiet hours. With `drop_story`, only
    those of that drop of the network, which every other read leaves waiting."""
    q, i = alert_queue.c, issues.c
    unsettled: set[int] = set()
    if window_id is None:
        unsettled = {r.id for r in await conn.execute(unsettled_windows(now_ms))}
    query = (
        select(
            q.issue_id,
            q.queued_ms,
            q.held_since_ms,
            q.why,
            i.source_id,
            i.stream_id,
            i.title,
            i.kind,
            i.key,
            i.status,
            i.severity,
            i.muted_until_ms,
            i.verdict,
            i.topic,
            i.maintenance_id,
            i.quiet_hours_id,
            i.quiet_until_ms,
            watches.through_quiet().label("through_quiet"),
            watches.still_due().label("still_due"),
            watches.sent_this_time().label("sent_this_time"),
            i.episode_started_ms,
            i.last_seen_ms,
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
    if window_id is not None:
        query = query.where(i.maintenance_id == window_id)
    if drop_story is None:
        query = query.where(i.id.not_in(drops.holding(now_ms)))
    else:
        query = query.where(in_story(drop_story))
    rows = await conn.execute(query)
    found_rows = list(rows)
    observed = {row.issue_id: row.key for row in found_rows if row.kind == "observation"}
    often = await spells.last_day(conn, observed, now_ms)
    places: dict[tuple[int, int | None], _Place] = {}
    dropped: list[int] = []
    for row in found_rows:
        # One a watch queued goes by the watch, which may alert what the verdict kept in the
        # digest, and lets go once the watch is removed or quietened.
        wanted = row.still_due if row.why else row.severity == Severity.ALERT
        if (row.muted_until_ms or 0) > now_ms or not wanted or row.status == Status.RESOLVED:
            dropped.append(row.issue_id)
            continue
        # Left in the queue as it is, neither held nor dropped, while its window is open; past the
        # window's limit and grace it is an ordinary alert again, settled or not.
        if row.maintenance_id in unsettled:
            continue
        # Left in the queue in the same way until its quiet hours end, unless the owner watches it
        # through them.
        if (
            not row.through_quiet
            and quiet_ms is not None
            and row.quiet_hours_id is not None
            and row.quiet_until_ms is not None
            and row.quiet_until_ms > quiet_ms
        ):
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
        alert = _alert_issue(row.issue_id, row.title, row.verdict, row.topic)
        going_ms = (row.last_seen_ms if row.why == "lasts" else now_ms) - row.episode_started_ms
        place.issues.append(
            replace(
                alert,
                episodes=often.get(row.issue_id),
                again=watches.why_words(row.why, going_ms, row.sent_this_time or 0),
            )
        )
        # Lowered by SQLite, as the folds compare topics, so that both agree on what is shared.
        if row.topic_key and not row.source_wide:
            place.topics.add(row.topic_key)
    found = list(places.values())
    stories = await _stories(conn, [issue.id for place in found for issue in place.issues])
    for place in found:
        place.stories = {
            issue.id: stories[issue.id] for issue in place.issues if issue.id in stories
        }
    return found, dropped


def _alert_issue(issue_id: int, title: str, verdict: object, topic: str | None) -> AlertIssue:
    body = verdict if isinstance(verdict, dict) else {}

    def text(name: str) -> str:
        value = body.get(name)
        return value if isinstance(value, str) else ""

    return AlertIssue(
        issue_id, text("summary") or title, text("cause"), text("next_step"), topic or None
    )


def _of_no_drop() -> ColumnElement[bool]:
    # A drop's message names places that were only cut off, so what is still wrong at one of them
    # once the network is back has not been told, and must not be taken for a repeat.
    d = network_drops.c
    return notifications.c.id.not_in(
        select(d.notification_id).where(d.notification_id.is_not(None))
    )


async def _cooling(conn: AsyncConnection, place: _Place, since_ms: int) -> int | None:
    """The latest alert message made after `since_ms` that already names this place.

    A topic never cools a place on its own: it is the model's, and a log line in one stream can
    steer it to a generic one that another stream's problem, a hard rule's too, then takes. Places
    sharing a topic in the same pass are merged into one message, which names every one of them.
    """
    n, ni = notifications.c, notification_issues.c
    found = await conn.execute(
        select(n.id)
        .join(notification_issues, ni.notification_id == n.id)
        .join(issues, issues.c.id == ni.issue_id)
        .where(n.kind == "alert", n.created_ms > since_ms, place.where, _of_no_drop())
        .order_by(n.created_ms.desc(), n.id.desc())
        .limit(1)
    )
    notification_id = found.scalar()
    return None if notification_id is None else int(notification_id)


async def _story_cooling(
    conn: AsyncConnection, story_ids: Sequence[int], since_ms: int
) -> int | None:
    """The latest alert message made after `since_ms` that names a member of one of the stories."""
    if not story_ids:
        return None
    n, ni, sm = notifications.c, notification_issues.c, story_members.c
    found = await conn.execute(
        select(n.id)
        .join(notification_issues, ni.notification_id == n.id)
        .join(story_members, sm.issue_id == ni.issue_id)
        .where(
            n.kind == "alert",
            n.created_ms > since_ms,
            sm.story_id.in_(story_ids),
            _of_no_drop(),
        )
        .order_by(n.created_ms.desc(), n.id.desc())
        .limit(1)
    )
    notification_id = found.scalar()
    return None if notification_id is None else int(notification_id)


async def _stories(conn: AsyncConnection, issue_ids: Sequence[int]) -> dict[int, set[int]]:
    """The stories each issue is a member of at its present onset."""
    sm = story_members.c
    rows = await conn.execute(
        select(sm.issue_id, sm.story_id)
        .join(issues, and_(issues.c.id == sm.issue_id, issues.c.onset_ms == sm.onset_ms))
        .where(sm.issue_id.in_(issue_ids))
    )
    found: dict[int, set[int]] = {}
    for row in rows:
        found.setdefault(row.issue_id, set()).add(row.story_id)
    return found


async def _attach(conn: AsyncConnection, notification_id: int, issue_ids: Sequence[int]) -> None:
    await conn.execute(
        sqlite_insert(notification_issues).on_conflict_do_nothing(),
        [
            {"notification_id": notification_id, "issue_id": issue_id, "role": "cool_down"}
            for issue_id in issue_ids
        ],
    )
    await _dequeue(conn, issue_ids)
    await _end_quiet(conn, issue_ids)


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
) -> int | None:
    ids = [issue_id for place in places for issue_id in place.ids()]
    notification_id = await create_notification(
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
    await _end_quiet(conn, ids)
    return notification_id


async def _hold(conn: AsyncConnection, issue_ids: Sequence[int], now_ms: int) -> None:
    q = alert_queue.c
    await conn.execute(
        update(alert_queue)
        .where(q.issue_id.in_(issue_ids), q.held_since_ms.is_(None))
        .values(held_since_ms=now_ms)
    )


async def _end_quiet(conn: AsyncConnection, issue_ids: Sequence[int]) -> None:
    # Its alert told, the hours have no more to hold or to credit, even for a source the pass
    # could not read when they ended.
    await conn.execute(
        update(issues)
        .where(issues.c.id.in_(issue_ids), issues.c.quiet_hours_id.is_not(None))
        .values(quiet_hours_id=None, quiet_until_ms=None)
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
