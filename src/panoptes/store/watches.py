"""The owner's watches: what they asked to hear about beyond what Panoptes would tell them by
itself, how loud, how wide, how often and why.

A watch only ever raises. It is a rung of the severity order (`triage/severity.py`) that
`store/triage.py` writes as SQL over the issue being judged, so that what a watch says is kept with
every verdict and the moment a watch changes, without another triage. Making one sends nothing at
once: the owner is looking at the issue, and the watch is about what comes next.

A watch matches by value, never by an issue's id, so that a pattern housekeeping deleted and later
found again is watched as before. The reason is the owner's own words, checked as a fact's text is
since a later step may send it to a model, and shown as text."""

from dataclasses import dataclass
from string import ascii_lowercase, ascii_uppercase
from typing import Any

from sqlalchemy import (
    and_,
    cast,
    delete,
    exists,
    func,
    insert,
    literal,
    not_,
    or_,
    select,
    true,
    union_all,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import (
    alert_queue,
    issues,
    notification_issues,
    notifications,
    sources,
    streams,
    watches,
)
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.redact import Redactor
from panoptes.store.buckets import source_wide
from panoptes.store.facts import cleaned
from panoptes.store.triage import refresh_severity, watch_matches
from panoptes.triage.severity import SWEPT as HELD

ISSUE = "issue"
TOPIC_HOST = "topic_host"
TOPIC = "topic"
STREAM = "stream"
SCOPES = (ISSUE, TOPIC_HOST, TOPIC, STREAM)

LOUDNESS = ("alert", "digest")
CADENCES = ("once", "back", "again", "lasts", "escalate")
# The choices of how long each timed cadence waits, in minutes: a short list, so that the sheet
# is a choice and not a form.
EVERY: dict[str, tuple[int, ...]] = {
    "again": (60, 120, 360, 720, 1440),
    "lasts": (15, 30, 60),
    "escalate": (60, 120, 360, 720, 1440),
}

OWNER = "owner"
SUGGESTION = "suggestion"

MAX_REASON = 500
_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)
# Far above what anyone keeps; a watch is read with every verdict.
MAX_WATCHES = 200

NOT_OFFERED = "This issue cannot be watched that way."
BAD_CHOICE = "Choose how loud and how often."
REASON_TOO_LONG = f"A reason can be at most {MAX_REASON} characters."
REASON_SECRET = (
    "This reason holds what looks like a key or a secret, so it was not saved. Remove it first."  # noqa: S105  (a sentence)
)
FULL = f"There are already {MAX_WATCHES} watches. Remove one first."


@dataclass(frozen=True)
class Choice:
    """What the owner chose, beyond how wide: everything a watch's sheet can change later."""

    loud: str
    cadence: str
    every_minutes: int | None = None
    through_quiet: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class Option:
    """A way an issue can be watched: its scope, and what the watch would be called."""

    scope: str
    title: str


@dataclass(frozen=True)
class Way:
    """One of the ways an issue can be watched, with exactly what a watch made so would match."""

    title: str
    matches: dict[str, Any]


@dataclass(frozen=True)
class Watch:
    id: int
    scope: str
    title: str
    source_id: int | None
    host: str | None
    stream_id: int | None
    service: str | None
    topic: str | None
    loud: str
    cadence: str
    every_minutes: int | None
    through_quiet: bool
    reason: str | None
    origin: str
    from_issue_id: int | None
    created_ms: int
    changed_ms: int


def kept_reason(reason: str | None) -> str | None:
    """The reason as it is kept: tidied, and None when nothing is left."""
    if reason is None:
        return None
    return cleaned(reason) or None


def choice_problem(choice: Choice) -> str | None:
    """What is wrong with a choice short of the stored keys, which only the database can be
    searched for: a sentence that never repeats the reason."""
    if choice.loud not in LOUDNESS or choice.cadence not in CADENCES:
        return BAD_CHOICE
    allowed = EVERY.get(choice.cadence)
    if (choice.every_minutes is None) != (allowed is None):
        return BAD_CHOICE
    if allowed is not None and choice.every_minutes not in allowed:
        return BAD_CHOICE
    reason = kept_reason(choice.reason)
    if reason is not None:
        if len(reason) > MAX_REASON:
            return REASON_TOO_LONG
        if Redactor().redact(reason) != reason:
            return REASON_SECRET
    return None


async def _issue(conn: AsyncConnection, issue_id: int) -> Any:
    i = issues.c
    return (
        await conn.execute(
            select(
                i.id,
                i.source_id,
                i.stream_id,
                i.kind,
                i.key,
                i.title,
                i.topic,
                source_wide(i).label("source_wide"),
                streams.c.name.label("stream_name"),
            )
            .outerjoin(streams, streams.c.id == i.stream_id)
            .where(i.id == issue_id)
        )
    ).first()


def _options(issue: Any) -> list[Option]:
    # An issue is named as the app names it: by its topic where a model gave it one, else by its
    # pattern.
    found = [Option(ISSUE, issue.topic or issue.title)]
    # A source's own observations keep a topic of their own, which merges never touch.
    if issue.topic and not issue.source_wide:
        found += [Option(TOPIC_HOST, issue.topic), Option(TOPIC, issue.topic)]
    if issue.stream_id is not None:
        found.append(Option(STREAM, issue.stream_name))
    return found


async def options(conn: AsyncConnection, issue_id: int) -> list[Option] | None:
    """The ways an issue can be watched, or None when there is no such issue."""
    issue = await _issue(conn, issue_id)
    return None if issue is None else _options(issue)


def _matched_by(issue: Any, scope: str) -> dict[str, Any]:
    if scope == ISSUE:
        return {
            "source_id": issue.source_id,
            "stream_id": issue.stream_id,
            "kind": issue.kind,
            "key": issue.key,
        }
    if scope == TOPIC_HOST:
        return {"source_id": issue.source_id, "topic": issue.topic}
    if scope == TOPIC:
        return {"topic": issue.topic}
    return {"source_id": issue.source_id, "stream_id": issue.stream_id}


async def way(conn: AsyncConnection, issue_id: int, scope: str) -> Way | None:
    """What a watch of `scope` made from the issue would match, or None when the issue is gone or
    cannot be watched that way."""
    issue = await _issue(conn, issue_id)
    if issue is None:
        return None
    title = next((option.title for option in _options(issue) if option.scope == scope), None)
    return None if title is None else Way(title, _matched_by(issue, scope))


def _folded(value: Any) -> Any:
    # As SQLite's lower() folds it, which is ASCII alone.
    return value.translate(_LOWER) if isinstance(value, str) else value


def same_way(one: dict[str, Any], other: Any) -> bool:
    """Whether two watches of one scope would match the same issues: a topic in any case, as
    `watch_matches` reads it, and the rest exactly."""
    if not isinstance(other, dict) or one.keys() != other.keys():
        return False
    return all(
        _folded(value) == _folded(other[name]) if name == "topic" else value == other[name]
        for name, value in one.items()
    )


async def kept_as_loud(conn: AsyncConnection, scope: str, found: Way, loud: str) -> bool:
    """Whether a watch of exactly this width is kept that is as loud or louder from the start: one
    that alerts only after a while is in the digest until then."""
    w = watches.c
    same = [
        func.lower(w.topic) == func.lower(literal(value))
        if name == "topic"
        else w[name].is_not_distinct_from(value)
        for name, value in found.matches.items()
    ]
    at_once = and_(w.loud == "alert", w.cadence.not_in(HELD))
    louder = at_once if loud == "alert" else true()
    rows = await conn.execute(select(w.id).where(w.scope == scope, louder, *same).limit(1))
    return rows.first() is not None


async def full(conn: AsyncConnection) -> bool:
    return (await conn.scalar(select(func.count()).select_from(watches)) or 0) >= MAX_WATCHES


def _chosen(choice: Choice) -> dict[str, Any]:
    return {
        "loud": choice.loud,
        "cadence": choice.cadence,
        "every_minutes": choice.every_minutes,
        "through_quiet": choice.through_quiet,
        "reason": kept_reason(choice.reason),
    }


async def _open_matched(conn: AsyncConnection, watch_id: int) -> list[int]:
    """The issues not resolved that a watch matches, which a change to it judges again."""
    rows = await conn.execute(
        select(issues.c.id)
        .select_from(issues.join(watches, watch_matches()))
        .where(watches.c.id == watch_id, issues.c.status != str(Status.RESOLVED))
    )
    return list(rows.scalars())


async def make(
    conn: AsyncConnection,
    issue_id: int,
    scope: str,
    choice: Choice,
    now_ms: int,
    *,
    origin: str = OWNER,
) -> Watch | None:
    """Keep a watch made from an issue, and judge again what it matches; None when there is no
    such issue. Raises ValueError with a sentence for a scope the issue does not offer, a choice
    that is wrong, or one watch too many."""
    problem = choice_problem(choice)
    if problem is not None:
        raise ValueError(problem)
    issue = await _issue(conn, issue_id)
    if issue is None:
        return None
    offered = {option.scope: option for option in _options(issue)}
    if scope not in offered:
        raise ValueError(NOT_OFFERED)
    if await full(conn):
        raise ValueError(FULL)
    watch_id = (
        await conn.execute(
            insert(watches)
            .values(
                scope=scope,
                title=offered[scope].title,
                origin=origin,
                from_issue_id=issue_id,
                created_ms=now_ms,
                changed_ms=now_ms,
                **_matched_by(issue, scope),
                **_chosen(choice),
            )
            .returning(watches.c.id)
        )
    ).scalar_one()
    await refresh_severity(conn, await _open_matched(conn, watch_id))
    return await read(conn, watch_id)


async def make_on_stream(
    conn: AsyncConnection,
    stream_id: int,
    choice: Choice,
    now_ms: int,
    *,
    origin: str = SUGGESTION,
) -> Watch | None:
    """Keep a watch on everything a stream logs, made from no issue, as an accepted suggestion
    makes one; None when there is no such stream. Raises ValueError as `make` does."""
    problem = choice_problem(choice)
    if problem is not None:
        raise ValueError(problem)
    stream = (
        await conn.execute(
            select(streams.c.source_id, streams.c.name).where(streams.c.id == stream_id)
        )
    ).first()
    if stream is None:
        return None
    if await full(conn):
        raise ValueError(FULL)
    watch_id = (
        await conn.execute(
            insert(watches)
            .values(
                scope=STREAM,
                title=stream.name,
                origin=origin,
                source_id=stream.source_id,
                stream_id=stream_id,
                created_ms=now_ms,
                changed_ms=now_ms,
                **_chosen(choice),
            )
            .returning(watches.c.id)
        )
    ).scalar_one()
    await refresh_severity(conn, await _open_matched(conn, watch_id))
    return await read(conn, watch_id)


async def change(conn: AsyncConnection, watch_id: int, choice: Choice, now_ms: int) -> Watch | None:
    """Change how loud, how often and why, never how wide; None when there is no such watch.
    Raises ValueError with a sentence for a choice that is wrong."""
    problem = choice_problem(choice)
    if problem is not None:
        raise ValueError(problem)
    changed = await conn.execute(
        update(watches).where(watches.c.id == watch_id).values(changed_ms=now_ms, **_chosen(choice))
    )
    if not changed.rowcount:
        return None
    await refresh_severity(conn, await _open_matched(conn, watch_id))
    return await read(conn, watch_id)


async def remove(conn: AsyncConnection, watch_id: int) -> bool:
    """Remove a watch, and judge again what it matched without it."""
    matched = await _open_matched(conn, watch_id)
    removed = await conn.execute(delete(watches).where(watches.c.id == watch_id))
    if not removed.rowcount:
        return False
    await refresh_severity(conn, matched)
    return True


async def remove_unchanged(conn: AsyncConnection, watch_id: int) -> bool:
    """Remove a watch the owner has not changed since it was made; whether it was."""
    w = watches.c
    unchanged = await conn.scalar(
        select(w.id).where(w.id == watch_id, w.changed_ms == w.created_ms)
    )
    return unchanged is not None and await remove(conn, watch_id)


def _listed() -> Any:
    w = watches.c
    return (
        select(
            watches,
            sources.c.name.label("host"),
            streams.c.name.label("service"),
        )
        .outerjoin(sources, sources.c.id == w.source_id)
        .outerjoin(streams, streams.c.id == w.stream_id)
        .order_by(w.created_ms.desc(), w.id.desc())
    )


def _watch(row: Any) -> Watch:
    return Watch(
        id=row.id,
        scope=row.scope,
        title=row.title,
        source_id=row.source_id,
        host=row.host,
        stream_id=row.stream_id,
        service=row.service,
        topic=row.topic,
        loud=row.loud,
        cadence=row.cadence,
        every_minutes=row.every_minutes,
        through_quiet=bool(row.through_quiet),
        reason=row.reason,
        origin=row.origin,
        from_issue_id=row.from_issue_id,
        created_ms=row.created_ms,
        changed_ms=row.changed_ms,
    )


async def read(conn: AsyncConnection, watch_id: int) -> Watch | None:
    row = (await conn.execute(_listed().where(watches.c.id == watch_id))).first()
    return None if row is None else _watch(row)


async def listing(conn: AsyncConnection) -> list[Watch]:
    """Every watch, the newest first."""
    return [_watch(row) for row in await conn.execute(_listed())]


async def of_issue(conn: AsyncConnection, issue_id: int) -> list[Watch]:
    """The watches that match an issue as it is now."""
    rows = await conn.execute(
        _listed().where(
            exists().where(issues.c.id == issue_id, watch_matches()),
        )
    )
    return [_watch(row) for row in rows]


def through_quiet() -> Any:
    """Whether a watch that alerts and goes through quiet hours matches the issue in hand, as SQL
    over the issue's row. Read where alerts leave the queue, once a verdict has named the topic."""
    w = watches.c
    return exists().where(and_(watch_matches(), w.through_quiet, w.loud == "alert"))


_MINUTE_MS = 60_000
# The cadences the sweep after a pass alerts by, in the order it reads them; an issue already
# queued by one is not queued again by the next.
SWEPT = ("again", "escalate", "lasts")


def last_sent() -> Any:
    """When the issue in hand was last sent in an alert, as SQL over its row; null if never."""
    n, ni = notifications.c, notification_issues.c
    return (
        select(func.max(n.created_ms))
        .join(notification_issues, ni.notification_id == n.id)
        .where(ni.issue_id == issues.c.id, ni.role == "sent", n.kind == "alert")
        # Read inside a watch's EXISTS, two levels below the issue it is about.
        .correlate_except(notifications, notification_issues)
        .scalar_subquery()
    )


def sent_this_time() -> Any:
    """How many alerts the issue in hand was sent in since its episode began, as SQL."""
    n, ni = notifications.c, notification_issues.c
    return (
        select(func.count())
        .select_from(notification_issues.join(notifications, ni.notification_id == n.id))
        .where(
            ni.issue_id == issues.c.id,
            ni.role == "sent",
            n.kind == "alert",
            n.created_ms >= issues.c.episode_started_ms,
        )
        .correlate_except(notifications, notification_issues)
        .scalar_subquery()
    )


def _due(cadence: str, now_ms: int) -> Any:
    """Whether a watch of this cadence that alerts makes the issue in hand due, as SQL."""
    w, i = watches.c, issues.c
    every = w.every_minutes * _MINUTE_MS
    sent = last_sent()
    if cadence == "again":
        # Again while it goes on: alerted before, long enough ago, and seen since.
        when = and_(
            i.severity == "alert",
            sent.is_not(None),
            sent <= literal(now_ms) - every,
            i.last_seen_ms > sent,
        )
    else:
        # Once an episode: not yet alerted since it began.
        unsent = or_(sent.is_(None), sent < i.episode_started_ms)
        if cadence == "escalate":
            when = and_(unsent, i.episode_started_ms <= literal(now_ms) - every)
        else:
            when = and_(unsent, i.last_seen_ms - i.episode_started_ms >= every)
    return exists().where(
        watch_matches(), w.loud == "alert", w.cadence == cadence, w.every_minutes.is_not(None), when
    )


async def sweep(conn: AsyncConnection, now_ms: int) -> int:
    """Queue the issues a timed watch makes due now, each with the cadence that did; how many.
    Only an issue still going, not muted, not there before Panoptes watched and not already
    queued, so that what waits keeps its place and its reason."""
    i = issues.c
    queued = 0
    for cadence in SWEPT:
        due = select(i.id, literal(now_ms), literal(cadence)).where(
            i.status != str(Status.RESOLVED),
            not_(i.baseline),
            or_(i.muted_until_ms.is_(None), i.muted_until_ms <= now_ms),
            not_(exists().where(alert_queue.c.issue_id == i.id)),
            _due(cadence, now_ms),
        )
        result = await conn.execute(
            sqlite_insert(alert_queue)
            .from_select(["issue_id", "queued_ms", "why"], due)
            .on_conflict_do_nothing()
        )
        queued += max(result.rowcount, 0)
    return queued


def still_due() -> Any:
    """Whether a watch of the cadence that queued the row in hand still matches its issue and
    alerts, as SQL over `alert_queue` and `issues`: a watch removed or quietened since lets go."""
    w = watches.c
    return exists().where(watch_matches(), w.loud == "alert", w.cadence == alert_queue.c.why)


def _spoken(ms: int) -> str:
    minutes = max(ms, 0) // _MINUTE_MS
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hours"
    return f"{hours // 24} days"


def why_words(why: str | None, going_ms: int, sent: int) -> str | None:
    """Why a watch sent this alert, in Panoptes's own words: how long the problem has gone on,
    and for a reminder which alert about it this is."""
    if why == "again":
        return f"Still going after {_spoken(going_ms)}. This is alert {sent + 1} about it."
    if why == "escalate":
        return f"Not resolved after {_spoken(going_ms)}, so it is now an alert."
    if why == "lasts":
        return f"It has gone on for {_spoken(going_ms)}."
    return None


# How far back a watch's matches are read to tell whether it adds anything.
_ADDS_MS = 30 * 86_400_000


async def _seen(
    conn: AsyncConnection, by: Any, key: Any, now_ms: int
) -> dict[Any, tuple[int, int]]:
    i = issues.c
    alerted = func.json_extract(i.verdict, "$.base") == "alert"
    rows = await conn.execute(
        select(key, func.count(i.id), func.count(i.id).filter(alerted))
        .select_from(by.join(issues, watch_matches(by=by)))
        .where(i.last_seen_ms >= now_ms - _ADDS_MS, i.verdict.is_not(None))
        .group_by(key)
    )
    return {row[0]: (int(row[1]), int(row[2])) for row in rows}


async def would_match(
    conn: AsyncConnection, issue_id: int, now_ms: int
) -> dict[str, tuple[int, int]]:
    """For each way the issue can be watched, what `adds` would say of the watch."""
    issue = await _issue(conn, issue_id)
    if issue is None:
        return {}
    names = ("scope", "source_id", "stream_id", "kind", "key", "topic")
    types = {name: watches.c[name].type for name in names}
    ways = [
        select(*(cast(literal(row.get(name)), types[name]).label(name) for name in names))
        for option in _options(issue)
        for row in ({"scope": option.scope} | _matched_by(issue, option.scope),)
    ]
    offered = union_all(*ways).subquery()
    found = await _seen(conn, offered, offered.c.scope, now_ms)
    return {option.scope: found.get(option.scope, (0, 0)) for option in _options(issue)}


async def adds(conn: AsyncConnection, now_ms: int) -> dict[int, tuple[int, int]]:
    """For each watch, the issues it matches that were seen in the last 30 days, and how many of
    them Panoptes's own verdict alerted on before any watch, read from the verdict's base."""
    return await _seen(conn, watches, watches.c.id, now_ms)
