from collections.abc import Collection
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import ignore_rules, issues, sources, streams, suggestions
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
    UNDO_GONE,
    NotApplicable,
    Proposed,
    Suggestion,
)

KIND = "stale_rule"
QUIET_DAYS = 30
GONE_DAYS = 30

# A gone container is the surer case, so its suggestions go first under the daily cap.
GONE_FIRST = 1000
SHORTEST = 80

QUIET_WHY = (
    "No log line has needed this ignore rule in {days} days. If what it ignored happens again, "
    "it will show as an issue unless another rule ignores it."
)
GONE_WHY = "Not seen for {days} days, so there is nothing for its rules to ignore."

DELETED_ONE = "This ignore rule has already been deleted."
DELETED_ALL = "These ignore rules have already been deleted."
MATCHED_SINCE = "This ignore rule has matched since this was suggested."
SEEN_AGAIN = "It has been seen again since this was suggested, so its rules are in use."
NOT_QUIET = "This ignore rule no longer looks unused, so it has been kept."


def _cut(text: str) -> str:
    return text if len(text) <= SHORTEST else text[: SHORTEST - 1] + "…"


def _quiet_title(kind: str, value: str, issue_title: str | None) -> str:
    if kind == "fingerprint":
        if issue_title is None:
            return "Stop ignoring a pattern that has not come back"
        return f"Stop ignoring “{_cut(issue_title)}”"
    if kind == "regex":
        return f"Stop ignoring lines that match {_cut(value)}"
    return f"Stop ignoring “{_cut(value)}”"


def _gone_title(name: str, count: int) -> str:
    if count == 1:
        return f"Delete the ignore rule for {_cut(name)}"
    return f"Delete the {count} ignore rules for {_cut(name)}"


async def _gone(
    conn: AsyncConnection, now_ms: int, *, stream_id: int | None = None
) -> list[Proposed]:
    s, r = streams.c, ignore_rules.c
    query = (
        select(s.id, s.source_id, s.name, s.last_listed_ms, r.id.label("rule_id"))
        .join(ignore_rules, r.stream_id == s.id)
        .where(s.gone, s.last_listed_ms <= now_ms - GONE_DAYS * DAY_MS)
        .order_by(s.id, r.id)
    )
    if stream_id is not None:
        query = query.where(s.id == stream_id)
    rows = await conn.execute(query)
    by_stream: dict[int, list[Any]] = {}
    for row in rows:
        by_stream.setdefault(row.id, []).append(row)
    proposed: list[Proposed] = []
    for stream_id, held in by_stream.items():
        first = held[0]
        rule_ids = [row.rule_id for row in held]
        days = (now_ms - first.last_listed_ms) // DAY_MS
        proposed.append(
            Proposed(
                dedupe_key=f"stream:{stream_id}",
                title=_gone_title(first.name, len(rule_ids)),
                why=GONE_WHY.format(days=days),
                proposal={"delete_rules": rule_ids},
                evidence={
                    "stream_id": stream_id,
                    "last_listed_ms": first.last_listed_ms,
                    "days": days,
                    "rule_ids": rule_ids,
                },
                strength=GONE_FIRST + days,
                source_id=first.source_id,
                stream_id=stream_id,
            )
        )
    return proposed


def source_watched() -> ColumnElement[bool]:
    """Whether the source joined as `sources` is being read."""
    return and_(sources.c.enabled, sources.c.unreachable_since_ms.is_(None))


def watched() -> ColumnElement[bool]:
    """Whether the stream joined as `streams`, with its source joined as `sources`, is being read.
    Only what is being read can show a rule or a fact to be unused; what is not would make
    everything on it look so."""
    s = streams.c
    return and_(
        s.gone.is_(False),
        s.ignored.is_(False),
        s.logs_available,
        s.last_error.is_(None),
        source_watched(),
    )


async def _silent(
    conn: AsyncConnection, now_ms: int, *, rule_ids: Collection[int] | None = None
) -> list[Proposed]:
    r, s = ignore_rules.c, streams.c
    cutoff = now_ms - QUIET_DAYS * DAY_MS
    # The latest of the three, since a count restarted when the stream could be read again
    # outweighs a match from before it stopped. SQLite's many-argument max is null if any is.
    quiet_since = func.max(
        r.created_ms,
        func.coalesce(r.last_matched_ms, r.created_ms),
        func.coalesce(r.counted_from_ms, r.created_ms),
    )
    # A whole-stream rule takes every line first, so the stream's other rules are never credited
    # with a match and would only look unused.
    whole = ignore_rules.alias("whole")
    muted = (
        select(whole.c.id)
        .where(whole.c.kind == "stream", whole.c.stream_id == r.stream_id)
        .exists()
    )
    made_from = and_(
        r.kind == "fingerprint",
        issues.c.kind == "log",
        issues.c.stream_id == r.stream_id,
        issues.c.key == r.value,
    )
    query = (
        select(
            r.id,
            r.kind,
            r.value,
            r.stream_id,
            r.created_ms,
            r.matches,
            s.source_id,
            quiet_since.label("quiet_since_ms"),
            issues.c.title.label("issue_title"),
        )
        .outerjoin(streams, s.id == r.stream_id)
        .outerjoin(sources, sources.c.id == s.source_id)
        .outerjoin(issues, made_from)
        .where(
            r.created_ms <= cutoff,
            quiet_since <= cutoff,
            r.kind != "stream",
            r.problem.is_(None),
            or_(r.stream_id.is_(None), and_(watched(), ~muted)),
        )
        .order_by(r.id, issues.c.id)
    )
    if rule_ids is not None:
        query = query.where(r.id.in_(list(rule_ids)))
    rows = await conn.execute(query)
    proposed: dict[int, Proposed] = {}
    for row in rows:
        if row.id in proposed:
            continue
        days = (now_ms - row.quiet_since_ms) // DAY_MS
        proposed[row.id] = Proposed(
            dedupe_key=f"rule:{row.id}",
            title=_quiet_title(row.kind, row.value, row.issue_title),
            why=QUIET_WHY.format(days=days),
            proposal={"delete_rules": [row.id]},
            evidence={
                "rule_id": row.id,
                "created_ms": row.created_ms,
                "quiet_since_ms": row.quiet_since_ms,
                "days": days,
                "matches": row.matches,
            },
            strength=days,
            source_id=row.source_id,
            stream_id=row.stream_id,
            rule_id=row.id,
        )
    return list(proposed.values())


class Forgetting:
    name = "forgetting"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.connect() as conn:
            gone = await _gone(conn, now_ms)
            silent = await _silent(conn, now_ms)
        return Produced(proposed=gone + silent)


FORGETTING = Forgetting()


class RuleDeletion:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        whole_stream = suggestion.dedupe_key.startswith("stream:")
        wanted = [int(rule_id) for rule_id in suggestion.proposal.get("delete_rules", [])]
        rows = list(await conn.execute(select(ignore_rules).where(ignore_rules.c.id.in_(wanted))))
        if not rows:
            raise NotApplicable(DELETED_ALL if whole_stream else DELETED_ONE)
        if any(
            row.last_matched_ms is not None and row.last_matched_ms > suggestion.created_ms
            for row in rows
        ):
            raise NotApplicable(MATCHED_SINCE)
        # The producer's own test, asked again now: the rule's quiet time may have started again,
        # or its stream come back and gone again, since the suggestion was made.
        if whole_stream:
            stream_id = int(suggestion.dedupe_key.removeprefix("stream:"))
            if not await _gone(conn, now_ms, stream_id=stream_id):
                raise NotApplicable(SEEN_AGAIN)
        else:
            silent = {p.rule_id for p in await _silent(conn, now_ms, rule_ids=wanted)}
            if any(row.id not in silent for row in rows):
                raise NotApplicable(NOT_QUIET)
        await conn.execute(
            delete(ignore_rules).where(ignore_rules.c.id.in_([row.id for row in rows]))
        )
        return {"rules": [dict(row._mapping) for row in rows]}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        columns = set(ignore_rules.c.keys())
        restored = 0
        whole_stream = suggestion.dedupe_key.startswith("stream:")
        for held in applied.get("rules", []):
            stream_id = held.get("stream_id")
            if stream_id is not None and (
                await conn.scalar(select(streams.c.id).where(streams.c.id == stream_id)) is None
            ):
                continue
            await conn.execute(
                insert(ignore_rules).values({k: v for k, v in held.items() if k in columns})
            )
            restored += 1
            if not whole_stream:
                # Deleting the rule cleared the suggestion's link to it.
                await conn.execute(
                    update(suggestions)
                    .where(suggestions.c.id == suggestion.id)
                    .values(rule_id=held["id"])
                )
        if not restored:
            raise NotApplicable(UNDO_GONE)


APPLIERS[KIND] = RuleDeletion()
