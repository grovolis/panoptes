"""What a run reads from and writes to the database. Every function takes an open connection, so
the caller decides what one transaction holds."""

import json
import logging
import secrets
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import Text, and_, case, cast, delete, func, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    facts,
    ignore_rules,
    issue_events,
    issue_hours,
    issue_samples,
    issues,
    patterns,
    pending_streams,
    runs,
    settings,
    sources,
    stream_changes,
    stream_hours,
    stream_read_hours,
    streams,
)
from panoptes.pipeline.bursts import Burst, settle
from panoptes.pipeline.lifecycle import IssueState, Status, Transition
from panoptes.pipeline.observations import StreamSnapshot
from panoptes.sources.base import StreamInfo
from panoptes.store import facts as fact_store
from panoptes.store import quiet_hours
from panoptes.store import routines as routine_store
from panoptes.store.reach import close_outage, open_outage
from panoptes.store.secrets import delete_secret, put_secret
from panoptes.triage.request import Sample

# Bounds on what one query hands back, far above what a small setup holds.
MAX_RULES = 1_000
MAX_OPEN_ISSUES = 10_000
# Well inside SQLite's limit on the parameters of one statement.
_CHUNK = 500

logger = logging.getLogger(__name__)
# The open-issue cap is reported once, not on every run that meets it.
_cap_reported = False


@dataclass(frozen=True)
class StoredSource:
    id: int
    name: str
    # Null until the source's first read has ended: what is found meanwhile is its baseline.
    first_read_ms: int | None
    # When a pass first reached the source, and first read its checks, as the pass began; null
    # before one has.
    first_reached_ms: int | None = None
    first_checked_ms: int | None = None


@dataclass(frozen=True)
class StoredStream:
    id: int
    snapshot: StreamSnapshot
    checkpoint: str | None
    last_event_ms: int | None = None


@dataclass(frozen=True)
class IssueKey:
    source_id: int
    # None for an observation about the source as a whole.
    stream_id: int | None
    kind: str
    key: str


@dataclass(frozen=True)
class StoredIssue:
    id: int
    kind: str
    key: str
    state: IssueState
    muted_until_ms: int | None
    severity: str | None
    maintenance_id: int | None = None
    quiet_hours_id: int | None = None
    quiet_until_ms: int | None = None


@dataclass(frozen=True)
class PendingRule:
    kind: Literal["stream", "regex", "title"]
    value: str
    note: str | None


@dataclass(frozen=True)
class PendingQuietHours:
    weekdays: int
    start_minute: int
    minutes: int


@dataclass(frozen=True)
class RegexRule:
    id: int
    pattern: str


@dataclass(frozen=True)
class IgnoreRules:
    # Each value maps to the rule that holds it, the lowest id when two rules hold one value.
    fingerprints: Mapping[str, int]
    whole_stream: int | None
    regexes: tuple[RegexRule, ...]
    titles: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class PatternCount:
    level: int | None
    count: int
    first_seen_ms: int
    last_seen_ms: int


@dataclass(frozen=True)
class RunCounts:
    started_ms: int
    finished_ms: int
    events_read: int
    candidates: int
    patterns: int
    known_or_ignored: int
    new_issues: int
    truncated_streams: int
    error: str | None
    triaged: int = 0
    # Millionths of a dollar.
    model_cost_micro: int = 0
    digest_items: int = 0
    alerts: int = 0
    # Candidate lines an ignore rule took, and those of patterns that raised nothing new.
    ignored_events: int = 0
    known_events: int = 0


# --- sources -----------------------------------------------------------------------------------


async def enabled_sources(conn: AsyncConnection, ids: Collection[int]) -> list[StoredSource]:
    rows = await conn.execute(
        select(
            sources.c.id,
            sources.c.name,
            sources.c.first_read_ms,
            sources.c.first_reached_ms,
            sources.c.first_checked_ms,
        )
        .where(sources.c.id.in_(list(ids)), sources.c.enabled)
        .order_by(sources.c.id)
    )
    return [StoredSource(*row) for row in rows]


async def mark_first_read(conn: AsyncConnection, source_id: int, now_ms: int) -> None:
    """The source's first read has ended; later passes leave the moment as it is."""
    await conn.execute(
        update(sources)
        .where(sources.c.id == source_id, sources.c.first_read_ms.is_(None))
        .values(first_read_ms=now_ms)
    )


async def mark_unreachable(
    conn: AsyncConnection, source_id: int, message: str, now_ms: int
) -> int | None:
    """Record why the source cannot be read, and return since when it has not been, or None
    when the source has been removed."""
    result = await conn.execute(
        update(sources)
        .where(sources.c.id == source_id)
        .values(
            last_error=message,
            unreachable_since_ms=func.coalesce(sources.c.unreachable_since_ms, now_ms),
        )
        .returning(sources.c.unreachable_since_ms)
    )
    since_ms = result.scalar()
    if since_ms is None:
        return None
    # A pass that began before the source was turned off ends after it; a source not read is
    # neither in reach nor out of it, so no period opens again.
    if await conn.scalar(select(sources.c.enabled).where(sources.c.id == source_id)):
        await open_outage(conn, source_id, int(since_ms), now_ms)
    return int(since_ms)


async def source_exists(conn: AsyncConnection, source_id: int) -> bool:
    found = await conn.execute(select(sources.c.id).where(sources.c.id == source_id))
    return found.first() is not None


# A source unreachable for at least this long starts its rules' quiet time again. Shorter outages,
# such as a host that reboots for updates, leave it, or such a host would never be told of a rule
# it no longer needs.
RESTART_AFTER_OUTAGE_MS = 24 * 60 * 60 * 1000


async def mark_reachable(conn: AsyncConnection, source_id: int, now_ms: int) -> None:
    since_ms = await conn.scalar(
        select(sources.c.unreachable_since_ms).where(sources.c.id == source_id)
    )
    if since_ms is not None and now_ms - since_ms >= RESTART_AFTER_OUTAGE_MS:
        await _restart_rule_counts(conn, now_ms, source_id=source_id)
    await conn.execute(
        update(sources)
        .where(sources.c.id == source_id)
        .values(
            last_error=None,
            unreachable_since_ms=None,
            last_ok_ms=now_ms,
        )
    )
    await close_outage(conn, source_id, now_ms)


async def mark_reached(
    conn: AsyncConnection, source_id: int, now_ms: int, *, checked: bool
) -> None:
    """A pass reached the source, and read its checks when `checked`. Only a pass counts towards
    the first read: an agent's hello at pairing reaches it without reading anything."""
    values: dict[str, Any] = {"first_reached_ms": func.coalesce(sources.c.first_reached_ms, now_ms)}
    if checked:
        values["first_checked_ms"] = func.coalesce(sources.c.first_checked_ms, now_ms)
        values["last_checked_ms"] = now_ms
    await conn.execute(update(sources).where(sources.c.id == source_id).values(**values))


# --- streams -----------------------------------------------------------------------------------


async def get_stream(conn: AsyncConnection, source_id: int, key: str) -> StoredStream | None:
    c = streams.c
    row = (
        await conn.execute(
            select(
                c.id,
                c.checkpoint,
                c.restart_count,
                c.restart_samples,
                c.unhealthy_since_ms,
                c.finished_ms,
                c.container_id,
                c.image_id,
                c.created_ms,
                c.status,
                c.first_seen_ms,
                c.started_ms,
                c.last_event_ms,
            ).where(c.source_id == source_id, c.key == key)
        )
    ).one_or_none()
    if row is None:
        return None
    snapshot = StreamSnapshot(
        restart_count=row.restart_count,
        restart_samples=tuple((int(ms), int(n)) for ms, n in row.restart_samples),
        unhealthy_since_ms=row.unhealthy_since_ms,
        finished_ms=row.finished_ms,
        container_id=row.container_id,
        image_id=row.image_id,
        created_ms=row.created_ms,
        status=row.status,
        first_seen_ms=row.first_seen_ms,
        started_ms=row.started_ms,
    )
    return StoredStream(row.id, snapshot, row.checkpoint, row.last_event_ms)


async def save_stream(
    conn: AsyncConnection,
    source_id: int,
    info: StreamInfo,
    snapshot: StreamSnapshot,
    now_ms: int,
    *,
    error: str | None = None,
) -> int:
    values: dict[str, Any] = {
        "name": info.name,
        "container_id": info.container_id,
        "image": info.image,
        "image_id": snapshot.image_id,
        "created_ms": info.created_ms,
        "log_driver": info.log_driver,
        "logs_available": info.logs_available,
        "ignored": info.ignored,
        "status": info.state.status,
        "health": info.state.health,
        "restart_count": snapshot.restart_count,
        "restart_samples": [list(s) for s in snapshot.restart_samples],
        "unhealthy_since_ms": snapshot.unhealthy_since_ms,
        "finished_ms": snapshot.finished_ms,
        "started_ms": snapshot.started_ms,
        "last_listed_ms": now_ms,
        "gone": False,
        "last_error": error,
        "error_since_ms": None
        if error is None
        else func.coalesce(streams.c.error_since_ms, now_ms),
    }
    c = streams.c
    existing = (
        await conn.execute(
            select(c.id, c.gone, c.ignored, c.logs_available, c.error_since_ms).where(
                c.source_id == source_id, c.key == info.key
            )
        )
    ).first()
    if existing is not None:
        if _watched_again(existing, info, error, now_ms):
            await _restart_rule_counts(conn, now_ms, stream_id=existing.id)
        # An update by id, not an upsert: SQLite takes a value of the sequence for every upsert,
        # whether it inserts or not, and a stream is saved on every pass.
        await conn.execute(update(streams).where(c.id == existing.id).values(values))
        return int(existing.id)
    statement = insert(streams).values(
        source_id=source_id,
        key=info.key,
        first_seen_ms=now_ms,
        **(values | {"error_since_ms": None if error is None else now_ms}),
    )
    result = await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[streams.c.source_id, streams.c.key], set_=values
        ).returning(streams.c.id)
    )
    stream_id = int(result.scalar_one())
    await _apply_pending_stream(conn, source_id, info.key, stream_id, now_ms)
    return stream_id


def _watched_again(existing: Any, info: StreamInfo, error: str | None, now_ms: int) -> bool:
    """Whether the stream is back in view after a time it was not, which says nothing about
    whether its rules are still needed."""
    if existing.gone:
        return True
    # An owner's choice, not a blip, so there is no grace as there is for a failing read.
    if (existing.ignored and not info.ignored) or (
        not existing.logs_available and info.logs_available
    ):
        return True
    since_ms = existing.error_since_ms
    return error is None and since_ms is not None and now_ms - since_ms >= RESTART_AFTER_OUTAGE_MS


async def add_pending_stream(
    conn: AsyncConnection,
    source_id: int,
    key: str,
    pin: str | None,
    rules: list[PendingRule],
    quiet_hours: Sequence[PendingQuietHours] = (),
    facts: Sequence[str] = (),
    routines: Sequence[Mapping[str, Any]] = (),
) -> None:
    """Hold a restored stream's pin, rules, quiet hours, facts and routines until the source
    first lists the stream. A routine is held as `routines.held` gives it."""
    await conn.execute(
        insert(pending_streams).values(
            source_id=source_id,
            key=key,
            pin=pin,
            rules=[{"kind": r.kind, "value": r.value, "note": r.note} for r in rules],
            quiet_hours=[
                {"weekdays": h.weekdays, "start_minute": h.start_minute, "minutes": h.minutes}
                for h in quiet_hours
            ],
            facts=list(facts),
            routines=[dict(r) for r in routines],
        )
    )


async def has_pending_stream(conn: AsyncConnection, source_id: int, key: str) -> bool:
    found = await conn.execute(
        select(pending_streams.c.key).where(
            pending_streams.c.source_id == source_id, pending_streams.c.key == key
        )
    )
    return found.first() is not None


async def _apply_pending_stream(
    conn: AsyncConnection, source_id: int, key: str, stream_id: int, now_ms: int
) -> None:
    held = (
        await conn.execute(
            delete(pending_streams)
            .where(pending_streams.c.source_id == source_id, pending_streams.c.key == key)
            .returning(
                pending_streams.c.pin,
                pending_streams.c.rules,
                pending_streams.c.quiet_hours,
                pending_streams.c.facts,
                pending_streams.c.routines,
            )
        )
    ).first()
    if held is None:
        return
    source = (
        await conn.execute(select(streams.c.source_id).where(streams.c.id == stream_id))
    ).scalar_one()
    for routine in held.routines:
        await routine_store.create_held(conn, routine, source, stream_id, now_ms)
    if held.pin is not None:
        # Only an owner's pin is ever held: a restore carries what the file recorded.
        await conn.execute(
            update(streams)
            .where(streams.c.id == stream_id)
            .values(pin=held.pin, pin_origin="owner")
        )
    # A new stream has no issues, so the rules need none of the resolving `add_rule` does.
    for rule in held.rules:
        await insert_rule(
            conn,
            kind=rule["kind"],
            stream_id=stream_id,
            value=rule["value"],
            note=rule["note"],
            now_ms=now_ms,
        )
    for hours in held.quiet_hours:
        # What a restore holds is what a file the owner wrote or exported said, whatever made the
        # hours first, so they are the owner's.
        await quiet_hours.add(
            conn,
            stream_id=stream_id,
            weekdays=hours["weekdays"],
            start_minute=hours["start_minute"],
            minutes=hours["minutes"],
            now_ms=now_ms,
            origin="owner",
        )
    dropped = 0
    for text in held.facts:
        # A listing pass must not fail on a fact that no longer fits: the owner may have added
        # facts of their own since the restore, and the hub holds a hundred at most.
        try:
            await fact_store.add(
                conn, text=text, stream_id=stream_id, now_ms=now_ms, origin="owner"
            )
        except ValueError:
            dropped += 1
    if dropped:
        # The count only: a fact is the owner's private note.
        logger.warning(
            "Left out %d fact%s a restore held for a stream, as %s no longer fitted.",
            dropped,
            "" if dropped == 1 else "s",
            "it" if dropped == 1 else "they",
        )


async def insert_rule(
    conn: AsyncConnection,
    *,
    kind: str,
    stream_id: int | None,
    value: str,
    note: str | None,
    now_ms: int,
) -> int:
    result = await conn.execute(
        insert(ignore_rules)
        .values(kind=kind, stream_id=stream_id, value=value, note=note, created_ms=now_ms)
        .returning(ignore_rules.c.id)
    )
    return int(result.scalar_one())


async def set_stream_error(
    conn: AsyncConnection, stream_id: int, message: str, now_ms: int
) -> None:
    # Its source listed it, so it is there even though its logs could not be read.
    was_gone = await conn.scalar(select(streams.c.gone).where(streams.c.id == stream_id))
    if was_gone:
        await _restart_rule_counts(conn, now_ms, stream_id=stream_id)
    await conn.execute(
        update(streams)
        .where(streams.c.id == stream_id)
        .values(
            last_error=message,
            error_since_ms=func.coalesce(streams.c.error_since_ms, now_ms),
            gone=False,
            last_listed_ms=now_ms,
        )
    )


async def mark_listed(
    conn: AsyncConnection, source_id: int, listed: Collection[str], now_ms: int
) -> None:
    # Before any stream is read, so that a pass cut short still knows which came back.
    keys = list(listed)
    back = await conn.execute(
        select(streams.c.id).where(
            streams.c.source_id == source_id, streams.c.key.in_(keys), streams.c.gone
        )
    )
    for row in back:
        await _restart_rule_counts(conn, now_ms, stream_id=row.id)
    await conn.execute(
        update(streams)
        .where(streams.c.source_id == source_id, streams.c.key.in_(keys))
        .values(gone=False, last_listed_ms=now_ms)
    )


async def mark_gone(conn: AsyncConnection, source_id: int, listed: Collection[str]) -> None:
    await conn.execute(
        update(streams)
        .where(streams.c.source_id == source_id, streams.c.key.not_in(list(listed)))
        .values(gone=True)
    )


async def record_change(
    conn: AsyncConnection, stream_id: int, at_ms: int, kind: str, detail: Mapping[str, str]
) -> None:
    await conn.execute(
        insert(stream_changes).values(stream_id=stream_id, at_ms=at_ms, kind=kind, detail=detail)
    )


async def claim_checkpoint(
    conn: AsyncConnection, stream_id: int, previous: str | None, checkpoint: str
) -> bool:
    """Move the stream's checkpoint on, only if it is still where this run read it from."""
    result = await conn.execute(
        update(streams)
        .where(streams.c.id == stream_id, streams.c.checkpoint.is_not_distinct_from(previous))
        .values(checkpoint=checkpoint)
    )
    return result.rowcount == 1


async def save_last_event(
    conn: AsyncConnection, stream_id: int, last_event_ms: int, found: Sequence[Burst] = ()
) -> list[Burst]:
    """Move the stream's last event on, and its present burst with it; return the bursts the
    batch closed, which the caller writes."""
    c = streams.c
    row = (
        await conn.execute(
            select(c.last_event_ms, c.burst_start_ms, c.burst_lines).where(c.id == stream_id)
        )
    ).one()
    present = (
        None
        if row.burst_start_ms is None or row.last_event_ms is None
        else Burst(row.burst_start_ms, row.last_event_ms, row.burst_lines or 0)
    )
    closed, current = settle(present, found)
    # Batches are not in time order across reads, so the latest event is the larger of the two.
    latest = func.max(func.coalesce(c.last_event_ms, last_event_ms), last_event_ms)
    values: dict[str, Any] = {"last_event_ms": latest}
    if current is not None:
        values |= {"burst_start_ms": current.start_ms, "burst_lines": current.lines}
    await conn.execute(update(streams).where(c.id == stream_id).values(**values))
    return closed


async def last_event_ms(conn: AsyncConnection, stream_id: int) -> int | None:
    result = await conn.execute(select(streams.c.last_event_ms).where(streams.c.id == stream_id))
    value = result.scalar_one()
    return None if value is None else int(value)


async def add_stream_hours(
    conn: AsyncConnection, stream_id: int, hours: Mapping[int, tuple[int, int]]
) -> None:
    if not hours:
        return
    statement = insert(stream_hours)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[stream_hours.c.stream_id, stream_hours.c.hour_ms],
            set_={
                "events": stream_hours.c.events + statement.excluded.events,
                "candidates": stream_hours.c.candidates + statement.excluded.candidates,
            },
        ),
        [
            {"stream_id": stream_id, "hour_ms": hour, "events": events, "candidates": candidates}
            for hour, (events, candidates) in hours.items()
        ],
    )


async def mark_read_hour(conn: AsyncConnection, stream_id: int, hour_ms: int) -> None:
    await conn.execute(
        insert(stream_read_hours)
        .values(stream_id=stream_id, hour_ms=hour_ms)
        .on_conflict_do_nothing()
    )


# A stream counts as steady when it logged in nine hours out of ten over the hours this many
# before it went quiet. The runner's silence check reads them, and housekeeping spares them.
STEADY_HOURS = 72


async def busy_hours(conn: AsyncConnection, stream_id: int, after_ms: int, until_ms: int) -> int:
    """How many hours in (after_ms, until_ms] the stream logged in."""
    c = stream_hours.c
    result = await conn.execute(
        select(func.count()).where(
            c.stream_id == stream_id, c.hour_ms > after_ms, c.hour_ms <= until_ms, c.events > 0
        )
    )
    return int(result.scalar_one())


# The one row per stream that counts the events of patterns past the cap. A fingerprint is hex,
# so no pattern's row can take this key.
OVERFLOW = "overflow"


def merged_count(previous: PatternCount | None, more: PatternCount) -> PatternCount:
    if previous is None:
        return more
    levels = [lv for lv in (previous.level, more.level) if lv is not None]
    return PatternCount(
        max(levels) if levels else None,
        previous.count + more.count,
        min(previous.first_seen_ms, more.first_seen_ms),
        max(previous.last_seen_ms, more.last_seen_ms),
    )


async def known_fingerprints(conn: AsyncConnection, stream_id: int) -> frozenset[str]:
    """Every fingerprint the stream's pattern index holds, the overflow row's included, which is
    at most the cap on patterns and one more."""
    c = patterns.c
    rows = await conn.execute(select(c.fingerprint).where(c.stream_id == stream_id))
    return frozenset(rows.scalars())


async def stream_templates(conn: AsyncConnection, stream_id: int) -> dict[str, str | None]:
    """Every fingerprint the stream's pattern index holds, the overflow row's included, with its
    template where one is stored: at most the cap on patterns and one more."""
    c = patterns.c
    rows = await conn.execute(select(c.fingerprint, c.template).where(c.stream_id == stream_id))
    return {fp: template for fp, template in rows}


async def retitle_issues(
    conn: AsyncConnection, source_id: int, stream_id: int, titles: Mapping[str, str]
) -> None:
    """Name a stream's log issues by their widened templates, so that an issue its lines joined
    is not named by the first value it saw."""
    c = issues.c
    for key, title in titles.items():
        await conn.execute(
            update(issues)
            .where(
                c.source_id == source_id, c.stream_id == stream_id, c.kind == "log", c.key == key
            )
            .values(title=title)
        )


async def routine_issues(
    conn: AsyncConnection, source_id: int, stream_id: int, keys: Sequence[str]
) -> dict[str, int]:
    """Of these patterns, those whose log issue the model judged noise as a first sighting and
    the pass settled as routine (`store.triage.settle_routine`), by key, with the issue's id."""
    c = issues.c
    e = issue_events.c
    settled = (
        select(e.issue_id)
        .where(e.type == "resolved", func.json_extract(e.detail, "$.by") == "routine")
        .scalar_subquery()
    )
    found: dict[str, int] = {}
    for start in range(0, len(keys), _CHUNK):
        rows = await conn.execute(
            select(c.key, c.id).where(
                c.source_id == source_id,
                c.stream_id == stream_id,
                c.kind == "log",
                c.key.in_(keys[start : start + _CHUNK]),
                c.status == "resolved",
                c.severity == "ignore",
                c.id.in_(settled),
            )
        )
        found.update({key: issue_id for key, issue_id in rows})
    return found


async def surge_issue(
    conn: AsyncConnection, issue_id: int, now_ms: int, lines: int, times: int
) -> None:
    """Make a routine issue worse, so that triage judges it again and never reuses its verdict:
    its lines came at `times` their usual rate."""
    c = issues.c
    await conn.execute(
        update(issues)
        .where(c.id == issue_id, c.status == "resolved")
        .values(
            status="worse",
            resolved_ms=None,
            escalated_ms=now_ms,
            episode_started_ms=now_ms,
            onset_ms=now_ms,
            last_seen_ms=now_ms,
            count=c.count + lines,
            clear_runs=0,
        )
    )
    await conn.execute(
        insert(issue_events).values(
            issue_id=issue_id,
            at_ms=now_ms,
            type="escalated",
            detail={"by": "surge", "lines": lines, "times_usual": times},
        )
    )


async def _known_patterns(
    conn: AsyncConnection, stream_id: int, fingerprints: Sequence[str]
) -> dict[str, Burst | None]:
    """The fingerprints the index already holds, each with the burst it has open."""
    c = patterns.c
    known: dict[str, Burst | None] = {}
    for start in range(0, len(fingerprints), _CHUNK):
        rows = await conn.execute(
            select(c.fingerprint, c.last_seen_ms, c.burst_start_ms, c.burst_lines).where(
                c.stream_id == stream_id, c.fingerprint.in_(fingerprints[start : start + _CHUNK])
            )
        )
        for fp, last_seen_ms, burst_start_ms, burst_lines in rows:
            known[fp] = (
                None
                if burst_start_ms is None
                else Burst(burst_start_ms, last_seen_ms, burst_lines or 0)
            )
    return known


async def add_patterns(
    conn: AsyncConnection,
    stream_id: int,
    counts: Mapping[str, PatternCount],
    *,
    cap: int,
    bursts: Mapping[str, Sequence[Burst]] | None = None,
    templates: Mapping[str, str] | None = None,
) -> list[tuple[str, Burst]]:
    """Count a batch's patterns in, with the bursts each had open moved on; return the bursts
    the batch closed, which the caller writes. A stream holds at most `cap` rows of patterns:
    the events of a new pattern past that are counted in its overflow row, so that a log writing
    a new line every time cannot grow the index without bound. The overflow row keeps no
    burst, since it is no one pattern."""
    if not counts:
        return []
    c = patterns.c
    held = (
        await conn.execute(
            select(func.count()).where(c.stream_id == stream_id, c.fingerprint != OVERFLOW)
        )
    ).scalar_one()
    known = await _known_patterns(conn, stream_id, list(counts))
    room = max(cap - held, 0)
    kept: dict[str, PatternCount] = {}
    overflow: PatternCount | None = None
    for fp, count in counts.items():
        if fp in known:
            kept[fp] = count
        elif room > 0 and fp != OVERFLOW:
            room -= 1
            kept[fp] = count
        else:
            overflow = merged_count(overflow, count)
    if overflow is not None:
        kept[OVERFLOW] = overflow
    closed: list[tuple[str, Burst]] = []
    open_: dict[str, Burst | None] = {}
    for fp in kept:
        if fp == OVERFLOW:
            open_[fp] = None
            continue
        ended, open_[fp] = settle(known.get(fp), (bursts or {}).get(fp, ()))
        closed.extend((fp, burst) for burst in ended)
    statement = insert(patterns)
    new = statement.excluded
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[c.stream_id, c.fingerprint],
            set_={
                "level": func.max(func.coalesce(c.level, new.level), func.coalesce(new.level, 0)),
                "count": c.count + new.count,
                "first_seen_ms": func.min(c.first_seen_ms, new.first_seen_ms),
                "last_seen_ms": func.max(c.last_seen_ms, new.last_seen_ms),
                "burst_start_ms": func.coalesce(new.burst_start_ms, c.burst_start_ms),
                "burst_lines": func.coalesce(new.burst_lines, c.burst_lines),
                # A template widens and never narrows, so the newest is the one to keep.
                "template": func.coalesce(new.template, c.template),
            },
        ),
        [
            {
                "stream_id": stream_id,
                "fingerprint": fp,
                "level": p.level,
                "count": p.count,
                "first_seen_ms": p.first_seen_ms,
                "last_seen_ms": p.last_seen_ms,
                "burst_start_ms": None if (b := open_[fp]) is None else b.start_ms,
                "burst_lines": None if b is None else b.lines,
                "template": None if fp == OVERFLOW else (templates or {}).get(fp),
            }
            for fp, p in kept.items()
        ],
    )
    return closed


async def get_ignore_rules(conn: AsyncConnection, stream_id: int | None) -> IgnoreRules:
    """The rules that apply to a stream, or with None to a stream not stored yet: the global
    ones."""
    c = ignore_rules.c
    rows = await conn.execute(
        select(c.id, c.kind, c.stream_id, c.value)
        .where(or_(c.stream_id == stream_id, c.stream_id.is_(None)))
        .order_by(c.id)
        .limit(MAX_RULES)
    )
    fingerprints: dict[str, int] = {}
    titles: dict[str, int] = {}
    regexes: list[RegexRule] = []
    whole_stream: int | None = None
    # In id order, so the first rule to hold a value is the lowest.
    for rule_id, kind, rule_stream, value in rows:
        if kind == "fingerprint":
            fingerprints.setdefault(value, rule_id)
        elif kind == "stream":
            if whole_stream is None and stream_id is not None and rule_stream == stream_id:
                whole_stream = rule_id
        elif kind == "regex":
            regexes.append(RegexRule(rule_id, value))
        elif kind == "title" and stream_id is not None and rule_stream == stream_id:
            titles.setdefault(value, rule_id)
    return IgnoreRules(fingerprints, whole_stream, tuple(regexes), titles)


async def set_rule_problem(conn: AsyncConnection, rule_id: int, problem: str) -> None:
    # The owner may have deleted the rule meanwhile, which leaves nothing to mark.
    await conn.execute(
        update(ignore_rules).where(ignore_rules.c.id == rule_id).values(problem=problem)
    )


async def note_rule_matches(conn: AsyncConnection, matched: Mapping[int, int], now_ms: int) -> None:
    # The pass's time and not the line's, so that a backlog read late still shows the rule is
    # in use now. A rule the owner deleted meanwhile matches no row, and so is left out.
    for rule_id, count in matched.items():
        await conn.execute(
            update(ignore_rules)
            .where(ignore_rules.c.id == rule_id)
            .values(matches=ignore_rules.c.matches + count, last_matched_ms=now_ms)
        )


# --- issues ------------------------------------------------------------------------------------

_STATE_COLUMNS = (
    "status",
    "first_seen_ms",
    "last_seen_ms",
    "count",
    "episode_started_ms",
    "resolved_ms",
    "escalated_ms",
    "baseline_per_hour",
    "flapping",
    "returns",
    "clear_runs",
)


def _state_values(state: IssueState) -> dict[str, Any]:
    values = {name: getattr(state, name) for name in _STATE_COLUMNS}
    values["status"] = str(state.status)
    values["returns"] = list(state.returns)
    values["onset_ms"] = state.began_ms
    return values


def _stored(row: Any) -> StoredIssue:
    state = IssueState(
        status=Status(row.status),
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        count=row.count,
        episode_started_ms=row.episode_started_ms,
        resolved_ms=row.resolved_ms,
        escalated_ms=row.escalated_ms,
        baseline_per_hour=row.baseline_per_hour,
        flapping=row.flapping,
        returns=tuple(int(r) for r in row.returns),
        clear_runs=row.clear_runs,
        onset_ms=row.onset_ms,
    )
    return StoredIssue(
        row.id,
        row.kind,
        row.key,
        state,
        row.muted_until_ms,
        row.severity,
        row.maintenance_id,
        row.quiet_hours_id,
        row.quiet_until_ms,
    )


_ISSUE_COLUMNS = (
    issues.c.id,
    issues.c.kind,
    issues.c.key,
    issues.c.muted_until_ms,
    issues.c.severity,
    issues.c.maintenance_id,
    issues.c.quiet_hours_id,
    issues.c.quiet_until_ms,
    issues.c.onset_ms,
    *(issues.c[name] for name in _STATE_COLUMNS),
)


def _same_stream(source_id: int, stream_id: int | None) -> Any:
    if stream_id is None:
        return and_(issues.c.source_id == source_id, issues.c.stream_id.is_(None))
    return issues.c.stream_id == stream_id


async def find_issues(
    conn: AsyncConnection, source_id: int, stream_id: int | None, kind: str, keys: Collection[str]
) -> dict[str, StoredIssue]:
    found: dict[str, StoredIssue] = {}
    wanted = list(keys)
    for start in range(0, len(wanted), _CHUNK):
        rows = await conn.execute(
            select(*_ISSUE_COLUMNS)
            .where(
                _same_stream(source_id, stream_id),
                issues.c.kind == kind,
                issues.c.key.in_(wanted[start : start + _CHUNK]),
            )
            .order_by(issues.c.id.desc())
        )
        # The oldest issue for a key wins, as it always has.
        found.update((row.key, _stored(row)) for row in rows)
    return found


def _capped(rows: list[StoredIssue]) -> list[StoredIssue]:
    global _cap_reported
    if len(rows) >= MAX_OPEN_ISSUES and not _cap_reported:
        _cap_reported = True
        logger.warning(
            "More than %d open issues were found for one stream; the rest are not checked for "
            "resolution until fewer are open.",
            MAX_OPEN_ISSUES,
        )
    return rows


async def get_issue(conn: AsyncConnection, issue_id: int) -> StoredIssue | None:
    row = (await conn.execute(select(*_ISSUE_COLUMNS).where(issues.c.id == issue_id))).first()
    return None if row is None else _stored(row)


async def unresolved_issues(
    conn: AsyncConnection, source_id: int, stream_id: int | None, kind: str
) -> list[StoredIssue]:
    rows = await conn.execute(
        select(*_ISSUE_COLUMNS)
        .where(
            _same_stream(source_id, stream_id),
            issues.c.kind == kind,
            issues.c.status != str(Status.RESOLVED),
        )
        .order_by(issues.c.id)
        .limit(MAX_OPEN_ISSUES)
    )
    return _capped([_stored(row) for row in rows])


async def unresolved_issues_of_gone_streams(
    conn: AsyncConnection, source_id: int
) -> list[StoredIssue]:
    gone = select(streams.c.id).where(streams.c.source_id == source_id, streams.c.gone)
    rows = await conn.execute(
        select(*_ISSUE_COLUMNS)
        .where(issues.c.stream_id.in_(gone), issues.c.status != str(Status.RESOLVED))
        .order_by(issues.c.id)
        .limit(MAX_OPEN_ISSUES)
    )
    return _capped([_stored(row) for row in rows])


async def create_issue(
    conn: AsyncConnection,
    key: IssueKey,
    state: IssueState,
    *,
    title: str,
    level: int | None,
    hard_rule: bool,
    baseline: bool,
) -> int:
    result = await conn.execute(
        insert(issues)
        .values(
            source_id=key.source_id,
            stream_id=key.stream_id,
            kind=key.kind,
            key=key.key,
            title=title,
            level=level,
            hard_rule=hard_rule,
            baseline=baseline,
            **_state_values(state),
        )
        .returning(issues.c.id)
    )
    return int(result.scalar_one())


async def update_issue(
    conn: AsyncConnection, issue_id: int, state: IssueState, *, level: int | None = None
) -> None:
    values = _state_values(state)
    if state.status in (Status.WORSE, Status.RETURNED):
        # The last verdict was on what the issue was, so its severity no longer holds; until a
        # new verdict the issue has none, as a new one has none, and the needs list shows it.
        values["severity"] = None
    if level is not None:
        values["level"] = func.max(func.coalesce(issues.c.level, level), level)
    await conn.execute(update(issues).where(issues.c.id == issue_id).values(**values))


async def hour_counts(
    conn: AsyncConnection, issue_ids: Collection[int], from_ms: int, until_ms: int
) -> dict[int, dict[int, int]]:
    """Each issue's count per hour for the hours in [from_ms, until_ms], by issue id."""
    c = issue_hours.c
    counts: dict[int, dict[int, int]] = {}
    wanted = list(issue_ids)
    for start in range(0, len(wanted), _CHUNK):
        rows = await conn.execute(
            select(c.issue_id, c.hour_ms, c.count).where(
                c.issue_id.in_(wanted[start : start + _CHUNK]),
                c.hour_ms >= from_ms,
                c.hour_ms <= until_ms,
            )
        )
        for issue_id, hour, count in rows:
            counts.setdefault(int(issue_id), {})[int(hour)] = int(count)
    return counts


async def add_issue_hours(conn: AsyncConnection, issue_id: int, hours: Mapping[int, int]) -> None:
    if not hours:
        return
    statement = insert(issue_hours)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[issue_hours.c.issue_id, issue_hours.c.hour_ms],
            set_={"count": issue_hours.c.count + statement.excluded.count},
        ),
        [{"issue_id": issue_id, "hour_ms": h, "count": n} for h, n in hours.items()],
    )


async def add_samples(
    conn: AsyncConnection,
    issue_id: int,
    *,
    first: Sequence[Sample],
    recent: Sequence[Sample],
    keep_first: int,
    keep_recent: int,
) -> None:
    """Keep an issue's first samples once, and its latest `keep_recent` across every run."""
    c = issue_samples.c
    have_first = (
        await conn.execute(select(func.count()).where(c.issue_id == issue_id, c.slot == "first"))
    ).scalar_one()
    chosen_first = list(first[: max(keep_first - have_first, 0)])
    # A line kept as one of the first is not kept again as a recent one.
    recent = [sample for sample in recent if sample not in chosen_first]
    rows = [
        {
            "issue_id": issue_id,
            "at_ms": sample.at_ms,
            "slot": slot,
            "text": sample.text,
            "context": list(sample.context) or None,
        }
        for slot, chosen in (("first", chosen_first), ("recent", recent))
        for sample in chosen
    ]
    if not rows:
        return
    await conn.execute(insert(issue_samples), rows)
    if not recent:
        return
    kept = (
        select(c.id)
        .where(c.issue_id == issue_id, c.slot == "recent")
        .order_by(c.at_ms.desc(), c.id.desc())
        .limit(keep_recent)
    )
    await conn.execute(
        delete(issue_samples).where(c.issue_id == issue_id, c.slot == "recent", c.id.not_in(kept))
    )


async def add_transitions(
    conn: AsyncConnection,
    issue_id: int,
    now_ms: int,
    transitions: Sequence[Transition],
    detail: Mapping[str, str] | None = None,
) -> None:
    if not transitions:
        return
    await conn.execute(
        insert(issue_events),
        [
            {"issue_id": issue_id, "at_ms": now_ms, "type": str(t), "detail": dict(detail or {})}
            for t in transitions
        ],
    )


# --- runs --------------------------------------------------------------------------------------


async def insert_run(conn: AsyncConnection, counts: RunCounts) -> int:
    result = await conn.execute(
        insert(runs)
        .values(
            started_ms=counts.started_ms,
            finished_ms=counts.finished_ms,
            events_read=counts.events_read,
            candidates=counts.candidates,
            patterns=counts.patterns,
            known_or_ignored=counts.known_or_ignored,
            new_issues=counts.new_issues,
            truncated_streams=counts.truncated_streams,
            error=counts.error,
            triaged=counts.triaged,
            model_cost_micro=counts.model_cost_micro,
            digest_items=counts.digest_items,
            alerts=counts.alerts,
            ignored_events=counts.ignored_events,
            known_events=counts.known_events,
        )
        .returning(runs.c.id)
    )
    return int(result.scalar_one())


async def last_pass_ended_ms(conn: AsyncConnection) -> int | None:
    """When the latest recorded pass ended, whichever process ran it, or began if its end was not
    recorded."""
    row = (
        await conn.execute(
            select(func.coalesce(runs.c.finished_ms, runs.c.started_ms))
            .order_by(runs.c.id.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else int(row[0])


# --- the run lease -----------------------------------------------------------------------------

LEASE_KEY = "lease.run"


def _lease_expiry() -> Any:
    # A value that is not JSON, or has no expiry, counts as expired, so that it cannot block every
    # run for good. CASE keeps json_extract away from text that is not JSON, which it rejects.
    value = settings.c.value
    return case(
        (func.json_valid(value), func.coalesce(func.json_extract(value, "$.expires_ms"), 0)),
        else_=0,
    )


def _lease_value(holder: str, expires_ms: int, owner: Mapping[str, object]) -> dict[str, object]:
    return {**owner, "holder": holder, "expires_ms": expires_ms}


async def take_lease(
    conn: AsyncConnection,
    holder: str,
    now_ms: int,
    expires_ms: int,
    owner: Mapping[str, object] | None = None,
) -> bool:
    """Take the run lease if no one holds it, or its holder's has expired. An expiry twice as far
    ahead as a lease is given means the clock went back, and counts as expired too."""
    statement = insert(settings).values(
        key=LEASE_KEY, value=_lease_value(holder, expires_ms, owner or {})
    )
    expiry = _lease_expiry()
    result = await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[settings.c.key],
            set_={"value": statement.excluded.value},
            where=or_(expiry <= now_ms, expiry > 2 * expires_ms - now_ms),
        ).returning(settings.c.key)
    )
    return result.first() is not None


async def lease_held(conn: AsyncConnection, now_ms: int) -> bool:
    """Whether a pass holds the run lease now, in this process or another."""
    result = await conn.execute(
        select(settings.c.key).where(settings.c.key == LEASE_KEY, _lease_expiry() > now_ms)
    )
    return result.first() is not None


async def renew_lease(
    conn: AsyncConnection,
    holder: str,
    expires_ms: int,
    owner: Mapping[str, object] | None = None,
) -> bool:
    result = await conn.execute(
        update(settings)
        .where(settings.c.key == LEASE_KEY, _lease_holder() == holder)
        .values(value=_lease_value(holder, expires_ms, owner or {}))
        .returning(settings.c.key)
    )
    return result.first() is not None


async def release_lease(conn: AsyncConnection, holder: str) -> None:
    await conn.execute(
        delete(settings).where(settings.c.key == LEASE_KEY, _lease_holder() == holder)
    )


async def reclaim_lease(
    conn: AsyncConnection,
    is_ours: Callable[[Mapping[str, object]], bool],
    has_gone: Callable[[Mapping[str, object]], bool],
) -> bool:
    """Remove the lease if `is_ours` says its holder ran where this process does and `has_gone`
    says that process has ended; never any other lease."""
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == LEASE_KEY))
    ).scalar()
    if raw is None:
        return False
    try:
        value = json.loads(raw)
    except ValueError, RecursionError:
        return False
    if not isinstance(value, dict) or not is_ours(value) or not has_gone(value):
        return False
    # Only the lease as it was read: a run that took it meanwhile keeps it.
    result = await conn.execute(
        delete(settings)
        .where(settings.c.key == LEASE_KEY, cast(settings.c.value, Text) == raw)
        .returning(settings.c.key)
    )
    return result.first() is not None


def _lease_holder() -> Any:
    value = settings.c.value
    return case((func.json_valid(value), func.json_extract(value, "$.holder")), else_=None)


# --- the local source --------------------------------------------------------------------------

LOCAL_KIND = "docker_local"


@dataclass(frozen=True)
class LocalSource:
    id: int
    name: str
    enabled: bool
    last_ok_ms: int | None
    unreachable_since_ms: int | None
    last_error: str | None
    containers: int


async def get_local_source(conn: AsyncConnection) -> LocalSource | None:
    """The local Docker source as the last pass left it, with its containers not gone."""
    containers = (
        select(func.count())
        .where(streams.c.source_id == sources.c.id, ~streams.c.gone)
        .scalar_subquery()
    )
    row = (
        await conn.execute(
            select(
                sources.c.id,
                sources.c.name,
                sources.c.enabled,
                sources.c.last_ok_ms,
                sources.c.unreachable_since_ms,
                sources.c.last_error,
                containers,
            )
            .where(sources.c.kind == LOCAL_KIND)
            .order_by(sources.c.id)
            .limit(1)
        )
    ).first()
    return None if row is None else LocalSource(*row)


async def set_source_enabled(
    conn: AsyncConnection, source_id: int, enabled: bool, now_ms: int
) -> None:
    if enabled:
        was_off = await conn.scalar(
            select(sources.c.id).where(sources.c.id == source_id, sources.c.enabled.is_(False))
        )
        if was_off is not None:
            await _restart_rule_counts(conn, now_ms, source_id=source_id)
    else:
        # A source not read is neither in reach nor out of it, so its period ends here.
        await close_outage(conn, source_id, now_ms)
    await conn.execute(update(sources).where(sources.c.id == source_id).values(enabled=enabled))


async def _restart_rule_counts(
    conn: AsyncConnection,
    now_ms: int,
    *,
    source_id: int | None = None,
    stream_id: int | None = None,
) -> None:
    """Start a stream's rules' and facts' quiet time again once the stream can be read again, since
    the time it could not be read says nothing about whether they are still needed."""
    if stream_id is not None:
        held = ignore_rules.c.stream_id == stream_id
        fact_scope = facts.c.stream_id == stream_id
    elif source_id is not None:
        held = ignore_rules.c.stream_id.in_(
            select(streams.c.id).where(streams.c.source_id == source_id)
        )
        # A stream's fact keeps its source, so this is the source's own facts and its streams'.
        fact_scope = facts.c.source_id == source_id
    else:
        return
    await conn.execute(update(ignore_rules).where(held).values(counted_from_ms=now_ms))
    await conn.execute(update(facts).where(fact_scope).values(counted_from_ms=now_ms))


async def ensure_local_source(conn: AsyncConnection, name: str | None, now_ms: int) -> int:
    """The id of the local Docker source, created if there is none. `name` is the Docker host's
    own name, or None to leave an existing name as it is (and call a new source `local`)."""
    kind = LOCAL_KIND
    # One statement, so that the hub and the run-once command starting together make one row.
    values = select(
        literal(kind),
        literal(name or "local"),
        literal("{}"),
        literal(now_ms),
    ).where(~select(sources.c.id).where(sources.c.kind == kind).exists())
    await conn.execute(
        insert(sources).from_select(["kind", "name", "config", "created_ms"], values)
    )
    source_id = int(
        (
            await conn.execute(
                select(sources.c.id).where(sources.c.kind == kind).order_by(sources.c.id).limit(1)
            )
        ).scalar_one()
    )
    if name is not None:
        await conn.execute(update(sources).where(sources.c.id == source_id).values(name=name))
    return source_id


class NameTaken(ValueError):
    """Another host already has the name. Export refuses two hosts of one name, so the routes
    refuse to make them."""


class AddressTaken(ValueError):
    """Another Home Assistant source already reads this address, so every finding of it would
    come twice."""


def _same_name(name: str) -> Any:
    # Both sides through SQLite's own lower(), so that the check is the same however the stored
    # name was written.
    return func.lower(func.trim(sources.c.name)) == func.lower(name.strip())


def _name_taken(name: str, *, other_than: int | None = None) -> Any:
    held = select(sources.c.id).where(_same_name(name))
    if other_than is not None:
        held = held.where(sources.c.id != other_than)
    return held.exists()


def _url_taken(url: str, *, other_than: int | None = None) -> Any:
    held = select(sources.c.id).where(
        sources.c.kind == HA_KIND, sources.c.config["url"].as_string() == url
    )
    if other_than is not None:
        held = held.where(sources.c.id != other_than)
    return held.exists()


async def name_taken(conn: AsyncConnection, name: str, *, other_than: int | None = None) -> bool:
    return bool(await conn.scalar(select(_name_taken(name, other_than=other_than))))


async def ha_url_taken(conn: AsyncConnection, url: str, *, other_than: int | None = None) -> bool:
    return bool(await conn.scalar(select(_url_taken(url, other_than=other_than))))


async def rename_source(
    conn: AsyncConnection, source_id: int, name: str, *, unique: bool = False
) -> None:
    """With `unique`, raise `NameTaken` and change nothing when another host has the name. The
    local Docker's name is its daemon's, so the hub renames it without asking."""
    rename = update(sources).where(sources.c.id == source_id)
    if unique:
        rename = rename.where(~_name_taken(name, other_than=source_id))
    result = await conn.execute(rename.values(name=name))
    if unique and result.rowcount == 0 and await source_exists(conn, source_id):
        raise NameTaken(name)


async def set_source_network(conn: AsyncConnection, source_id: int, network: str | None) -> None:
    await conn.execute(update(sources).where(sources.c.id == source_id).values(network=network))


# --- Home Assistant sources --------------------------------------------------------------------

HA_KIND = "home_assistant"
HA_TOKEN_PREFIX = "ha_token."  # noqa: S105  (a name, not a secret)


class SourceKept(ValueError):
    """The local Docker source is set by the hub's configuration, so it is turned off, never
    removed."""


@dataclass(frozen=True)
class HaSourceConfig:
    id: int
    # As stored, which the routes that write it check.
    url: object


def ha_token_name(source_id: int) -> str:
    return f"{HA_TOKEN_PREFIX}{source_id}"


async def add_home_assistant_source(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    name: str,
    url: str,
    token: str,
    now_ms: int,
    network: str | None = None,
    unique: bool = False,
) -> int:
    """Add a Home Assistant source with its token sealed. It learns for as long as a new install
    does, so that adding it causes no burst of alerts or spend. With `unique`, raise `NameTaken`
    or `AddressTaken` and add nothing when another source has the name or the address."""
    source_id = await _insert_home_assistant(
        conn,
        box,
        name=name,
        url=url,
        token=token,
        now_ms=now_ms,
        sole=False,
        network=network,
        unique=unique,
    )
    if source_id is None:
        # Only a sole or unique insert can add nothing.
        raise RuntimeError("The Home Assistant source was not added.")
    return source_id


async def add_sole_home_assistant_source(
    conn: AsyncConnection, box: SecretBox, *, name: str, url: str, token: str, now_ms: int
) -> int | None:
    """As add_home_assistant_source, unless there is a Home Assistant source already, when it
    adds nothing and gives None."""
    return await _insert_home_assistant(
        conn, box, name=name, url=url, token=token, now_ms=now_ms, sole=True, unique=True
    )


async def _insert_home_assistant(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    name: str,
    url: str,
    token: str,
    now_ms: int,
    sole: bool,
    network: str | None = None,
    unique: bool = False,
) -> int | None:
    values = select(
        literal(HA_KIND),
        literal(name),
        literal(json.dumps({"url": url})),
        literal(network),
        literal(now_ms),
    )
    if sole:
        # One statement, so that two requests at once cannot both find there is none.
        values = values.where(~select(sources.c.id).where(sources.c.kind == HA_KIND).exists())
    if unique:
        # In the insert itself, so that two requests at once cannot both find the name free.
        values = values.where(~_name_taken(name), ~_url_taken(url))
    result = await conn.execute(
        insert(sources)
        .from_select(["kind", "name", "config", "network", "created_ms"], values)
        .returning(sources.c.id)
    )
    found = result.scalar()
    if found is None:
        if unique and not (sole and await ha_source_urls(conn)):
            if await name_taken(conn, name):
                raise NameTaken(name)
            raise AddressTaken(url)
        return None
    source_id = int(found)
    await put_secret(conn, box, ha_token_name(source_id), token, now_ms)
    return source_id


async def replace_ha_token(
    conn: AsyncConnection, box: SecretBox, source_id: int, token: str, now_ms: int
) -> bool:
    """Seal a new token for the source; False when it is not a Home Assistant source. A restored
    source is turned on or left off as the file had it, now that it can be read."""
    found = await conn.execute(
        select(sources.c.id).where(sources.c.id == source_id, sources.c.kind == HA_KIND)
    )
    if found.first() is None:
        return False
    await put_secret(conn, box, ha_token_name(source_id), token, now_ms)
    await _apply_restore_enabled(conn, source_id)
    return True


async def _apply_restore_enabled(conn: AsyncConnection, source_id: int) -> None:
    await conn.execute(
        update(sources)
        .where(sources.c.id == source_id, sources.c.restore_enabled.is_not(None))
        .values(enabled=sources.c.restore_enabled, restore_enabled=None)
    )


async def add_restored_source(
    conn: AsyncConnection,
    box: SecretBox,
    *,
    kind: str,
    name: str,
    network: str | None,
    config: dict[str, object],
    restore_enabled: bool,
    now_ms: int,
) -> int:
    """Add a source from a restored file, turned off until its secret is typed again, keeping
    whether the file had it on. A host gets a new token, since the file holds none."""
    if kind == AGENT_KIND:
        port = config.get("port")
        if not isinstance(port, int) or isinstance(port, bool):
            raise ValueError("A restored host needs its port.")
        source_id, _ = await add_pending_host(
            conn, box, name, port, now_ms, network, restore_enabled=restore_enabled
        )
        return source_id
    if kind == HA_KIND:
        result = await conn.execute(
            insert(sources)
            .values(
                kind=HA_KIND,
                name=name,
                network=network,
                config={"url": config.get("url")},
                enabled=False,
                restore_enabled=restore_enabled,
                created_ms=now_ms,
            )
            .returning(sources.c.id)
        )
        return int(result.scalar_one())
    raise ValueError(f"A source of kind {kind!a} is not added by a restore.")


async def remove_source(conn: AsyncConnection, source_id: int) -> bool:
    """Remove the source with everything recorded about it and its token, in the caller's
    transaction; False when there is no such source. Raises SourceKept for the local Docker."""
    kind = (await conn.execute(select(sources.c.kind).where(sources.c.id == source_id))).scalar()
    if kind is None:
        return False
    if kind == LOCAL_KIND:
        raise SourceKept
    # Streams, issues and what hangs from them go with the row.
    await conn.execute(delete(sources).where(sources.c.id == source_id))
    await delete_secret(conn, ha_token_name(source_id))
    await delete_secret(conn, agent_token_name(source_id))
    return True


async def enabled_ha_sources(conn: AsyncConnection) -> list[HaSourceConfig]:
    rows = await conn.execute(
        select(sources.c.id, sources.c.config)
        .where(sources.c.kind == HA_KIND, sources.c.enabled)
        .order_by(sources.c.id)
    )
    return [
        HaSourceConfig(row.id, row.config.get("url") if isinstance(row.config, dict) else None)
        for row in rows
    ]


@dataclass(frozen=True)
class SourceRecord:
    id: int
    kind: str
    name: str
    enabled: bool
    # Home Assistant's address as stored, which the routes that write it check; None for Docker.
    url: object


async def get_source(conn: AsyncConnection, source_id: int) -> SourceRecord | None:
    row = (
        await conn.execute(
            select(
                sources.c.id, sources.c.kind, sources.c.name, sources.c.enabled, sources.c.config
            ).where(sources.c.id == source_id)
        )
    ).first()
    if row is None:
        return None
    url = row.config.get("url") if row.kind == HA_KIND and isinstance(row.config, dict) else None
    return SourceRecord(row.id, row.kind, row.name, row.enabled, url)


async def ha_source_urls(conn: AsyncConnection) -> dict[int, object]:
    rows = await conn.execute(
        select(sources.c.id, sources.c.config).where(sources.c.kind == HA_KIND)
    )
    return {row.id: row.config.get("url") if isinstance(row.config, dict) else None for row in rows}


async def set_ha_url(
    conn: AsyncConnection, source_id: int, url: str, *, unique: bool = False
) -> None:
    """With `unique`, raise `AddressTaken` and change nothing when another source reads it."""
    change = update(sources).where(sources.c.id == source_id, sources.c.kind == HA_KIND)
    if unique:
        change = change.where(~_url_taken(url, other_than=source_id))
    result = await conn.execute(change.values(config={"url": url}))
    if unique and result.rowcount == 0 and await source_exists(conn, source_id):
        raise AddressTaken(url)


# --- Docker hosts paired with an agent ---------------------------------------------------------

AGENT_KIND = "docker_agent"
AGENT_TOKEN_PREFIX = "agent_token."  # noqa: S105  (a name, not a secret)


@dataclass(frozen=True)
class HostConfig:
    id: int
    name: str
    # Each None when not yet paired, or when the stored value is not one the hub wrote.
    address: str | None
    port: int | None
    # The agent's whole certificate as PEM: public, so kept unsealed.
    cert: str | None
    enabled: bool
    paired: bool


def agent_token_name(source_id: int) -> str:
    return f"{AGENT_TOKEN_PREFIX}{source_id}"


async def add_pending_host(
    conn: AsyncConnection,
    box: SecretBox,
    name: str,
    port: int,
    now_ms: int,
    network: str | None = None,
    *,
    restore_enabled: bool | None = None,
    unique: bool = False,
) -> tuple[int, str]:
    """Add a host waiting for pairing, turned off, with a new token sealed in the same
    transaction. It is first read once it is paired and turned on. With `unique`, raise
    `NameTaken` and add nothing when another host has the name."""
    values = select(
        literal(AGENT_KIND),
        literal(name),
        literal(network),
        literal(json.dumps({"address": None, "port": port, "cert": None})),
        literal(False),
        literal(restore_enabled),
        literal(now_ms),
    )
    if unique:
        values = values.where(~_name_taken(name))
    result = await conn.execute(
        insert(sources)
        .from_select(
            ["kind", "name", "network", "config", "enabled", "restore_enabled", "created_ms"],
            values,
        )
        .returning(sources.c.id)
    )
    found = result.scalar()
    if found is None:
        raise NameTaken(name)
    source_id = int(found)
    token = secrets.token_urlsafe(32)
    await put_secret(conn, box, agent_token_name(source_id), token, now_ms)
    return source_id, token


async def pin_host(
    conn: AsyncConnection,
    source_id: int,
    address: str,
    cert_pem: str,
    now_ms: int,
) -> bool:
    """Pin the agent's certificate at its address; False when there is no such host. The first
    pin turns the host on, or for a restored one leaves it as the file had it, and the next pass
    gives it its first read; pinning again after a changed certificate keeps the host's history
    and leaves it on or off as the owner had it."""
    row = (
        await conn.execute(
            select(sources.c.name, sources.c.config, sources.c.enabled).where(
                sources.c.id == source_id, sources.c.kind == AGENT_KIND
            )
        )
    ).first()
    if row is None:
        return False
    found = _host(source_id, row.name, row.config, row.enabled)
    config = {"address": address, "port": found.port, "cert": cert_pem}
    values: dict[str, Any] = {"config": config}
    if not found.paired:
        values |= {
            "enabled": func.coalesce(sources.c.restore_enabled, True),
            "restore_enabled": None,
        }
    await conn.execute(update(sources).where(sources.c.id == source_id).values(**values))
    return True


async def host_config(conn: AsyncConnection, source_id: int) -> HostConfig | None:
    """The host as stored, or None when there is no such host."""
    found = await _hosts(conn, sources.c.id == source_id)
    return found[0] if found else None


async def agent_hosts(conn: AsyncConnection) -> list[HostConfig]:
    """The hosts that are paired and turned on, which are the ones the hub opens."""
    return [h for h in await _hosts(conn, sources.c.enabled) if h.paired]


async def _hosts(conn: AsyncConnection, where: Any) -> list[HostConfig]:
    rows = await conn.execute(
        select(sources.c.id, sources.c.name, sources.c.config, sources.c.enabled)
        .where(sources.c.kind == AGENT_KIND, where)
        .order_by(sources.c.id)
    )
    return [_host(row.id, row.name, row.config, row.enabled) for row in rows]


def _host(source_id: int, name: str, config: object, enabled: bool) -> HostConfig:
    if not isinstance(config, dict):
        # Not what a pending host holds, so it is opened and found unusable rather than
        # skipped in silence.
        return HostConfig(source_id, name, None, None, None, enabled, paired=True)
    address, port, cert = config.get("address"), config.get("port"), config.get("cert")
    return HostConfig(
        source_id,
        name,
        address if isinstance(address, str) else None,
        port if type(port) is int and 1 <= port <= 65_535 else None,
        cert if isinstance(cert, str) else None,
        enabled,
        paired=address is not None and cert is not None,
    )
