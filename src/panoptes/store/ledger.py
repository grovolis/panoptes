"""Every standing change to how Panoptes judges, the owner's and its own, newest first: the
ignore rules, the facts, the quiet hours, the stream pins, the routines and the watches as they
are now, and the rules and facts a suggestion removed. Each says who made it and what it has
done since, counted from what is stored. Nothing here claims a cause: a row with nothing
countable has no counts, and none says that alerts fell because of it."""

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    facts,
    ignore_rules,
    issue_events,
    issues,
    quiet_hours,
    routines,
    sources,
    stream_changes,
    streams,
    suggestions,
    watches,
)
from panoptes.pipeline.lifecycle import Status as IssueStatus
from panoptes.store.quiet_hours import clock_of, day_names
from panoptes.store.routines import MISSED
from panoptes.store.suggestions import PANOPTES, Status
from panoptes.store.views import Ref

MAX_PAGE = 50
# The most read of each kind, the newest; far above what a small setup holds.
_MOST = 500

OWNER = "owner"
# A suggestion the owner accepted.
ACCEPTED = "accepted"
TRIAL = "trial"

_REMOVALS = {"stale_rule": "rule_removed", "stale_fact": "fact_removed"}
# The kinds whose acceptance pins a stream, and the one that sets its quiet hours.
_PINNING = ("calibration", "reflection")
_HOURS = "quiet_hours"
_RANK = {"ignore": 0, "digest": 1, "alert": 2}


@dataclass(frozen=True)
class Entry:
    kind: str
    at_ms: int
    # `owner`, `accepted` for a suggestion the owner accepted, `panoptes` for a change it made
    # alone and has kept, or `trial` for one it made alone and has not yet kept.
    by: str
    source: Ref | None
    stream: Ref | None
    # What the change is, in the store's own values; the page words them. A rule's value, a
    # fact's text and a routine's name are the owner's or from a log, and are shown as text.
    what: dict[str, Any]
    # What it has done since, by name; empty where nothing can be counted.
    since: dict[str, int | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Ledger:
    entries: list[Entry]
    total: int


@dataclass(frozen=True)
class _Names:
    sources: dict[int, str]
    # Stream id to its name and its source's id.
    streams: dict[int, tuple[str, int]]

    def source(self, source_id: int | None) -> Ref | None:
        if source_id is None or source_id not in self.sources:
            return None
        return Ref(source_id, self.sources[source_id])

    def stream(self, stream_id: int | None) -> Ref | None:
        if stream_id is None or stream_id not in self.streams:
            return None
        return Ref(stream_id, self.streams[stream_id][0])

    def place(self, source_id: int | None, stream_id: int | None) -> tuple[Ref | None, Ref | None]:
        """The source and stream a row is about; a stream brings its source with it."""
        if stream_id is not None and stream_id in self.streams:
            source_id = self.streams[stream_id][1]
        return self.source(source_id), self.stream(stream_id)


async def _names(conn: AsyncConnection) -> _Names:
    held_sources = {
        row.id: row.name for row in await conn.execute(select(sources.c.id, sources.c.name))
    }
    held_streams = {
        row.id: (row.name, row.source_id)
        for row in await conn.execute(select(streams.c.id, streams.c.name, streams.c.source_id))
    }
    return _Names(held_sources, held_streams)


async def _deciders(conn: AsyncConnection) -> dict[tuple[str, int], str]:
    """Who accepted the latest suggestion that pinned each stream or set its quiet hours."""
    s = suggestions.c
    rows = await conn.execute(
        select(s.kind, s.stream_id, s.decided_by)
        .where(
            s.status == Status.ACCEPTED,
            s.kind.in_((*_PINNING, _HOURS)),
            s.stream_id.is_not(None),
        )
        .order_by(s.decided_ms, s.id)
    )
    found: dict[tuple[str, int], str] = {}
    for row in rows:
        group = _HOURS if row.kind == _HOURS else "pin"
        found[(group, row.stream_id)] = PANOPTES if row.decided_by == PANOPTES else ACCEPTED
    return found


def _by(origin: str | None, decided: str | None) -> str:
    if origin == TRIAL:
        return TRIAL
    if origin == "suggestion":
        return decided or ACCEPTED
    return OWNER


async def _rules(conn: AsyncConnection, names: _Names) -> list[Entry]:
    r = ignore_rules.c
    rows = await conn.execute(
        select(r.kind, r.stream_id, r.value, r.note, r.created_ms, r.matches, r.last_matched_ms)
        .order_by(r.created_ms.desc(), r.id.desc())
        .limit(_MOST)
    )
    found = []
    for row in rows:
        source, stream = names.place(None, row.stream_id)
        found.append(
            Entry(
                "rule",
                row.created_ms,
                OWNER,
                source,
                stream,
                {"rule": row.kind, "value": row.value, "note": row.note},
                {"matches": row.matches, "last_matched_ms": row.last_matched_ms},
            )
        )
    return found


async def _facts(conn: AsyncConnection, names: _Names) -> list[Entry]:
    f = facts.c
    rows = await conn.execute(
        select(f.source_id, f.stream_id, f.text, f.created_ms, f.origin, f.uses, f.last_used_ms)
        .order_by(f.created_ms.desc(), f.id.desc())
        .limit(_MOST)
    )
    found = []
    for row in rows:
        source, stream = names.place(row.source_id, row.stream_id)
        found.append(
            Entry(
                "fact",
                row.created_ms,
                # A fact is never made without the owner.
                _by(row.origin, ACCEPTED),
                source,
                stream,
                {"text": row.text},
                {"uses": row.uses, "last_used_ms": row.last_used_ms},
            )
        )
    return found


async def _hours(
    conn: AsyncConnection, names: _Names, deciders: dict[tuple[str, int], str]
) -> list[Entry]:
    q = quiet_hours.c
    rows = await conn.execute(
        select(quiet_hours).order_by(q.created_ms.desc(), q.id.desc()).limit(_MOST)
    )
    found = []
    for row in rows:
        source, stream = names.place(row.source_id, row.stream_id)
        decided = None if row.stream_id is None else deciders.get((_HOURS, row.stream_id))
        found.append(
            Entry(
                "quiet_hours",
                row.created_ms,
                _by(row.origin, decided),
                source,
                stream,
                {
                    "days": list(day_names(row.weekdays)),
                    "start": clock_of(row.start_minute),
                    "minutes": row.minutes,
                },
                {"held": row.held, "stopped": row.stopped},
            )
        )
    return found


async def _counted(conn: AsyncConnection, statement: Any) -> dict[int, int]:
    return {row[0]: int(row[1]) for row in await conn.execute(statement)}


async def _pins(
    conn: AsyncConnection, names: _Names, deciders: dict[tuple[str, int], str]
) -> list[Entry]:
    s, c, i, e = streams.c, stream_changes.c, issues.c, issue_events.c
    pinned_at = (
        select(c.stream_id, func.max(c.at_ms).label("at_ms"))
        .where(c.kind == "pinned")
        .group_by(c.stream_id)
        .subquery()
    )
    rows = list(
        await conn.execute(
            select(s.id, s.pin, s.pin_origin, s.first_seen_ms, pinned_at.c.at_ms)
            .outerjoin(pinned_at, pinned_at.c.stream_id == s.id)
            .where(s.pin.is_not(None), s.gone.is_(False))
            .limit(_MOST)
        )
    )
    quieter = [row.id for row in rows if row.pin in ("digest", "ignore")]
    held: dict[int, int] = {}
    worse: dict[int, int] = {}
    if quieter:
        base = func.json_extract(i.verdict, "$.base")
        # Open issues the stream's pin is holding below what they were judged: no pin of their
        # own, a stored severity that is the pin's, and a verdict that said more.
        held = await _counted(
            conn,
            select(i.stream_id, func.count())
            .join(streams, s.id == i.stream_id)
            .where(
                i.stream_id.in_(quieter),
                i.status != str(IssueStatus.RESOLVED),
                i.pin.is_(None),
                i.severity == s.pin,
                base.in_(tuple(_RANK)),
                base != s.pin,
                (base == "alert") | (s.pin == "ignore"),
            )
            .group_by(i.stream_id),
        )
        worse = await _counted(
            conn,
            select(i.stream_id, func.count())
            .select_from(issue_events)
            .join(issues, i.id == e.issue_id)
            .join(streams, s.id == i.stream_id)
            .outerjoin(pinned_at, pinned_at.c.stream_id == s.id)
            .where(
                i.stream_id.in_(quieter),
                e.type == "escalated",
                e.at_ms >= func.coalesce(pinned_at.c.at_ms, s.first_seen_ms),
            )
            .group_by(i.stream_id),
        )
    found = []
    for row in rows:
        source, stream = names.place(None, row.id)
        since: dict[str, int | None] = {}
        if row.pin in ("digest", "ignore"):
            since = {"held": held.get(row.id, 0), "escalated": worse.get(row.id, 0)}
        found.append(
            Entry(
                "pin",
                # A pin from before changes to a stream were recorded has only the stream's age.
                row.at_ms if row.at_ms is not None else row.first_seen_ms,
                _by(row.pin_origin, deciders.get(("pin", row.id))),
                source,
                stream,
                {"pin": row.pin},
                since,
            )
        )
    return found


async def _routines(conn: AsyncConnection, names: _Names) -> list[Entry]:
    r, s = routines.c, suggestions.c
    rows = list(
        await conn.execute(
            select(r.id, r.source_id, r.stream_id, r.name, r.created_ms, r.origin, s.decided_by)
            .outerjoin(suggestions, s.id == r.suggestion_id)
            .order_by(r.created_ms.desc(), r.id.desc())
            .limit(_MOST)
        )
    )
    keys = {f"obs:{MISSED}:{row.id}": row.id for row in rows}
    missed: dict[int, int] = {}
    if keys:
        i, e = issues.c, issue_events.c
        counted = await conn.execute(
            select(i.key, func.count())
            .select_from(issue_events)
            .join(issues, i.id == e.issue_id)
            # Each beginning of the observation is one run that did not come.
            .where(i.key.in_(list(keys)), e.type.in_(("created", "returned")))
            .group_by(i.key)
        )
        missed = {keys[key]: int(n) for key, n in counted}
    found = []
    for row in rows:
        source, stream = names.place(row.source_id, row.stream_id)
        decided = PANOPTES if row.decided_by == PANOPTES else ACCEPTED
        found.append(
            Entry(
                "routine",
                row.created_ms,
                _by(row.origin, decided),
                source,
                stream,
                {"name": row.name},
                {"missed": missed.get(row.id, 0)},
            )
        )
    return found


async def _watches(conn: AsyncConnection, names: _Names) -> list[Entry]:
    w = watches.c
    rows = await conn.execute(
        select(
            w.scope, w.source_id, w.stream_id, w.title, w.loud, w.cadence, w.created_ms, w.origin
        )
        .order_by(w.created_ms.desc(), w.id.desc())
        .limit(_MOST)
    )
    found = []
    for row in rows:
        source, stream = names.place(row.source_id, row.stream_id)
        found.append(
            Entry(
                "watch",
                row.created_ms,
                # A watch is never made without the owner.
                _by(row.origin, ACCEPTED),
                source,
                stream,
                # The title is an issue's, a topic or a service's name, shown as text.
                {"scope": row.scope, "title": row.title, "loud": row.loud, "cadence": row.cadence},
            )
        )
    return found


async def _removed(conn: AsyncConnection, names: _Names) -> list[Entry]:
    s = suggestions.c
    rows = await conn.execute(
        select(s.kind, s.title, s.decided_ms, s.decided_by, s.source_id, s.stream_id)
        .where(and_(s.status == Status.ACCEPTED, s.kind.in_(tuple(_REMOVALS))))
        .order_by(s.decided_ms.desc(), s.id.desc())
        .limit(_MOST)
    )
    found = []
    for row in rows:
        source, stream = names.place(row.source_id, row.stream_id)
        found.append(
            Entry(
                _REMOVALS[row.kind],
                row.decided_ms,
                PANOPTES if row.decided_by == PANOPTES else ACCEPTED,
                source,
                stream,
                # The suggestion's own title, which names the rule or quotes the fact.
                {"title": row.title},
            )
        )
    return found


async def read_ledger(
    conn: AsyncConnection, *, offset: int = 0, limit: int = MAX_PAGE, kinds: Collection[str] = ()
) -> Ledger:
    """A page of the ledger, the newest change first, and how many there are in all."""
    names = await _names(conn)
    deciders = await _deciders(conn)
    entries = [
        *await _rules(conn, names),
        *await _facts(conn, names),
        *await _hours(conn, names, deciders),
        *await _pins(conn, names, deciders),
        *await _routines(conn, names),
        *await _watches(conn, names),
        *await _removed(conn, names),
    ]
    if kinds:
        entries = [entry for entry in entries if entry.kind in kinds]
    # The newest first; among changes of one moment, in the order of their kinds above.
    entries.sort(key=lambda entry: -entry.at_ms)
    page = entries[max(0, offset) : max(0, offset) + max(0, min(limit, MAX_PAGE))]
    return Ledger(page, len(entries))
