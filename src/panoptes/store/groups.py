"""An issue's topic group: the issues of its source that share its topic, in any case, under every
tab, which the Issues table splits into one problem a tab and the group's pane shows whole.

What counts as this time of the group is what is open, and what was resolved since the earliest
open one began; with nothing open, what was resolved in the last day, so that a group the owner
has just resolved still shows what they did."""

import dataclasses
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, issues, sources
from panoptes.pipeline.lifecycle import Status
from panoptes.store.problems import DAY_MS, _members, _urgency
from panoptes.store.views import IssueRow, Ref, issue_rows

_RESOLVED = str(Status.RESOLVED)
# More than any group seen so far; the counts stay true past it.
MAX_MEMBERS = 200
_TAB_ORDER = {"needs": 0, "ongoing": 1, "quiet": 2, "aside": 3}

ResolvedBy = Literal["owner", "assistant", "hub"]


@dataclass(frozen=True)
class Member:
    row: IssueRow
    resolved_ms: int | None
    resolved_by: ResolvedBy | None


@dataclass(frozen=True)
class Group:
    source: Ref
    # As the issue asked about writes it.
    topic: str
    # When the earliest open issue began this time; None when none is open.
    began_ms: int | None
    # The open ones first, the most urgent first, then the resolved, the latest first.
    members: list[Member]
    open: int
    resolved: int


def _topic_key(topic: str | None) -> str | None:
    return topic.lower() if topic else None


async def topic_group(conn: AsyncConnection, issue_id: int, *, now_ms: int) -> Group | None:
    """The group of `issue_id`, or None when it has no topic or is alone in it. Raises LookupError
    when there is no such issue."""
    anchor = (
        await conn.execute(
            select(issues.c.source_id, issues.c.topic, sources.c.name)
            .join(sources, sources.c.id == issues.c.source_id)
            .where(issues.c.id == issue_id)
        )
    ).first()
    if anchor is None:
        raise LookupError(issue_id)
    key = _topic_key(anchor.topic)
    if key is None:
        return None
    m = _members(
        [issues.c.source_id == anchor.source_id, func.lower(issues.c.topic) == key], now_ms
    )
    found = (
        await conn.execute(
            select(m.c.id, m.c.tab, m.c.first_seen_ms, issues.c.episode_started_ms)
            .join(issues, issues.c.id == m.c.id)
            .where(m.c.tab != "resolved")
            .order_by(*_urgency(m))
        )
    ).all()
    began = min((row.episode_started_ms for row in found), default=None)
    since = began if began is not None else now_ms - DAY_MS
    resolved = (
        await conn.execute(
            select(issues.c.id, issues.c.resolved_ms)
            .where(
                issues.c.source_id == anchor.source_id,
                func.lower(issues.c.topic) == key,
                issues.c.status == _RESOLVED,
                issues.c.resolved_ms >= since,
            )
            .order_by(issues.c.resolved_ms.desc(), issues.c.id.desc())
        )
    ).all()
    if len(found) + len(resolved) < 2:
        return None
    open_ids = [
        row.id for row in sorted(found, key=lambda row: _TAB_ORDER.get(row.tab, len(_TAB_ORDER)))
    ]
    wanted = (open_ids + [row.id for row in resolved])[:MAX_MEMBERS]
    rows = await issue_rows(conn, wanted, now_ms=now_ms)
    when = {row.id: row.resolved_ms for row in resolved}
    by = await _resolved_by(conn, [one for one in wanted if one in when])
    return Group(
        source=Ref(anchor.source_id, anchor.name),
        topic=anchor.topic,
        began_ms=began,
        members=[
            Member(rows[one], when.get(one), by.get(one, "hub") if one in when else None)
            for one in wanted
            if one in rows
        ],
        open=len(found),
        resolved=len(resolved),
    )


async def _resolved_by(conn: AsyncConnection, ids: Collection[int]) -> dict[int, ResolvedBy]:
    """Who made each issue's latest resolve: the owner, an assistant, or the hub when the event
    names neither."""
    if not ids:
        return {}
    e = issue_events.c
    latest = (
        select(e.issue_id, func.max(e.id).label("event_id"))
        .where(e.issue_id.in_(list(ids)), e.type == "resolved")
        .group_by(e.issue_id)
        .subquery()
    )
    rows = await conn.execute(
        select(e.issue_id, func.json_extract(e.detail, "$.by").label("by")).join(
            latest, latest.c.event_id == e.id
        )
    )
    found: dict[int, ResolvedBy] = {}
    for row in rows:
        found[row.issue_id] = (
            "owner" if row.by == "owner" else "assistant" if row.by == "assistant" else "hub"
        )
    return found


def as_json(group: Group) -> dict[str, Any]:
    return {
        "source": dataclasses.asdict(group.source),
        "topic": group.topic,
        "began_ms": group.began_ms,
        "open": group.open,
        "resolved": group.resolved,
        "members": [
            dataclasses.asdict(member.row)
            | {"resolved_ms": member.resolved_ms, "resolved_by": member.resolved_by}
            for member in group.members
        ],
    }
