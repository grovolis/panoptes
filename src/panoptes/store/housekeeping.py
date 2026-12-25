"""What the nightly step prunes, so that a hub left running for months keeps a database of a
steady size.

Each table is pruned in chunks of `CHUNK` rows, one transaction each, so that a pass waiting to
write never waits longer than SQLite's busy time-out. Nothing here runs VACUUM: SQLite reuses the
freed pages, and the nightly copy is compact.

What is kept, each period a pipeline setting:

- runs, terminal deliveries, notifications with no delivery left and stream hours for
  `keep_runs_days`, except each stream's `STEADY_HOURS` before its last event, which its
  silence check reads; model calls as long, except those of the current and the previous UTC month,
  which the spend and its notices read. A pruned month's calls are first added to
  `spend_months`, in the same transaction, so that the spend of earlier months stays listed;
- a notification with a dedupe key for good, since without it the notice would be raised again;
- a digest, with its own notifications and deliveries, for `keep_digests_days`;
- a resolved issue's samples, windows, events and hours for `keep_resolved_days` after it was
  resolved, and its row for as long as its stream; the latest cutoff ever applied is kept in
  `RESOLVED_PRUNED_BEFORE`, so that a reader of past events can tell whether a span of them may
  be incomplete;
- a resolved issue judged noise (severity `ignore`, the routine ones among them) that nobody had a
  hand in, for `NOISE_QUIET_DAYS` after it was last seen, or `keep_resolved_days` if that is
  shorter: then its row goes too, with everything that hangs from it. Nobody had a hand in it when
  it has no pin and no mute, no event of the owner's or an assistant's, no conversation that
  names it, no fingerprint rule made from it, no answered spot check, no alert, no open or
  accepted suggestion, no note of what fixed it and no place in a story still open. Only one
  resolved since the cutoff last applied is judged, since an older one's events, the owner's among them,
  are already gone;
- a maintenance window, with its events, for `keep_runs_days` after it settled, and one not
  settled for good, since its alerts are still held;
- a period a host was out of reach for `keep_runs_days` after it ended, and one still going for
  good;
- a stream's bursts, a spike after it ended and a routine's judged slots for `keep_runs_days`;
- a story for `keep_resolved_days` after its last member resolved, with its memberships, as long
  as its members' samples and hours, which are what it speaks of, and one still open for good;
- a placeholder for `keep_placeholders_days` after a request last used it, and each kind's
  highest number for good, so that no number is handed out twice;
- a stream whose container is gone for `keep_gone_days` after it was last listed, and beyond
  that for as long as something of the owner's hangs on it: an issue that is not resolved, a
  fact, an ignore rule, quiet hours or a routine. Then it is forgotten, with everything that
  exists only because of it: its pin, its resolved issues with their notes, samples, events, hours
  and places in stories, its hours, patterns, bursts, changes and checkpoint, what it did in a
  maintenance window, and the suggestions about it or its issues. Digests, notifications, model
  calls and programs' calls record the past and stay, no longer pointing at it. Its events go
  whatever `RESOLVED_PRUNED_BEFORE` says, since that cutoff is read for the streams still there.

Programs' calls are kept for `store/audit.py`'s fixed `KEEP_MS`, not a setting: they are pruned as
each is recorded, and here as well, so that a hub no program calls any more still lets them go.
Programs' tokens go once they expire, a spent refresh token among them, since one past its expiry
is refused before it could be taken for a reuse; authorisation codes go once unused past their
minute, or a day after they were made, which is as long as a redeemed one is kept to tell a replay.
A client that registered itself goes a day after it registered if nothing was granted to it.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Delete,
    Integer,
    Select,
    Text,
    cast,
    delete,
    exists,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import (
    bursts,
    conversations,
    deliveries,
    digests,
    facts,
    fixes,
    grant_tokens,
    ignore_rules,
    issue_events,
    issue_hours,
    issue_samples,
    issue_windows,
    issues,
    maintenance_windows,
    mcp_audit,
    model_calls,
    notification_issues,
    notifications,
    oauth_codes,
    observation_spells,
    outages,
    placeholders,
    quiet_hours,
    routine_runs,
    routines,
    runs,
    settings,
    spend_months,
    spikes,
    spot_checks,
    stories,
    story_members,
    stream_hours,
    stream_read_hours,
    streams,
    suggestions,
    watches,
)
from panoptes.pipeline.lifecycle import Status
from panoptes.store.audit import KEEP_MS as AUDIT_KEEP_MS
from panoptes.store.model import UNPRICED, call_tokens
from panoptes.store.oauth_clients import forget_unused
from panoptes.store.oauth_codes import prunable as prunable_codes
from panoptes.store.pipeline import STEADY_HOURS
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.stories import over_before
from panoptes.store.views import ASSISTANT_EVENTS

RESOLVED_PRUNED_BEFORE = "housekeeping.resolved_pruned_before"

logger = logging.getLogger(__name__)

CHUNK = 2_000
# Each issue takes up to 200 samples and its hours, events and window with it, so a chunk of
# issues is far smaller than one of rows.
NOISE_CHUNK = 25
# How long resolved noise nobody touched stays after it was last seen: two weeks, as long as the
# ignorable-noise suggestion counts sightings over (`learning/ignorable.py`'s `DAYS`), so that
# what it reads is still there, and long enough for the owner to look back at last week.
NOISE_QUIET_DAYS = 14
# What only the owner does to an issue. A `resolved` event is the owner's only when it says so,
# since the pipeline records one too, and an issue settled as routine one that says `routine`.
_OWNER_EVENTS = ("muted", "unmuted", "pinned", "ignored", "reopened")
_HOUR_MS = 3_600_000
_DAY_MS = 24 * _HOUR_MS
# Every other status is still waiting to be sent, or being sent.
_TERMINAL = ("sent", "failed", "logged")

type BetweenChunks = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class Pruned:
    runs: int
    model_calls: int
    deliveries: int
    notifications: int
    digests: int
    # A resolved issue's samples, events and hours, together.
    issue_details: int
    stream_hours: int
    placeholders: int
    # With their events, which go with them.
    maintenance_windows: int
    stream_read_hours: int = 0
    outages: int = 0
    # With their memberships, which go with them.
    stories: int = 0
    bursts: int = 0
    spikes: int = 0
    routine_runs: int = 0
    mcp_audit: int = 0
    # Programs' tokens past their expiry, an access token's being an hour; a spent refresh
    # token stays while it may still be presented, to be known for a reuse.
    grant_tokens: int = 0
    # Authorisation codes no longer of use, a redeemed one kept a day to be known for a replay.
    oauth_codes: int = 0
    # Clients that registered themselves a day ago or more and were never granted anything.
    oauth_clients: int = 0
    # Streams whose container went, each with everything that hung from it.
    gone_streams: int = 0
    # Resolved noise nobody had a hand in, each with everything that hung from it.
    noise_issues: int = 0


def _previous_month_start_ms(now_ms: int) -> int:
    moment = datetime.fromtimestamp(now_ms / 1000, UTC)
    year, month = (moment.year - 1, 12) if moment.month == 1 else (moment.year, moment.month - 1)
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)


async def resolved_pruned_before(conn: AsyncConnection) -> int | None:
    raw = await conn.scalar(
        select(cast(settings.c.value, Text)).where(settings.c.key == RESOLVED_PRUNED_BEFORE)
    )
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    return held if isinstance(held, int) and not isinstance(held, bool) else None


async def _record_resolved_cutoff(engine: AsyncEngine, before_ms: int) -> None:
    # One upsert, so that the transaction takes the write lock before it reads, and a shorter
    # period than before never lowers it: what went is gone.
    row = sqlite_insert(settings).values(key=RESOLVED_PRUNED_BEFORE, value=before_ms)
    held = cast(settings.c.value, Integer)
    async with engine.begin() as conn:
        await conn.execute(
            row.on_conflict_do_update(
                index_elements=[settings.c.key],
                set_={"value": func.max(held, cast(row.excluded.value, Integer))},
            )
        )


async def _chunked(engine: AsyncEngine, statement: Delete, between: BetweenChunks | None) -> int:
    """Run a delete of at most `CHUNK` rows until it deletes fewer, each in its own
    transaction."""
    total = 0
    while True:
        async with engine.begin() as conn:
            deleted = (await conn.execute(statement)).rowcount
        total += deleted
        if between is not None:
            await between()
        if deleted < CHUNK:
            return total


def _by_id(column: ColumnElement[int], chosen: Select[Any]) -> ColumnElement[bool]:
    # Not correlated, so that the chunk's own SELECT reads the table the DELETE writes.
    return column.in_(chosen.limit(CHUNK).correlate(None).scalar_subquery())


def _rowid(table_name: str) -> ColumnElement[int]:
    return literal_column(f"{table_name}.rowid")


async def _prune_calls(engine: AsyncEngine, before_ms: int, between: BetweenChunks | None) -> int:
    """Delete the calls before `before_ms`, oldest id first, adding each chunk to its month's sum
    in the transaction that deletes it, so that a month is never counted twice or lost."""
    c = model_calls.c
    oldest = select(c.id).where(c.at_ms < before_ms).order_by(c.id).limit(CHUNK).subquery()
    last = select(func.max(oldest.c.id)).scalar_subquery()
    in_chunk = (c.at_ms < before_ms, c.id <= last)
    month = func.strftime("%Y-%m", c.at_ms / 1000, "unixepoch")
    summed = (
        select(
            month,
            func.sum(c.cost_micro),
            func.sum(call_tokens()),
            func.count(),
            func.max(c.cost_source == UNPRICED),
        )
        .where(*in_chunk)
        .group_by(month)
    )
    add = sqlite_insert(spend_months).from_select(
        ["month", "cost_micro", "tokens", "calls", "unpriced"], summed
    )
    m = spend_months.c
    add = add.on_conflict_do_update(
        index_elements=[m.month],
        set_={
            "cost_micro": m.cost_micro + add.excluded.cost_micro,
            "tokens": m.tokens + add.excluded.tokens,
            "calls": m.calls + add.excluded.calls,
            "unpriced": m.unpriced | add.excluded.unpriced,
        },
    )
    total = 0
    while True:
        # The insert comes first, so that the transaction takes the write lock before it reads.
        async with engine.begin() as conn:
            await conn.execute(add)
            deleted = (await conn.execute(delete(model_calls).where(*in_chunk))).rowcount
        total += deleted
        if between is not None:
            await between()
        if deleted < CHUNK:
            return total


def _forgettable(before_ms: int) -> tuple[ColumnElement[bool], ...]:
    """The streams to forget: gone, last listed before `before_ms`, with nothing of the owner's
    on them. A pin does not count: Tuning lists no pin of a gone stream, so one that held could
    never be let go."""
    s = streams.c
    unresolved = exists().where(issues.c.stream_id == s.id, issues.c.status != Status.RESOLVED)
    owned = (
        exists().where(table.c.stream_id == s.id)
        for table in (facts, ignore_rules, quiet_hours, routines, watches)
    )
    return (s.gone, s.last_listed_ms < before_ms, ~or_(unresolved, *owned))


async def _forget_gone(engine: AsyncEngine, before_ms: int, between: BetweenChunks | None) -> int:
    """Forget each such stream in a transaction of its own, so that a night cut short leaves
    every stream either whole or gone, and a pass gets in between two of them."""
    s = streams.c
    free = _forgettable(before_ms)
    total = 0
    after = 0
    while True:
        async with engine.connect() as conn:
            # By id from the last one read, not from the start: a stream that stayed after all
            # must not be read again for ever.
            chosen = (
                await conn.scalars(
                    select(s.id).where(s.id > after, *free).order_by(s.id).limit(CHUNK)
                )
            ).all()
        for stream_id in chosen:
            # The conditions again, in the delete itself: since it was chosen a pass may have
            # listed the stream or the owner given it a rule. The row takes with it what the
            # schema hangs from it, as a source's row does.
            async with engine.begin() as conn:
                gone = await conn.execute(delete(streams).where(s.id == stream_id, *free))
            total += gone.rowcount
            if between is not None:
                await between()
        if len(chosen) < CHUNK:
            return total
        after = chosen[-1]


def _untouched_noise(quiet_before: int, judged_from: int | None) -> tuple[ColumnElement[bool], ...]:
    """The resolved noise to delete: see the module's account of what is kept."""
    i, e, t = issues.c, issue_events.c, conversations.c
    acted = exists().where(
        e.issue_id == i.id,
        or_(
            e.type.in_(_OWNER_EVENTS + ASSISTANT_EVENTS),
            func.json_extract(e.detail, "$.by") == "owner",
        ),
    )
    member = func.json_each(t.member_ids).table_valued("value")
    talked = exists().where(
        or_(
            t.issue_id == i.id,
            exists(select(member.c.value).where(member.c.value == i.id)),
        )
    )
    r = ignore_rules.c
    ruled = exists().where(
        r.kind == "fingerprint", r.stream_id == i.stream_id, r.value == i.key, i.kind == "log"
    )
    checked = exists().where(spot_checks.c.issue_id == i.id, spot_checks.c.answer.is_not(None))
    alerted = exists().where(notification_issues.c.issue_id == i.id)
    # An open one is a card the owner has not decided, which would go with the issue.
    suggested = exists().where(
        suggestions.c.issue_id == i.id, suggestions.c.status.in_(("open", "accepted"))
    )
    # A note's own resolution is the owner's doing, whose event may be gone.
    noted = exists().where(fixes.c.issue_id == i.id)
    in_story = exists().where(
        story_members.c.issue_id == i.id,
        stories.c.id == story_members.c.story_id,
        stories.c.resolved_ms.is_(None),
    )
    return (
        i.status == Status.RESOLVED,
        i.severity == "ignore",
        i.resolved_ms < quiet_before,
        i.last_seen_ms < quiet_before,
        *(() if judged_from is None else (i.resolved_ms >= judged_from,)),
        i.pin.is_(None),
        i.muted_until_ms.is_(None),
        ~or_(acted, talked, ruled, checked, alerted, suggested, in_story, noted),
    )


async def _forget_noise(
    engine: AsyncEngine,
    quiet_before: int,
    judged_from: int | None,
    between: BetweenChunks | None,
) -> int:
    i = issues.c
    noise = select(i.id).where(*_untouched_noise(quiet_before, judged_from))
    # The conditions are in the delete itself, so that a pass or the owner touching an issue
    # meanwhile keeps it; the schema takes what hangs from each row with it.
    statement = delete(issues).where(
        i.id.in_(noise.order_by(i.id).limit(NOISE_CHUNK).correlate(None).scalar_subquery())
    )
    total = 0
    while True:
        async with engine.begin() as conn:
            deleted = (await conn.execute(statement)).rowcount
        total += deleted
        if between is not None:
            await between()
        if deleted < NOISE_CHUNK:
            return total


async def housekeep(
    engine: AsyncEngine, now_ms: int, *, between_chunks: BetweenChunks | None = None
) -> Pruned:
    async with engine.connect() as conn:
        settings = await get_pipeline_settings(conn)
    runs_before = now_ms - settings.keep_runs_days * _DAY_MS
    digests_before = now_ms - settings.keep_digests_days * _DAY_MS
    resolved_before = now_ms - settings.keep_resolved_days * _DAY_MS
    placeholders_before = now_ms - settings.keep_placeholders_days * _DAY_MS
    gone_before = now_ms - settings.keep_gone_days * _DAY_MS

    async def prune(statement: Delete) -> int:
        return await _chunked(engine, statement, between_chunks)

    r, d, n, g, i = runs.c, deliveries.c, notifications.c, digests.c, issues.c
    pruned_runs = await prune(
        delete(runs).where(_by_id(r.id, select(r.id).where(r.started_ms < runs_before)))
    )
    calls = await _prune_calls(
        engine, min(runs_before, _previous_month_start_ms(now_ms)), between_chunks
    )

    old_digests = select(g.id).where(g.created_ms < digests_before)
    digest_notifications = select(n.id).where(n.digest_id.in_(old_digests))
    digest_deliveries = await prune(
        delete(deliveries).where(
            _by_id(d.id, select(d.id).where(d.notification_id.in_(digest_notifications)))
        )
    )
    digest_notices = await prune(delete(notifications).where(_by_id(n.id, digest_notifications)))
    pruned_digests = await prune(delete(digests).where(_by_id(g.id, old_digests)))

    # A digest's deliveries stay as long as the digest, whose page shows them.
    terminal = (
        select(d.id)
        .join(notifications, n.id == d.notification_id)
        .where(d.status.in_(_TERMINAL), n.created_ms < runs_before, n.digest_id.is_(None))
    )
    other_deliveries = await prune(delete(deliveries).where(_by_id(d.id, terminal)))
    undelivered = select(n.id).where(
        n.created_ms < runs_before,
        n.dedupe_key.is_(None),
        n.digest_id.is_(None),
        ~exists().where(d.notification_id == n.id),
    )
    other_notifications = await prune(delete(notifications).where(_by_id(n.id, undelivered)))

    # Before the detail of resolved issues and the hours, so that what goes with a stream is not
    # pruned row by row first.
    forgotten = await _forget_gone(engine, gone_before, between_chunks)

    # Before the cutoff moves and the detail goes, so that the owner's events are still there to
    # be read, and only for issues resolved since the cutoff last applied, whose events are whole.
    async with engine.connect() as conn:
        judged_from = await resolved_pruned_before(conn)
    noise_before = now_ms - min(NOISE_QUIET_DAYS, settings.keep_resolved_days) * _DAY_MS
    forgotten_noise = await _forget_noise(engine, noise_before, judged_from, between_chunks)

    # Before the deletes, so that events are never gone with an older cutoff recorded.
    await _record_resolved_cutoff(engine, resolved_before)
    resolved = select(i.id).where(i.status == Status.RESOLVED, i.resolved_ms < resolved_before)
    details = 0
    for table in (issue_samples, issue_windows, issue_events, observation_spells):
        details += await prune(
            delete(table).where(
                _by_id(table.c.id, select(table.c.id).where(table.c.issue_id.in_(resolved)))
            )
        )
    hours_rowid = _rowid("issue_hours")
    details += await prune(
        delete(issue_hours).where(
            _by_id(hours_rowid, select(hours_rowid).where(issue_hours.c.issue_id.in_(resolved)))
        )
    )
    stream_rowid = _rowid("stream_hours")
    h, st = stream_hours.c, streams.c
    # The hours before a stream went quiet are what keeps its silence observed while it lasts,
    # however long ago that was. One hour more than the check reads, since it starts from the
    # hour of the last event.
    steady = exists().where(
        st.id == h.stream_id,
        st.last_event_ms.is_not(None),
        h.hour_ms > st.last_event_ms - (STEADY_HOURS + 1) * _HOUR_MS,
    )
    pruned_hours = await prune(
        delete(stream_hours).where(
            _by_id(stream_rowid, select(stream_rowid).where(h.hour_ms < runs_before, ~steady))
        )
    )
    read_rowid = _rowid("stream_read_hours")
    pruned_read_hours = await prune(
        delete(stream_read_hours).where(
            _by_id(read_rowid, select(read_rowid).where(stream_read_hours.c.hour_ms < runs_before))
        )
    )

    p = placeholders.alias("p")
    q = placeholders.alias("q")
    highest = select(func.max(q.c.number)).where(q.c.kind == p.c.kind).scalar_subquery()
    unused: Select[Any] = select(_rowid("p")).where(
        p.c.last_used_ms < placeholders_before, p.c.number < highest
    )
    pruned_placeholders = await prune(
        delete(placeholders).where(_by_id(_rowid("placeholders"), unused))
    )

    w = maintenance_windows.c
    settled = select(w.id).where(w.settled_ms.is_not(None), w.settled_ms < runs_before)
    pruned_windows = await prune(delete(maintenance_windows).where(_by_id(w.id, settled)))

    o = outages.c
    over = select(o.id).where(o.end_ms.is_not(None), o.end_ms < runs_before)
    pruned_outages = await prune(delete(outages).where(_by_id(o.id, over)))

    b = bursts.c
    pruned_bursts = await prune(
        delete(bursts).where(_by_id(b.id, select(b.id).where(b.start_ms < runs_before)))
    )
    sp = spikes.c
    pruned_spikes = await prune(
        delete(spikes).where(
            _by_id(sp.id, select(sp.id).where(sp.end_ms.is_not(None), sp.end_ms < runs_before))
        )
    )
    runs_rowid = _rowid("routine_runs")
    pruned_routine_runs = await prune(
        delete(routine_runs).where(
            _by_id(runs_rowid, select(runs_rowid).where(routine_runs.c.slot_ms < runs_before))
        )
    )

    pruned_stories = await prune(
        delete(stories).where(_by_id(stories.c.id, over_before(resolved_before)))
    )
    # A thread goes with its issue's history, its story, or, for a topic group, once no issue of
    # its host holds the topic but one resolved before the cutoff; its turns go with it.
    t = conversations.c
    topic_held = (
        select(i.id)
        .where(
            i.source_id == t.source_id,
            func.lower(i.topic) == t.topic_key,
            or_(i.status != Status.RESOLVED, i.resolved_ms >= resolved_before),
        )
        .exists()
    )
    await prune(
        delete(conversations).where(
            _by_id(
                t.id,
                select(t.id).where(
                    or_(t.issue_id.in_(resolved), t.source_id.is_not(None) & ~topic_held)
                ),
            )
        )
    )

    a = mcp_audit.c
    pruned_audit = await prune(
        delete(mcp_audit).where(_by_id(a.id, select(a.id).where(a.at_ms < now_ms - AUDIT_KEEP_MS)))
    )
    tokens_rowid = _rowid("grant_tokens")
    pruned_tokens = await prune(
        delete(grant_tokens).where(
            _by_id(tokens_rowid, select(tokens_rowid).where(grant_tokens.c.expires_ms <= now_ms))
        )
    )
    codes_rowid = _rowid("oauth_codes")
    pruned_codes = await prune(
        delete(oauth_codes).where(
            _by_id(codes_rowid, select(codes_rowid).where(prunable_codes(now_ms)))
        )
    )
    # Few, at most the cap of registrations, so in one transaction.
    async with engine.begin() as conn:
        pruned_clients = await forget_unused(conn, now_ms)

    result = Pruned(
        runs=pruned_runs,
        model_calls=calls,
        deliveries=digest_deliveries + other_deliveries,
        notifications=digest_notices + other_notifications,
        digests=pruned_digests,
        issue_details=details,
        stream_hours=pruned_hours,
        placeholders=pruned_placeholders,
        maintenance_windows=pruned_windows,
        stream_read_hours=pruned_read_hours,
        outages=pruned_outages,
        stories=pruned_stories,
        bursts=pruned_bursts,
        spikes=pruned_spikes,
        routine_runs=pruned_routine_runs,
        mcp_audit=pruned_audit,
        grant_tokens=pruned_tokens,
        oauth_codes=pruned_codes,
        oauth_clients=pruned_clients,
        gone_streams=forgotten,
        noise_issues=forgotten_noise,
    )
    logger.info(
        "Housekeeping removed %d runs, %d model calls, %d deliveries, %d notifications, "
        "%d digests, %d rows of resolved issues' detail, %d stream hours, %d placeholders, "
        "%d maintenance windows, %d hours in which a stream was read, %d periods out of reach, "
        "%d stories, %d bursts, %d spikes, %d judged slots of routines, %d calls by programs, "
        "%d expired tokens of programs, %d authorisation codes, %d unused registrations of "
        "clients, %d streams whose container had gone and %d resolved issues of noise nobody "
        "touched.",
        *astuple(result),
    )
    return result
