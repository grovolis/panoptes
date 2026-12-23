"""What the owner says fixed an issue.

A note belongs to one resolution of the owner's and outlives that resolution's events, which
housekeeping deletes: a problem that comes back months later is when it is wanted. It is the
owner's text for the owner, so nothing that asks a model, sends a message or answers a program
may read this module (`tests/unit/test_fixes_stay_home.py`)."""

from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import fixes, issue_events, issues
from panoptes.pipeline.lifecycle import Status
from panoptes.store.actions import BY_OWNER


@dataclass(frozen=True)
class Fix:
    resolved_ms: int
    at_ms: int
    text: str
    # When a pass found the issue again after that resolution.
    returned_ms: int | None


@dataclass(frozen=True)
class Fixes:
    # The note of the resolution the issue has now.
    now: Fix | None = None
    # Whether that resolution is the owner's, and so can have one.
    may_write: bool = False
    # The latest after which the issue came back, while it is not resolved.
    last: Fix | None = None
    # Whether that return is the one the issue is in now, and not an earlier one.
    last_time: bool = False
    # Every note by the resolution it belongs to.
    texts: dict[int, str] = field(default_factory=dict)


async def _all(conn: AsyncConnection, issue_id: int) -> list[Fix]:
    f = fixes.c
    rows = await conn.execute(
        select(f.resolved_ms, f.at_ms, f.text, f.returned_ms)
        .where(f.issue_id == issue_id)
        .order_by(f.resolved_ms)
    )
    return [Fix(r.resolved_ms, r.at_ms, r.text, r.returned_ms) for r in rows]


async def _resolved_by_owner(conn: AsyncConnection, issue_id: int, resolved_ms: int) -> bool:
    e = issue_events.c
    detail = (
        await conn.execute(
            select(e.detail)
            .where(e.issue_id == issue_id, e.type == "resolved", e.at_ms == resolved_ms)
            .order_by(e.id.desc())
            .limit(1)
        )
    ).scalar()
    return isinstance(detail, dict) and detail.get("by") == BY_OWNER["by"]


async def read_fixes(conn: AsyncConnection, issue_id: int) -> Fixes:
    i = issues.c
    row = (
        await conn.execute(
            select(i.status, i.resolved_ms, i.episode_started_ms).where(i.id == issue_id)
        )
    ).first()
    if row is None:
        return Fixes()
    kept = await _all(conn, issue_id)
    texts = {one.resolved_ms: one.text for one in kept}
    if row.status != Status.RESOLVED or row.resolved_ms is None:
        returned = [one for one in kept if one.returned_ms is not None]
        if not returned:
            return Fixes(texts=texts)
        last = returned[-1]
        return Fixes(last=last, last_time=last.returned_ms == row.episode_started_ms, texts=texts)
    now = next((one for one in kept if one.resolved_ms == row.resolved_ms), None)
    # The resolution's event may be pruned, but a note was only ever kept with the owner's.
    may = now is not None or await _resolved_by_owner(conn, issue_id, row.resolved_ms)
    return Fixes(now=now, may_write=may, texts=texts)


async def set_fix(
    conn: AsyncConnection, issue_id: int, text: str | None, now_ms: int
) -> bool | None:
    """Keep, replace or, with None, remove the note of the resolution the issue has now. False
    when the issue has none of the owner's, None when there is no such issue."""
    # A write that changes nothing takes the write lock, so that no pass brings it back meanwhile.
    locked = await conn.execute(
        update(issues).where(issues.c.id == issue_id).values(id=issues.c.id)
    )
    if locked.rowcount == 0:
        return None
    if not (await read_fixes(conn, issue_id)).may_write:
        return False
    resolved_ms = (
        await conn.execute(select(issues.c.resolved_ms).where(issues.c.id == issue_id))
    ).scalar_one()
    f = fixes.c
    if text is None:
        await conn.execute(
            delete(fixes).where(f.issue_id == issue_id, f.resolved_ms == resolved_ms)
        )
        return True
    await conn.execute(
        insert(fixes)
        .values(issue_id=issue_id, resolved_ms=resolved_ms, at_ms=now_ms, text=text)
        .on_conflict_do_update(
            index_elements=[f.issue_id, f.resolved_ms], set_={"at_ms": now_ms, "text": text}
        )
    )
    return True


async def came_back(conn: AsyncConnection, issue_id: int, resolved_ms: int, now_ms: int) -> None:
    """A pass found the issue again after the resolution of `resolved_ms`."""
    f = fixes.c
    await conn.execute(
        update(fixes)
        .where(f.issue_id == issue_id, f.resolved_ms == resolved_ms)
        .values(returned_ms=now_ms)
    )


async def noted(conn: AsyncConnection) -> set[int]:
    """The issues the owner once wrote a fix for, and none of what they wrote."""
    return set((await conn.execute(select(fixes.c.issue_id).distinct())).scalars())
