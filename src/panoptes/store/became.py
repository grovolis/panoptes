"""What is stored about the patterns of the lines the logs view reads: the open issue each is, when
each was first seen, and the ignore rules that apply to the stream, for telling what became of a
line. Read only."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import ignore_rules, issues, patterns, sources, streams
from panoptes.pipeline.lifecycle import Status
from panoptes.store.buckets import bucket_case
from panoptes.store.pipeline import MAX_RULES, IgnoreRules, get_ignore_rules

_CHUNK = 500


@dataclass(frozen=True)
class LineIssue:
    id: int
    # The model's name for the problem where it gave one, else the issue's title.
    name: str
    level: int | None
    needs: bool
    # Whether triage has given it a verdict, and whether that verdict, before any pin, was that
    # it can be ignored.
    judged: bool
    harmless: bool


@dataclass(frozen=True)
class Stored:
    # The unresolved log issue of each fingerprint that has one.
    issues: dict[str, LineIssue]
    first_seen_ms: dict[str, int]
    rules: IgnoreRules
    # The owner's note on each rule, which names it; None where the rule has none.
    notes: dict[int, str | None]


async def stored_for(
    conn: AsyncConnection, stream_id: int, fingerprints: Collection[str], now_ms: int
) -> Stored:
    wanted = sorted(fingerprints)
    c = issues.c
    found: dict[str, LineIssue] = {}
    first_seen: dict[str, int] = {}
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start : start + _CHUNK]
        rows = await conn.execute(
            select(
                c.id,
                c.key,
                c.title,
                c.topic,
                c.level,
                c.verdict.is_not(None).label("judged"),
                func.json_extract(c.verdict, "$.base").label("base"),
                bucket_case(now_ms).label("bucket"),
            )
            .select_from(
                issues.join(sources, sources.c.id == c.source_id).outerjoin(
                    streams, streams.c.id == c.stream_id
                )
            )
            .where(
                c.stream_id == stream_id,
                c.kind == "log",
                c.status != str(Status.RESOLVED),
                c.key.in_(chunk),
            )
            .order_by(c.id.desc())
        )
        for row in rows:
            # The oldest issue for a key wins, as in the pipeline.
            found[row.key] = LineIssue(
                id=row.id,
                name=row.topic or row.title,
                level=row.level,
                needs=row.bucket == "needs",
                judged=bool(row.judged),
                harmless=row.base == "ignore",
            )
        p = patterns.c
        seen = await conn.execute(
            select(p.fingerprint, p.first_seen_ms).where(
                p.stream_id == stream_id, p.fingerprint.in_(chunk)
            )
        )
        first_seen.update((fp, int(ms)) for fp, ms in seen)
    rules = await get_ignore_rules(conn, stream_id)
    r = ignore_rules.c
    notes = await conn.execute(
        select(r.id, r.note)
        .where(or_(r.stream_id == stream_id, r.stream_id.is_(None)))
        .order_by(r.id)
        .limit(MAX_RULES)
    )
    return Stored(found, first_seen, rules, {rule_id: note for rule_id, note in notes})
