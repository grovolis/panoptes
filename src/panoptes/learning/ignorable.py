"""Noise worth an ignore rule: the log patterns of one topic on one host that the model judged
harmless every time it looked and suggested ignoring, gathered into one suggestion for the owner.

Each assessment already says whether a pattern is noise to ignore, but only on the issue's own row,
one pattern at a time. This gathers those that have held that judgement for days into one card a
topic, with the evidence beside it, and asks no model of its own. An ignore rule stops Panoptes
recording what it matches, so nothing could show that one was wrong: Panoptes never applies one by
itself, and the owner may accept a card whole or only the patterns they choose."""

from collections import Counter, defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import ignore_rules, issue_events, issue_hours, issues, sources, streams
from panoptes.learning.producers import PRODUCER_SECONDS, Produced
from panoptes.store import actions
from panoptes.store.suggestions import (
    APPLIERS,
    CAPS,
    CHOOSABLE,
    DAY_MS,
    IGNORE_TOPIC,
    NotApplicable,
    Proposed,
    Suggestion,
)
from panoptes.triage.actions import Action

KIND = IGNORE_TOPIC
# The days a pattern's sightings are counted over, and on how many of them it must have been seen,
# so that what is suggested is steady noise and not one bad afternoon.
DAYS = 14
MIN_DAYS = 3
# The most patterns one card names, the noisiest first; far above what one topic holds.
MAX_PATTERNS = 200
REASON_CHARS = 200

WHY_ONE = (
    "The model judged this pattern harmless each of the {looked} it looked at it, and suggested "
    "ignoring it. It never alerted, and it was seen on {days} of the last {window} days."
)
WHY_MANY = (
    "The model judged these {n} patterns harmless each of the {looked} it looked at them, and "
    "suggested ignoring each. None ever alerted, and each was seen on at least {least} of the "
    "last {window} days."
)
GONE = "None of these patterns is still noise to ignore: each has changed, gone or been ignored."
REFUSED = "This suggestion was changed by hand and cannot be applied."


@dataclass(frozen=True)
class Pattern:
    issue_id: int
    source_id: int
    source: str
    stream_id: int
    stream: str
    title: str
    topic: str
    reason: str | None
    days: frozenset[int]
    lines: int


def _times(n: int) -> str:
    return "one time" if n == 1 else f"{n} times"


async def ignorable(
    conn: AsyncConnection,
    now_ms: int,
    *,
    source_id: int | None = None,
    ids: Collection[int] | None = None,
) -> list[Pattern]:
    """The open log patterns whose latest assessment judged them harmless and suggests ignoring
    them, that were never judged more than that, nor alerted, nor reopened by the owner, that no
    rule ignores yet, with a topic, on a stream still there, seen on `MIN_DAYS` of the last
    `DAYS` days. The same test serves the night and the owner's Accept, which checks again."""
    i, st, so = issues.c, streams.c, sources.c
    where = [
        i.kind == "log",
        i.stream_id.is_not(None),
        i.hard_rule.is_(False),
        i.status != "resolved",
        i.severity == "ignore",
        i.escalated_ms.is_(None),
        func.json_extract(i.verdict, "$.action") == Action.IGNORE_PATTERN.value,
        func.coalesce(i.topic, "") != "",
        st.gone.is_(False),
        st.ignored.is_(False),
    ]
    if source_id is not None:
        where.append(i.source_id == source_id)
    if ids is not None:
        where.append(i.id.in_(list(ids)))
    rows = list(
        await conn.execute(
            select(
                i.id,
                i.source_id,
                so.name.label("source"),
                i.stream_id,
                st.name.label("stream"),
                i.key,
                i.title,
                i.topic,
                func.json_extract(i.verdict, "$.action_reason").label("reason"),
            )
            .join(streams, st.id == i.stream_id)
            .join(sources, so.id == i.source_id)
            .where(*where)
        )
    )
    if not rows:
        return []
    found = [row.id for row in rows]
    e = issue_events.c
    louder = set(
        await conn.scalars(
            select(e.issue_id).where(
                e.issue_id.in_(found),
                (
                    and_(
                        e.type == "verdict",
                        func.json_extract(e.detail, "$.severity") != "ignore",
                    )
                )
                | e.type.in_(("reopened", "alert_sent")),
            )
        )
    )
    r = ignore_rules.c
    ruled = {
        (row.stream_id, row.value)
        for row in await conn.execute(select(r.stream_id, r.value).where(r.kind == "fingerprint"))
    }
    since = now_ms - DAYS * DAY_MS
    days: dict[int, set[int]] = defaultdict(set)
    lines: Counter[int] = Counter()
    h = issue_hours.c
    for issue_id, hour_ms, count in await conn.execute(
        select(h.issue_id, h.hour_ms, h.count).where(h.issue_id.in_(found), h.hour_ms >= since)
    ):
        days[issue_id].add((hour_ms - since) // DAY_MS)
        lines[issue_id] += count
    return [
        Pattern(
            issue_id=row.id,
            source_id=row.source_id,
            source=row.source,
            stream_id=row.stream_id,
            stream=row.stream,
            title=row.title,
            topic=row.topic.strip(),
            reason=row.reason if isinstance(row.reason, str) and row.reason else None,
            days=frozenset(days[row.id]),
            lines=lines[row.id],
        )
        for row in rows
        if row.id not in louder
        and (row.stream_id, row.key) not in ruled
        and len(days[row.id]) >= MIN_DAYS
    ]


async def _looked(conn: AsyncConnection, ids: list[int]) -> int:
    e = issue_events.c
    found = await conn.scalar(select(func.count()).where(e.issue_id.in_(ids), e.type == "verdict"))
    return int(found or 0)


def _card(patterns: list[Pattern], looked: int) -> Proposed:
    patterns = sorted(patterns, key=lambda p: (-p.lines, p.issue_id))[:MAX_PATTERNS]
    first = patterns[0]
    n = len(patterns)
    reasons = Counter(p.reason for p in patterns if p.reason is not None)
    reason = reasons.most_common(1)[0][0][:REASON_CHARS] if reasons else None
    seen = [0] * DAYS
    for p in patterns:
        for day in p.days:
            if 0 <= day < DAYS:
                seen[day] += 1
    total = sum(p.lines for p in patterns)
    looked = max(looked, n)
    if n == 1:
        why = WHY_ONE.format(looked=_times(looked), days=len(first.days), window=DAYS)
    else:
        least = min(len(p.days) for p in patterns)
        why = WHY_MANY.format(n=n, looked=_times(looked), least=least, window=DAYS)
    return Proposed(
        dedupe_key=f"{KIND}:{first.source_id}:{first.topic.casefold()}",
        title=f"Ignore “{first.topic}” on {first.source}",
        why=why,
        # Only the topic and the host: the patterns that hold it change from night to night, and
        # Accept checks each again, so a new pattern refreshes the card rather than replacing it.
        proposal={"source_id": first.source_id, "topic": first.topic},
        evidence={
            "patterns": [
                {
                    "issue_id": p.issue_id,
                    "title": p.title,
                    "stream": p.stream,
                    "per_day": round(p.lines / DAYS, 1),
                    "days": len(p.days),
                }
                for p in patterns
            ],
            "seen": seen,
            "per_day": round(total / DAYS),
            "looked": looked,
            "reason": reason,
        },
        strength=float(total),
        source_id=first.source_id,
    )


async def proposals(conn: AsyncConnection, now_ms: int) -> list[Proposed]:
    groups: dict[tuple[int, str], list[Pattern]] = defaultdict(list)
    for pattern in await ignorable(conn, now_ms):
        groups[(pattern.source_id, pattern.topic.casefold())].append(pattern)
    found: list[Proposed] = []
    for _, patterns in sorted(groups.items()):
        looked = await _looked(conn, [p.issue_id for p in patterns])
        found.append(_card(patterns, looked))
    return found


class Ignorable:
    name = "ignorable"
    kind = KIND
    timeout_s = PRODUCER_SECONDS
    retires = True

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        async with engine.connect() as conn:
            return Produced(proposed=await proposals(conn, now_ms))


IGNORABLE = Ignorable()


def _ids(value: Any) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) for v in value
    ):
        raise NotApplicable(REFUSED)
    return value


class IgnoreTopic:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        proposal = suggestion.proposal
        source_id, topic = proposal.get("source_id"), proposal.get("topic")
        if not isinstance(source_id, int) or not isinstance(topic, str):
            raise NotApplicable(REFUSED)
        chosen = _ids(proposal.get("issue_ids"))
        still = [
            p
            for p in await ignorable(conn, now_ms, source_id=source_id, ids=chosen)
            if p.topic.casefold() == topic.casefold()
        ]
        if not still:
            raise NotApplicable(GONE)
        rule_ids: list[int] = []
        issue_ids: list[int] = []
        for pattern in sorted(still, key=lambda p: p.issue_id):
            done, rule_id = await actions.ignore(
                conn, pattern.issue_id, now_ms, proposal=suggestion.id
            )
            if done is not actions.Ignored.DONE:
                continue
            issue_ids.append(pattern.issue_id)
            if rule_id is not None:
                rule_ids.append(rule_id)
        if not issue_ids:
            raise NotApplicable(GONE)
        return {"rule_ids": rule_ids, "issue_ids": issue_ids}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> bool:
        reverted = False
        for rule_id in _ids(applied.get("rule_ids")) or []:
            reverted |= await actions.delete_rule(conn, rule_id)
        for issue_id in _ids(applied.get("issue_ids")) or []:
            reverted |= await actions.reopen_if_latest(
                conn, issue_id, now_ms, type_="ignored", key="proposal", value=suggestion.id
            )
        return reverted


APPLIERS[KIND] = IgnoreTopic()
CHOOSABLE[KIND] = "issue_ids"
# A hub may hold many topics of noise; five a night clears them in days without burying the page.
CAPS[KIND] = 5
