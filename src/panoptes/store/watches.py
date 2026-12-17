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
from typing import Any

from sqlalchemy import and_, delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, sources, streams, watches
from panoptes.pipeline.lifecycle import Status
from panoptes.pipeline.redact import Redactor
from panoptes.store.buckets import source_wide
from panoptes.store.facts import cleaned
from panoptes.store.triage import refresh_severity, watch_matches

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
    found = [Option(ISSUE, issue.title)]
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
    if (await conn.scalar(select(func.count()).select_from(watches)) or 0) >= MAX_WATCHES:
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
