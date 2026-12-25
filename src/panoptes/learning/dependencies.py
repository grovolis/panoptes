"""Hosts that seem to depend on others: a pair of hosts that keep turning up in the same stories,
one always first, is proposed to the owner as a dependency, which then joins their problems into
one story and names the first as where to look. No model is asked, and Panoptes never makes one
by itself: a dependency changes how problems are grouped and told, so the owner decides."""

from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import issues, sources, stories, story_members
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store import dependencies, drops
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    NotApplicable,
    Proposed,
    Suggestion,
)

KIND = "dependency"
DAYS = 30
# Stories in which the one host came first and the other followed.
MIN_STORIES = 3
# Of the stories that held both, the share in which the same one came first.
MIN_SHARE = 0.8

DOWN_KEYS = frozenset({"obs:unreachable", "obs:exited", "obs:oom_killed", "obs:restart_loop"})

WHY = (
    "In {led} stories in the last {days} days, problems on {on} came first and problems on "
    "{host} followed{share}."
)
GONE = "One of these hosts is no longer there."
UNDO_GONE = "This dependency has already been removed."


def _first(members: list[Any]) -> int:
    """The host a story began on: one whose host or container went down, else the first."""
    down = [m for m in members if m.kind == "observation" and m.key in DOWN_KEYS]
    pool = down or members
    return int(min(pool, key=lambda m: (m.onset_ms, m.issue_id)).source_id)


async def proposals(conn: AsyncConnection, now_ms: int) -> list[Proposed]:
    s, m, i = stories.c, story_members.c, issues.c
    rows = await conn.execute(
        select(m.story_id, i.id.label("issue_id"), i.source_id, i.kind, i.key, m.onset_ms)
        .join(stories, s.id == m.story_id)
        .join(issues, i.id == m.issue_id)
        # A drop holds hosts lost together, which says nothing of one depending on another.
        .where(s.began_ms >= now_ms - DAYS * DAY_MS, s.id.not_in(drops.story_ids()))
    )
    by_story: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        by_story[row.story_id].append(row)
    led: Counter[tuple[int, int]] = Counter()
    both: Counter[frozenset[int]] = Counter()
    evidence: dict[tuple[int, int], list[int]] = defaultdict(list)
    for story_id, members in sorted(by_story.items()):
        hosts = {member.source_id for member in members}
        if len(hosts) < 2:
            continue
        first = _first(members)
        for host in hosts - {first}:
            led[(host, first)] += 1
            evidence[(host, first)].append(story_id)
        for a in hosts:
            for b in hosts:
                if a < b:
                    both[frozenset((a, b))] += 1
    existing = await dependencies.pairs(conn)
    names = {r.id: r.name for r in await conn.execute(select(sources.c.id, sources.c.name))}
    found: list[Proposed] = []
    for (host, on), count in sorted(led.items()):
        held = both[frozenset((host, on))]
        share = count / held
        if count < MIN_STORIES or share < MIN_SHARE:
            continue
        if (host, on) in existing or (on, host) in existing:
            continue
        if host not in names or on not in names:
            continue
        said = "" if count == held else f", of {held} that held both"
        found.append(
            Proposed(
                dedupe_key=f"depends:{host}:{on}",
                title=f"{names[host]} depends on {names[on]}",
                why=WHY.format(led=count, days=DAYS, on=names[on], host=names[host], share=said),
                proposal={
                    "source_id": host,
                    "on_source_id": on,
                    "host": names[host],
                    "on": names[on],
                },
                evidence={"story_ids": evidence[(host, on)][-20:], "stories": count, "held": held},
                strength=count * share,
                source_id=host,
            )
        )
    return found


class Dependencies:
    name = "dependencies"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.connect() as conn:
            return Produced(proposed=await proposals(conn, now_ms))


DEPENDENCIES = Dependencies()


class AddDependency:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        host = int(suggestion.proposal["source_id"])
        on = int(suggestion.proposal["on_source_id"])
        try:
            made = await dependencies.add(
                conn, host, on, now_ms, origin="suggestion", suggestion_id=suggestion.id
            )
        except dependencies.Refused as refused:
            raise NotApplicable(str(refused)) from None
        return {"dependency_id": made}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        if not await dependencies.remove(conn, int(applied["dependency_id"])):
            raise NotApplicable(UNDO_GONE)


APPLIERS[KIND] = AddDependency()
