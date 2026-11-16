"""What a digest reports: the issues that were new, got worse, stayed open or were fixed in its
period, with counts for each source and stream.

An issue whose severity is `ignore`, or that is muted at the end of the period, is counted and
not listed. So is a log issue of a source still learning at the end of the period, as the
dashboard leaves it out, so that the noise learning holds back is neither sent to the model nor
mailed; its observations are listed. Once learning is over, an issue first seen during it is of
the baseline: it is listed as open and marked so, never as new, since learning exists so that its
end is not news, unless it came back or got worse after learning ended, which is a real change.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_hours, issues, sources, streams
from panoptes.pipeline.lifecycle import Status

Category = Literal["new", "worse", "open", "fixed"]
CATEGORIES: tuple[Category, ...] = ("new", "worse", "open", "fixed")
_HOUR_MS = 3_600_000
_SEVERITY_ORDER = {"alert": 0, "digest": 1}
_RESOLVED = str(Status.RESOLVED)


@dataclass(frozen=True)
class DigestItem:
    issue_id: int
    title: str
    source: str
    # None for an issue of the source as a whole.
    stream: str | None
    category: Category
    # None until the issue has a verdict.
    severity: str | None
    # Occurrences in the period, by the hour.
    count: int
    # The verdict's summary, empty when there is none.
    summary: str
    flapping: bool
    known_since_learning: bool
    # "log" or "observation": an observation has no hourly counts, so its `count` is 0 and means
    # nothing; a stored digest from before this field is read as "log".
    kind: str = "log"

    def to_json(self) -> dict[str, Any]:
        return {
            "issue_id": self.issue_id,
            "title": self.title,
            "source": self.source,
            "stream": self.stream,
            "category": self.category,
            "severity": self.severity,
            "count": self.count,
            "summary": self.summary,
            "flapping": self.flapping,
            "known_since_learning": self.known_since_learning,
            "kind": self.kind,
        }


@dataclass(frozen=True)
class DigestInput:
    start_ms: int
    end_ms: int
    # The ones that alert first, then by category, the latest seen first.
    items: Sequence[DigestItem]
    # Source name, then stream name ("" for the source as a whole), then category: how many.
    counts: Mapping[str, Mapping[str, Mapping[str, int]]]
    muted: int
    ignored: int
    # Log issues of a source still learning.
    learning: int

    @property
    def empty(self) -> bool:
        return not self.items


def _category(row: Any, start_ms: int, end_ms: int) -> tuple[Category, bool] | None:
    """The issue's category in the period and whether it is of the baseline, or None when it
    has nothing to report there."""
    learning = bool(row.during_learning)

    def news(at_ms: int | None) -> bool:
        return (
            at_ms is not None
            and start_ms <= at_ms < end_ms
            and (not learning or at_ms >= row.learning_until_ms)
        )

    if row.status == _RESOLVED:
        resolved = row.resolved_ms
        if resolved is not None and start_ms <= resolved < end_ms:
            return "fixed", learning
        return None
    if news(row.episode_started_ms):
        return "new", learning
    if news(row.escalated_ms):
        return "worse", learning
    return "open", learning


async def digest_input(conn: AsyncConnection, start_ms: int, end_ms: int) -> DigestInput:
    i = issues.c
    occurrences = (
        select(func.coalesce(func.sum(issue_hours.c.count), 0))
        .where(
            issue_hours.c.issue_id == i.id,
            issue_hours.c.hour_ms >= start_ms - start_ms % _HOUR_MS,
            issue_hours.c.hour_ms < end_ms,
        )
        .scalar_subquery()
    )
    rows = await conn.execute(
        select(
            i.id,
            i.title,
            i.kind,
            sources.c.name.label("source"),
            sources.c.learning_until_ms,
            streams.c.name.label("stream"),
            i.status,
            i.severity,
            i.verdict,
            i.flapping,
            i.during_learning,
            i.episode_started_ms,
            i.escalated_ms,
            i.resolved_ms,
            i.muted_until_ms,
            i.last_seen_ms,
            occurrences.label("occurrences"),
        )
        .select_from(
            issues.join(sources, sources.c.id == i.source_id).outerjoin(
                streams, streams.c.id == i.stream_id
            )
        )
        .where(
            i.first_seen_ms < end_ms,
            or_(
                i.status != _RESOLVED,
                and_(i.resolved_ms >= start_ms, i.resolved_ms < end_ms),
            ),
        )
    )
    found: list[tuple[tuple[int, int, int, int], DigestItem]] = []
    muted = ignored = learning = 0
    for row in rows:
        placed = _category(row, start_ms, end_ms)
        if placed is None:
            continue
        if row.muted_until_ms is not None and row.muted_until_ms > end_ms:
            muted += 1
            continue
        if row.severity == "ignore":
            ignored += 1
            continue
        if row.kind == "log" and row.learning_until_ms > end_ms:
            learning += 1
            continue
        category, baseline = placed
        verdict = row.verdict if isinstance(row.verdict, dict) else {}
        summary = verdict.get("summary")
        item = DigestItem(
            issue_id=row.id,
            title=row.title,
            source=row.source,
            stream=row.stream,
            category=category,
            severity=row.severity,
            count=int(row.occurrences),
            summary=summary if isinstance(summary, str) else "",
            flapping=bool(row.flapping),
            known_since_learning=baseline,
            kind=row.kind,
        )
        order = (
            _SEVERITY_ORDER.get(row.severity or "", 2),
            CATEGORIES.index(category),
            -row.last_seen_ms,
            row.id,
        )
        found.append((order, item))
    found.sort(key=lambda pair: pair[0])
    items = [item for _, item in found]
    counts: dict[str, dict[str, dict[str, int]]] = {}
    for item in items:
        by_stream = counts.setdefault(item.source, {}).setdefault(item.stream or "", {})
        by_stream[item.category] = by_stream.get(item.category, 0) + 1
    return DigestInput(start_ms, end_ms, tuple(items), counts, muted, ignored, learning)
