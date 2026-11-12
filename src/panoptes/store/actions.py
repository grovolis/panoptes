"""What the owner changes by hand: an issue's mute, pin and status, a stream's pin, and the ignore
rules.

Each function that reads an issue before it writes takes the write lock first, so that a run
committing between the read and the write can neither be undone by the action nor undo it.
"""

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

from sqlalchemy import and_, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import ignore_rules, issue_events, issues, sources, streams
from panoptes.pipeline.lifecycle import resolve_by_owner
from panoptes.store import pipeline as store
from panoptes.store.triage import refresh_severity
from panoptes.store.views import Ref

MAX_LISTED_RULES = 500
BY_OWNER = {"by": "owner"}


class Ignored(Enum):
    DONE = auto()
    NO_SUCH_ISSUE = auto()
    NOT_A_LOG_PATTERN = auto()


@dataclass(frozen=True)
class IssueRef:
    id: int
    title: str


@dataclass(frozen=True)
class RuleView:
    id: int
    kind: str
    value: str
    stream: Ref | None
    note: str | None
    created_ms: int
    problem: str | None
    # The issue a fingerprint rule was made from, while it is still stored.
    issue: IssueRef | None


async def _lock(conn: AsyncConnection, issue_id: int) -> bool:
    """Take the database's write lock with a write that changes nothing; whether the issue
    exists."""
    result = await conn.execute(
        update(issues).where(issues.c.id == issue_id).values(id=issues.c.id)
    )
    return result.rowcount > 0


async def _event(
    conn: AsyncConnection, issue_id: int, now_ms: int, type_: str, detail: dict[str, Any]
) -> None:
    await conn.execute(
        insert(issue_events).values(issue_id=issue_id, at_ms=now_ms, type=type_, detail=detail)
    )


async def set_mute(conn: AsyncConnection, issue_id: int, until_ms: int | None) -> bool:
    result = await conn.execute(
        update(issues).where(issues.c.id == issue_id).values(muted_until_ms=until_ms)
    )
    return result.rowcount > 0


async def set_pin(conn: AsyncConnection, issue_id: int, pin: str | None, now_ms: int) -> bool:
    if not await _lock(conn, issue_id):
        return False
    current = (await conn.execute(select(issues.c.pin).where(issues.c.id == issue_id))).scalar()
    if current != pin:
        await conn.execute(update(issues).where(issues.c.id == issue_id).values(pin=pin))
        await _event(conn, issue_id, now_ms, "pinned", {"pin": pin})
        await refresh_severity(conn, [issue_id])
    return True


async def set_stream_pin(conn: AsyncConnection, stream_id: int, pin: str | None) -> bool:
    """Pin every issue of a stream, unless the issue has a pin of its own; whether the stream
    exists."""
    found = await conn.execute(update(streams).where(streams.c.id == stream_id).values(pin=pin))
    if found.rowcount == 0:
        return False
    triaged = await conn.execute(
        select(issues.c.id).where(issues.c.stream_id == stream_id, issues.c.verdict.is_not(None))
    )
    await refresh_severity(conn, list(triaged.scalars()))
    return True


async def _resolve(conn: AsyncConnection, issue_id: int, now_ms: int) -> bool:
    """Resolve a locked issue; whether it was open until now."""
    stored = await store.get_issue(conn, issue_id)
    if stored is None:
        return False
    resolved, transitions = resolve_by_owner(stored.state, now_ms=now_ms)
    if transitions:
        await store.update_issue(conn, issue_id, resolved)
    return bool(transitions)


async def resolve(conn: AsyncConnection, issue_id: int, now_ms: int) -> bool:
    if not await _lock(conn, issue_id):
        return False
    if await _resolve(conn, issue_id, now_ms):
        await _event(conn, issue_id, now_ms, "resolved", BY_OWNER)
    return True


async def ignore(conn: AsyncConnection, issue_id: int, now_ms: int) -> Ignored:
    """Ignore a log issue's pattern from now on, on its stream, and resolve it."""
    if not await _lock(conn, issue_id):
        return Ignored.NO_SUCH_ISSUE
    c = issues.c
    kind, key, stream_id = (
        await conn.execute(select(c.kind, c.key, c.stream_id).where(c.id == issue_id))
    ).one()
    if kind != "log" or stream_id is None:
        return Ignored.NOT_A_LOG_PATTERN
    r = ignore_rules.c
    # A log issue's key is its fingerprint.
    existing = (
        await conn.execute(
            select(r.id).where(r.kind == "fingerprint", r.value == key, r.stream_id == stream_id)
        )
    ).first()
    if existing is None:
        await conn.execute(
            insert(ignore_rules).values(
                kind="fingerprint", stream_id=stream_id, value=key, created_ms=now_ms
            )
        )
    # With the rule already there, an issue still open (one the owner reopened, or that a run
    # wrote just before the rule) is resolved all the same.
    if await _resolve(conn, issue_id, now_ms) or existing is None:
        await _event(conn, issue_id, now_ms, "ignored", BY_OWNER)
    return Ignored.DONE


async def stream_exists(conn: AsyncConnection, stream_id: int) -> bool:
    found = await conn.execute(select(streams.c.id).where(streams.c.id == stream_id))
    return found.first() is not None


async def add_rule(
    conn: AsyncConnection,
    *,
    kind: str,
    stream_id: int | None,
    value: str,
    note: str | None,
    now_ms: int,
) -> RuleView:
    result = await conn.execute(
        insert(ignore_rules)
        .values(kind=kind, stream_id=stream_id, value=value, note=note, created_ms=now_ms)
        .returning(ignore_rules.c.id)
    )
    rule_id = int(result.scalar_one())
    return _view((await conn.execute(_rules_query().where(ignore_rules.c.id == rule_id))).one())


async def delete_rule(conn: AsyncConnection, rule_id: int) -> bool:
    result = await conn.execute(delete(ignore_rules).where(ignore_rules.c.id == rule_id))
    return result.rowcount > 0


def _rules_query() -> Any:
    r = ignore_rules.c
    made_from = and_(
        r.kind == "fingerprint",
        issues.c.kind == "log",
        issues.c.stream_id == r.stream_id,
        issues.c.key == r.value,
    )
    return (
        select(
            r.id,
            r.kind,
            r.value,
            r.stream_id,
            streams.c.name.label("stream_name"),
            r.note,
            r.created_ms,
            r.problem,
            issues.c.id.label("issue_id"),
            issues.c.title,
        )
        .outerjoin(streams, streams.c.id == r.stream_id)
        .outerjoin(issues, made_from)
    )


def _view(row: Any) -> RuleView:
    return RuleView(
        id=row.id,
        kind=row.kind,
        value=row.value,
        stream=None if row.stream_id is None else Ref(row.stream_id, row.stream_name),
        note=row.note,
        created_ms=row.created_ms,
        problem=row.problem,
        issue=None if row.issue_id is None else IssueRef(row.issue_id, row.title),
    )


async def list_rules(conn: AsyncConnection) -> list[RuleView]:
    rows = await conn.execute(_rules_query().order_by(ignore_rules.c.id).limit(MAX_LISTED_RULES))
    return [_view(row) for row in rows]


async def end_learning(conn: AsyncConnection, source_id: int, now_ms: int) -> bool:
    """End a source's learning period now, if it has not ended; whether the source exists.

    Issues already marked as learned stay so: they are what the review shows.
    """
    s = sources.c
    # The lock goes first, as for an issue, so that the check and the change see one state.
    found = await conn.execute(update(sources).where(s.id == source_id).values(id=s.id))
    if found.rowcount == 0:
        return False
    await conn.execute(
        update(sources)
        .where(s.id == source_id, s.learning_until_ms > now_ms)
        .values(learning_until_ms=now_ms)
    )
    return True
