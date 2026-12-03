"""Relearning after an upgrade: noticing a stream's upgrades, judging which log patterns came or
went in the day after, against the week before, and asking a model which facts about the stream
the upgrade makes or ends, offered to the owner one by one.

The patterns are text from logs, so a crafted line can steer what the model proposes. Nothing it
proposes is kept without the owner's acceptance, an added fact must pass `model_problem` before it
is even offered, and a removal can name only one of the stream's own facts, which the owner reads
in full before deciding."""

import contextlib
import functools
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    facts,
    ignore_rules,
    issue_events,
    issue_hours,
    issues,
    patterns,
    settings,
    sources,
    stream_changes,
    stream_read_hours,
    streams,
    suggestions,
)
from panoptes.learning.calls import (
    DEADLINE_MARGIN_S,
    ModelCalls,
    Stop,
    Wording,
    advance_unless_crowded,
    checked_fact,
    closed_sentence,
    in_turn,
    int_or_none,
    log_refused,
    write_locked,
)
from panoptes.learning.decisions import KIND as FACT_KIND
from panoptes.learning.decisions import REFUSED, FactAddition, _stream_open
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import Night, Produced
from panoptes.learning.stale_facts import FactDeletion
from panoptes.learning.upgrades_request import (
    MAX_CHANGES,
    MAX_PATTERNS,
    BuiltUpgrade,
    build_upgrade_request,
    parse_changes,
)
from panoptes.model.base import Provider
from panoptes.model.spend import Gate, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store.facts import normalised
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import get_pipeline_settings, set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    NotApplicable,
    Proposed,
    Status,
    Suggestion,
    offer_counted,
    room,
)
from panoptes.store.triage import source_names
from panoptes.triage import phase
from panoptes.triage.privacy import (
    Placeholders,
    TooManyPlaceholders,
    build_hidden,
    prepare_placeholders,
)

logger = logging.getLogger(__name__)

KIND = "upgrade"
# {stream id: the highest change id decided}.
SINCE = "learning.upgrades_done"
WAIT_MS = 24 * 3_600_000
WEEK_DAYS = 7
LOOKBACK_DAYS = 3
KEEP_DAYS = 14
READ_SHARE = 0.8
GONE_MIN_DAYS = 3
UPGRADE_KINDS = ("image_changed", "updated")
JOB = "learning"
# One request a ripe upgrade, each up to the model's time-out, one after another.
UPGRADES_SECONDS = 1800.0

ADD_WHY = (
    "Suggested by the model after {stream} on {host} was upgraded, from {changed} in the day "
    "after. If you accept, triage can be told it when it assesses problems of {stream} on {host}."
)
REMOVE_WHY = (
    "Suggested by the model after {stream} on {host} was upgraded, from {changed} in the day "
    "after, as a fact that may no longer hold. If you accept, triage is no longer told it."
)
NO_MODEL = (
    "Relearning after upgrades needs a model that Panoptes can call. Check the Model providers "
    "page."
)
DRY_RUN = "Relearning after upgrades is paused while dry run is on."
CAPPED = "Relearning after upgrades waits while the monthly spending cap is reached."
SKIPPED = (
    "Relearning after upgrades needs two weeks of history. Keep runs, deliveries and model calls, "
    "and a resolved issue's history, for at least 14 days on the Watching page."
)
UPGRADED_AGAIN = (
    "This stream has been upgraded again since this was suggested, so nothing was changed."
)
REMOVED = "This fact has already been removed."
CHANGED = "This fact has been edited since this was suggested, so it has been kept."

WORDING = Wording(
    one_unanswerable=(
        "The model provider could not answer about an upgrade (%s); the other upgrades are still "
        "asked."
    ),
    unreachable=(
        "The model provider could not be reached (%s), so relearning after upgrades stopped for "
        "the night."
    ),
    spend_busy="The record of spending was busy, so no upgrade was sent to relearn from.",
    capped="The monthly spending cap left no room to relearn after upgrades.",
    unreadable="The model's answer about an upgrade could not be read.",
    out_of_time=(
        "Relearning after upgrades ran out of time; the upgrades left wait for a later night."
    ),
    room_used=(
        "Today's suggested fact changes are already offered; the upgrades left wait for a later "
        "night."
    ),
    skips_in_a_row=(
        "The model provider refused more than one upgrade in a row, so relearning after upgrades "
        "stopped for the night."
    ),
    one_failed="relearning after an upgrade",
)

_HOUR_MS = 3_600_000
_DAY_MS = 24 * _HOUR_MS

Verdict = Literal["changed", "unchanged", "no_history", "lapsed", "closed", "superseded"]


@dataclass(frozen=True)
class Chain:
    stream_id: int
    source_id: int
    change_ids: tuple[int, ...]
    first_ms: int
    last_ms: int
    versions: tuple[str, str] | None


@dataclass(frozen=True)
class Pattern:
    issue_id: int
    title: str
    topic: str | None
    summary: str | None
    # Times seen in the day after for a new pattern; days seen in the week before for a gone one.
    weight: int


@dataclass(frozen=True)
class Judged:
    chain: Chain
    verdict: Verdict
    new: tuple[Pattern, ...]
    gone: tuple[Pattern, ...]
    new_total: int
    gone_total: int


async def read_markers(conn: AsyncConnection) -> dict[int, int]:
    """Each stream's marker; an entry that cannot be read is no marker."""
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == SINCE))
    ).scalar()
    try:
        held = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return {}
    if not isinstance(held, dict):
        return {}
    found: dict[int, int] = {}
    for key, value in held.items():
        change_id = int_or_none(value)
        if isinstance(key, str) and key.isdecimal() and change_id is not None:
            found[int(key)] = change_id
    return found


async def advance(conn: AsyncConnection, decided: Mapping[int, int]) -> None:
    held = await read_markers(conn)
    for stream_id, change_id in decided.items():
        held[stream_id] = max(held.get(stream_id, change_id), change_id)
    # A deleted stream's changes went with it, so its entry would only grow the setting.
    present = set(await conn.scalars(select(streams.c.id).where(streams.c.id.in_(list(held)))))
    await set_setting(conn, SINCE, {str(key): held[key] for key in sorted(held) if key in present})


async def retained(conn: AsyncConnection) -> bool:
    # The week before and the day after are read from the hours of runs and of issues, which a
    # shorter retention deletes before a chain could be judged.
    kept = await get_pipeline_settings(conn)
    return kept.keep_runs_days >= KEEP_DAYS and kept.keep_resolved_days >= KEEP_DAYS


def _versions(details: list[object]) -> tuple[str, str] | None:
    pairs: list[tuple[str, str]] = []
    for detail in details:
        if isinstance(detail, dict):
            start, end = detail.get("from"), detail.get("to")
            if isinstance(start, str) and isinstance(end, str):
                pairs.append((start, end))
    # Across back-to-back updates, from the version before the first to the one after the last.
    return (pairs[0][0], pairs[-1][1]) if pairs else None


async def ripe_chains(
    conn: AsyncConnection, markers: Mapping[int, int], now_ms: int
) -> list[Chain]:
    """Each stream's chains of upgrades past its marker whose last change is at least a day old,
    oldest first."""
    c, s = stream_changes.c, streams.c
    rows = await conn.execute(
        select(c.id, c.stream_id, s.source_id, c.at_ms, c.kind, c.detail)
        .join(streams, s.id == c.stream_id)
        .where(c.kind.in_(UPGRADE_KINDS), c.at_ms <= now_ms)
        .order_by(c.stream_id, c.at_ms, c.id)
    )
    found: list[Chain] = []
    held: list[tuple[int, int, str, object]] = []
    held_stream: tuple[int, int] | None = None

    def close() -> None:
        if held_stream is None or not held or now_ms - held[-1][1] < WAIT_MS:
            return
        found.append(
            Chain(
                stream_id=held_stream[0],
                source_id=held_stream[1],
                change_ids=tuple(row[0] for row in held),
                first_ms=held[0][1],
                last_ms=held[-1][1],
                versions=_versions([row[3] for row in held if row[2] == "updated"]),
            )
        )

    for row in rows:
        if row.id <= markers.get(row.stream_id, 0):
            continue
        stream = (row.stream_id, row.source_id)
        if stream != held_stream or row.at_ms - held[-1][1] >= WAIT_MS:
            close()
            held, held_stream = [], stream
        held.append((row.id, row.at_ms, row.kind, row.detail))
    close()
    return sorted(found, key=lambda chain: (chain.first_ms, chain.stream_id))


def _hours_in(lo_ms: int, hi_ms: int) -> int:
    """The hours that begin in [lo, hi)."""
    return max(0, -(-hi_ms // _HOUR_MS) - -(-lo_ms // _HOUR_MS))


def _empty(chain: Chain, verdict: Verdict) -> Judged:
    return Judged(chain, verdict, (), (), 0, 0)


async def _history(conn: AsyncConnection, chain: Chain, after_hi: int) -> bool:
    """Whether the stream was watched, and read whole, enough of the week before and the day
    after for what is missing after to mean something."""
    first_seen = await conn.scalar(
        select(streams.c.first_seen_ms).where(streams.c.id == chain.stream_id)
    )
    before_lo = chain.first_ms - WEEK_DAYS * _DAY_MS
    if first_seen is None or first_seen > before_lo:
        return False
    r = stream_read_hours.c

    def within(lo: int, hi: int) -> ColumnElement[int]:
        return func.count(case((and_(r.hour_ms >= lo, r.hour_ms < hi), 1)))

    row = (
        await conn.execute(
            select(
                within(before_lo, chain.first_ms).label("before"),
                within(chain.last_ms, after_hi).label("after"),
            ).where(r.stream_id == chain.stream_id, r.hour_ms >= before_lo, r.hour_ms < after_hi)
        )
    ).one()
    before = int(row.before) >= READ_SHARE * _hours_in(before_lo, chain.first_ms)
    return before and int(row.after) >= READ_SHARE * _hours_in(chain.last_ms, after_hi)


def _summary(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _heaviest(found: list[Pattern]) -> tuple[Pattern, ...]:
    return tuple(sorted(found, key=lambda p: (-p.weight, p.issue_id))[:MAX_PATTERNS])


async def upgraded_since(conn: AsyncConnection, stream_id: int, highest: int) -> bool:
    """Whether the stream has been upgraded again since the change `highest`, after which what a
    suggestion made of the day after that change says may no longer be so."""
    again = await conn.scalar(
        select(stream_changes.c.id)
        .where(
            stream_changes.c.stream_id == stream_id,
            stream_changes.c.kind.in_(UPGRADE_KINDS),
            stream_changes.c.id > highest,
        )
        .limit(1)
    )
    return again is not None


async def judge(conn: AsyncConnection, chain: Chain, now_ms: int) -> Judged:
    open_stream = await conn.scalar(
        select(streams.c.id).where(streams.c.id == chain.stream_id, _stream_open())
    )
    if open_stream is None:
        return _empty(chain, "closed")
    if now_ms - chain.first_ms > LOOKBACK_DAYS * _DAY_MS:
        return _empty(chain, "lapsed")
    # Anything it gave would be refused by Accept from the start.
    if await upgraded_since(conn, chain.stream_id, max(chain.change_ids)):
        return _empty(chain, "superseded")
    after_hi = chain.last_ms + WAIT_MS
    if not await _history(conn, chain, after_hi):
        return _empty(chain, "no_history")

    i, ih = issues.c, issue_hours.c
    counted = and_(i.stream_id == chain.stream_id, i.kind == "log", i.hard_rule.is_(False))
    summary = func.json_extract(i.verdict, "$.summary")
    # The hour in which the first change fell begins before it, so a pattern first seen then has
    # its first times there.
    first_hour = chain.first_ms // _HOUR_MS * _HOUR_MS
    times = func.coalesce(
        func.sum(
            case(
                (
                    and_(ih.hour_ms >= first_hour, ih.hour_ms < after_hi),
                    ih.count,
                ),
                else_=0,
            )
        ),
        0,
    )
    p = patterns.c
    # The pattern index counts every line by when it was logged, those of a pattern that reached
    # no issue then, past the cap on new issues, included. A log issue's key is its fingerprint;
    # the overflow row, which no fingerprint can match, stands for patterns past the cap on the
    # index, which only the hours can then judge.
    indexed_before = exists().where(
        p.stream_id == i.stream_id, p.fingerprint == i.key, p.first_seen_ms < first_hour
    )
    new = [
        Pattern(row.id, row.title, row.topic, _summary(row.summary), int(row.times))
        for row in await conn.execute(
            select(i.id, i.title, i.topic, summary.label("summary"), times.label("times"))
            .outerjoin(issue_hours, ih.issue_id == i.id)
            .where(
                counted,
                ~indexed_before,
                i.first_seen_ms >= chain.first_ms,
                i.first_seen_ms < after_hi,
            )
            .group_by(i.id)
            # An issue is made by the pass that first reads its lines, which may be lines logged
            # before the change: a backlog read after downtime, or the old version's last words.
            .having(func.coalesce(func.min(ih.hour_ms), first_hour) >= first_hour)
        )
    ]

    before_lo = chain.first_ms - WEEK_DAYS * _DAY_MS
    # Days counted as 24 h steps back from the first change, 0 being the day just before it.
    step = (chain.first_ms - 1 - ih.hour_ms) // _DAY_MS
    earlier = ih.hour_ms < chain.first_ms
    days = func.count(func.distinct(case((earlier, step))))

    def seen_in(day: int) -> ColumnElement[int]:
        return func.max(case((and_(earlier, step == day), 1), else_=0))

    # Any hour from the one in which the first change fell, since what was seen then may have
    # come after it, up to now, so that a pattern back before the night is not called gone.
    seen_after = func.sum(case((ih.hour_ms > chain.first_ms - _HOUR_MS, 1), else_=0))
    r, e = ignore_rules.c, issue_events.c
    # Lines a rule ignores never reach the hours, so a pattern ignored before the change would
    # look gone. A regex rule cannot be tied to one pattern, though the open issues it matched
    # when it was made carry the event that those the owner ignored do.
    ruled = exists().where(
        or_(
            and_(
                r.kind == "fingerprint",
                r.value == i.key,
                or_(r.stream_id == i.stream_id, r.stream_id.is_(None)),
            ),
            and_(r.kind == "title", r.value == i.title, r.stream_id == i.stream_id),
        )
    )
    ignored = exists().where(e.issue_id == i.id, e.type == "ignored")
    # The index counts lines that reach no issue's hours, such as those below the level that
    # makes a candidate.
    indexed_since = exists().where(
        p.stream_id == i.stream_id, p.fingerprint == i.key, p.last_seen_ms >= chain.first_ms
    )
    unseen = [
        Pattern(row.id, row.title, row.topic, _summary(row.summary), int(row.days))
        for row in await conn.execute(
            select(i.id, i.title, i.topic, summary.label("summary"), days.label("days"))
            .join(issue_hours, ih.issue_id == i.id)
            .where(
                counted,
                ~ruled,
                ~ignored,
                ~indexed_since,
                ih.hour_ms >= before_lo,
                ih.hour_ms < now_ms,
                ih.count > 0,
            )
            .group_by(i.id)
            # Seen in both days just before, as well as on most of the week, so that a pattern
            # that comes every other day is not called gone for missing one.
            .having(and_(days >= GONE_MIN_DAYS, seen_in(0) == 1, seen_in(1) == 1, seen_after == 0))
        )
    ]
    gone = await _watched_when_due(conn, chain, unseen, before_lo, after_hi)
    verdict: Verdict = "changed" if new or gone else "unchanged"
    return Judged(chain, verdict, _heaviest(new), _heaviest(gone), len(new), len(gone))


async def _watched_when_due(
    conn: AsyncConnection, chain: Chain, unseen: list[Pattern], before_lo: int, after_hi: int
) -> list[Pattern]:
    """The patterns not seen since whose every hour of the day, as seen in the week before, was
    read whole in the day after, when they would have come. A share of the day after read whole
    can leave out the one hour in which a daily pattern comes."""
    if not unseen:
        return []
    ih, r = issue_hours.c, stream_read_hours.c
    slots: dict[int, set[int]] = {}
    for row in await conn.execute(
        select(ih.issue_id, ih.hour_ms).where(
            ih.issue_id.in_([one.issue_id for one in unseen]),
            ih.hour_ms >= before_lo,
            ih.hour_ms < chain.first_ms,
            ih.count > 0,
        )
    ):
        slots.setdefault(row.issue_id, set()).add(row.hour_ms // _HOUR_MS % 24)
    read = {
        hour // _HOUR_MS % 24
        for hour in await conn.scalars(
            select(r.hour_ms).where(
                r.stream_id == chain.stream_id, r.hour_ms >= chain.last_ms, r.hour_ms < after_hi
            )
        )
    }
    return [one for one in unseen if slots.get(one.issue_id, set()) <= read]


def changed_words(new: int, gone: int) -> str:
    made = "1 new log pattern" if new == 1 else f"{new} new log patterns"
    if new and gone:
        return f"{made} and {gone} gone"
    if new:
        return made
    return "1 log pattern gone" if gone == 1 else f"{gone} log patterns gone"


def _highest(change_ids: object) -> int | None:
    if not isinstance(change_ids, list):
        return None
    ids = [found for value in change_ids if (found := int_or_none(value)) is not None]
    return max(ids) if ids else None


def _waiting(judged: Sequence[Judged]) -> tuple[dict[int, int], list[Judged], int]:
    """The markers that move without a request, the chains to ask about, oldest first, and how
    many lapsed. A stream's later chains wait behind one still to be asked about, so that its
    marker never passes a change that was not decided."""
    decided: dict[int, int] = {}
    asking: list[Judged] = []
    held: set[int] = set()
    lapsed = 0
    for one in judged:
        stream_id = one.chain.stream_id
        if stream_id in held:
            continue
        if one.verdict == "changed":
            asking.append(one)
            held.add(stream_id)
            continue
        lapsed += one.verdict == "lapsed"
        decided[stream_id] = max(one.chain.change_ids)
    return decided, asking, lapsed


class Upgrades:
    name = "upgrades"
    kind = KIND
    timeout_s = UPGRADES_SECONDS
    # A night judges only the upgrades past each stream's marker, so it says nothing of what it
    # offered before. Its changes are offered as it goes, each chain's with its marker.
    retires = False

    def __init__(self, box: SecretBox) -> None:
        self.box = box
        self.clock: Callable[[], float] = time.monotonic
        self.night: Night | None = None

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        deadline = self.clock() + self.timeout_s
        stamps = self.night or Night(self.clock, self.clock())
        async with engine.connect() as conn:
            if not await retained(conn):
                return Produced(skipped=SKIPPED)
            # Before the first night every upgrade ever recorded is past its marker, and most
            # lapse without ever having needed a model.
            marked = await conn.scalar(select(settings.c.key).where(settings.c.key == SINCE))
            held_markers = await read_markers(conn)
            judged = [
                await judge(conn, chain, now_ms)
                for chain in await ripe_chains(conn, held_markers, now_ms)
            ]
            any_open = await conn.scalar(
                select(suggestions.c.id)
                .where(suggestions.c.kind == KIND, suggestions.c.status == Status.OPEN)
                .limit(1)
            )
        decided, asking, lapsed = _waiting(judged)
        if decided or any_open is not None:
            async with write_locked(engine) as conn:
                if decided:
                    await advance(conn, decided)
                # Whether or not a later upgrade is ripe, or brings anything to offer, Accept
                # already refuses what an earlier one suggested.
                await _expire_superseded(conn, now_ms)
        if lapsed and marked is not None:
            logger.info(
                "%d upgrade%s too old to judge.", lapsed, " was" if lapsed == 1 else "s were"
            )
        if not asking:
            return Produced()
        async with engine.connect() as conn:
            gate = await triage_gate(conn, self.box, now_ms)
            if not gate.available:
                return Produced(
                    skipped=closed_sentence(gate, no_model=NO_MODEL, dry_run=DRY_RUN, capped=CAPPED)
                )
            held = await held_secrets(conn, self.box)
            names = await source_names(conn)
        if gate.preset is None or gate.job is None or gate.model is None:
            raise ValueError("The gate names no provider.")
        night = _Night(
            engine,
            gate,
            gate.model,
            # Made as triage makes it, so that a test that stands in for one stands in for both.
            phase.build_provider(gate.preset, gate.job, gate.key),
            Redactor(literals=held.whole, token_literals=held.parts),
            names,
            now_ms,
            functools.partial(stamps.at, now_ms),
        )
        needed = gate.settings.timeout_seconds + DEADLINE_MARGIN_S

        async def has_room() -> bool:
            async with engine.connect() as conn:
                return await room(conn, KIND, night.at()) != 0

        try:
            await in_turn(
                asking,
                night.ask,
                clock=self.clock,
                deadline=deadline,
                needed=needed,
                has_room=has_room,
                wording=WORDING,
            )
        finally:
            with contextlib.suppress(Exception):
                await night.provider.aclose()
        return Produced()


@dataclass(frozen=True)
class _Stream:
    host: str
    name: str
    image: str


class _Night:
    def __init__(
        self,
        engine: AsyncEngine,
        gate: Gate,
        model: str,
        provider: Provider,
        redactor: Redactor,
        names: Sequence[str],
        now_ms: int,
        at: Callable[[], int],
    ) -> None:
        self.engine = engine
        self.gate = gate
        self.model = model
        self.provider = provider
        self.redactor = redactor
        self.names = names
        self.now_ms = now_ms
        # The time of an offer, later than the night's by however long it has run, so that a
        # digest made meanwhile does not leave out what is offered after it.
        self.at = at
        self.calls = ModelCalls(engine, gate, provider, now_ms, job=JOB, wording=WORDING)

    async def ask(self, judged: Judged) -> None:
        """Send one chain's request and offer the changes it gives. Raises `Stop` when nothing
        more is to be sent, and `Skip` when this request failed in a way that may be its own."""
        chain = judged.chain
        async with self.engine.connect() as conn:
            # Read again, since a chain asked before this one may have taken some of it.
            left = await room(conn, KIND, self.at())
            if left == 0:
                raise Stop
            row = (
                await conn.execute(
                    select(sources.c.name.label("host"), streams.c.name, streams.c.image)
                    .join(sources, sources.c.id == streams.c.source_id)
                    .where(streams.c.id == chain.stream_id, _stream_open())
                )
            ).one_or_none()
            held_facts = await facts_store.all_facts(conn)
            # Upgraded again since it was judged, as by a pass run while an earlier chain was
            # asked about.
            again = await upgraded_since(conn, chain.stream_id, max(chain.change_ids))
        if row is None or again:
            # Gone, ignored or upgraded again since it was judged: decided as at judging, and
            # nothing is paid for.
            async with write_locked(self.engine) as conn:
                await advance(conn, {chain.stream_id: max(chain.change_ids)})
            return
        stream = _Stream(row.host, row.name, row.image)
        build = functools.partial(
            build_upgrade_request,
            source=stream.host,
            stream_name=stream.name,
            image=stream.image,
            chain=chain,
            facts=held_facts,
            new=judged.new,
            gone=judged.gone,
            most=min(left, MAX_CHANGES),
            model=self.model,
            timeout_s=float(self.gate.settings.timeout_seconds),
            redactor=self.redactor,
            hide_names=self.names,
        )
        placeholders: Placeholders | None = None
        if self.gate.settings.privacy != "strict":
            built = build()
        else:
            try:
                # Numbered and committed before anything is sent, as triage's are.
                built, placeholders = await build_hidden(
                    self.engine, build, prepare_placeholders, now_ms=self.now_ms
                )
            except TooManyPlaceholders:
                logger.warning(
                    "There were too many addresses and hostnames to hide, so an upgrade was not "
                    "sent to relearn from."
                )
                return
        found, call_id = await self.calls.send(
            built.request, functools.partial(parse_changes, labels=built.labels, most=built.most)
        )
        adds, removes = found or ([], [])
        try:
            await self._keep(judged, stream, built, adds, removes, call_id, placeholders)
        except OperationalError:
            logger.warning(
                "What an upgrade taught could not be recorded, so relearning stopped for the "
                "night; it is asked about again on a later night."
            )
            # The database would most likely refuse the next upgrade's answer too, after it had
            # been paid for.
            raise Stop from None

    async def _keep(
        self,
        judged: Judged,
        stream: _Stream,
        built: BuiltUpgrade,
        adds: Sequence[str],
        removes: Sequence[int],
        call_id: int,
        placeholders: Placeholders | None,
    ) -> None:
        """Offer the changes that pass the checks and move the stream's marker, in one
        transaction, so that a night stopped between two upgrades keeps what the first was paid
        for."""
        chain = judged.chain
        highest = max(chain.change_ids)
        refused: Counter[str] = Counter()
        proposed: list[Proposed] = []
        async with write_locked(self.engine) as conn:
            still = await conn.scalar(
                select(streams.c.id).where(streams.c.id == chain.stream_id, _stream_open())
            )
            # Upgraded again while the request was out: Accept would refuse every change, and
            # the later upgrade is asked about once it has its own day after.
            if still is None or await upgraded_since(conn, chain.stream_id, highest):
                await advance(conn, {chain.stream_id: highest})
                return
            # A newer upgrade replaces what an earlier one's suggestions were about.
            await _expire_earlier(conn, chain.stream_id, highest, self.now_ms)
            already = await _open_texts(conn, chain.stream_id)
            evidence = {
                "source_id": chain.source_id,
                "stream_id": chain.stream_id,
                "change_ids": list(chain.change_ids),
                "first_ms": chain.first_ms,
                "last_ms": chain.last_ms,
                "new": judged.new_total,
                "gone": judged.gone_total,
                "new_issue_ids": [p.issue_id for p in judged.new],
                "gone_issue_ids": [p.issue_id for p in judged.gone],
                "call_id": call_id,
            }
            changed = changed_words(judged.new_total, judged.gone_total)
            words = {"stream": _cut(stream.name), "host": _cut(stream.host), "changed": changed}
            for raw in adds:
                text = checked_fact(raw, placeholders, self.redactor, refused)
                if text is None:
                    continue
                same = normalised(text)
                if same in already or await facts_store.exists_same(
                    conn, text, chain.source_id, chain.stream_id
                ):
                    continue
                already.add(same)
                digest = hashlib.sha256(same.encode()).hexdigest()[:16]
                proposed.append(
                    Proposed(
                        dedupe_key=f"stream:{chain.stream_id}:{digest}",
                        title=f"Remember a fact about {words['stream']}",
                        why=ADD_WHY.format(**words),
                        # The fact is only ever in the proposal; the title and why are
                        # Panoptes's own words.
                        proposal={
                            "action": "add",
                            "text": text,
                            "source_id": chain.source_id,
                            "stream_id": chain.stream_id,
                        },
                        evidence=evidence,
                        strength=0,
                        source_id=chain.source_id,
                        stream_id=chain.stream_id,
                    )
                )
            for fact_id in removes:
                current = await conn.scalar(
                    select(facts.c.text).where(
                        facts.c.id == fact_id, facts.c.stream_id == chain.stream_id
                    )
                )
                sent = built.sent_texts.get(fact_id)
                # The owner may have edited or removed it while the request was out, and a
                # removal is offered only of the words the model was shown.
                if current is None or current != sent:
                    continue
                proposed.append(
                    Proposed(
                        dedupe_key=f"fact:{fact_id}",
                        title=f"Forget “{_cut(current)}”",
                        why=REMOVE_WHY.format(**words),
                        proposal={
                            "action": "remove",
                            "fact_id": fact_id,
                            "text": current,
                            "source_id": chain.source_id,
                            "stream_id": chain.stream_id,
                        },
                        evidence=evidence,
                        strength=0,
                        source_id=chain.source_id,
                        stream_id=chain.stream_id,
                    )
                )
            outcome = await offer_counted(conn, KIND, proposed, self.at())
            await advance_unless_crowded(
                outcome,
                lambda: advance(conn, {chain.stream_id: highest}),
                "Today's room for suggested fact changes ran out, so an upgrade waits for a later "
                "night.",
            )
        log_refused(refused, " after an upgrade")


async def _expire_earlier(conn: AsyncConnection, stream_id: int, highest: int, now_ms: int) -> None:
    rows = await conn.execute(
        select(suggestions.c.id, suggestions.c.evidence).where(
            suggestions.c.kind == KIND,
            suggestions.c.status == Status.OPEN,
            suggestions.c.stream_id == stream_id,
        )
    )
    earlier = [
        row.id
        for row in rows
        if isinstance(row.evidence, dict)
        and (held := _highest(row.evidence.get("change_ids"))) is not None
        and held < highest
    ]
    await _expire(conn, earlier, now_ms)


async def _expire_superseded(conn: AsyncConnection, now_ms: int) -> None:
    """Expire every open suggestion of a stream upgraded since the upgrade it names."""
    c = stream_changes.c
    latest = (
        select(c.stream_id, func.max(c.id).label("latest"))
        .where(c.kind.in_(UPGRADE_KINDS))
        .group_by(c.stream_id)
        .subquery()
    )
    rows = await conn.execute(
        select(suggestions.c.id, suggestions.c.evidence, latest.c.latest)
        .join(latest, latest.c.stream_id == suggestions.c.stream_id)
        .where(suggestions.c.kind == KIND, suggestions.c.status == Status.OPEN)
    )
    await _expire(
        conn,
        [
            row.id
            for row in rows
            if isinstance(row.evidence, dict)
            and (held := _highest(row.evidence.get("change_ids"))) is not None
            and held < row.latest
        ],
        now_ms,
    )


async def _expire(conn: AsyncConnection, ids: Sequence[int], now_ms: int) -> None:
    if ids:
        await conn.execute(
            update(suggestions)
            .where(suggestions.c.id.in_(ids))
            .values(status=Status.EXPIRED, decided_ms=now_ms, revision=suggestions.c.revision + 1)
        )


async def _open_texts(conn: AsyncConnection, stream_id: int) -> set[str]:
    """The normalised text of every open suggestion that would add a fact to the stream."""
    rows = await conn.execute(
        select(suggestions.c.kind, suggestions.c.proposal).where(
            suggestions.c.kind.in_((KIND, FACT_KIND)), suggestions.c.status == Status.OPEN
        )
    )
    found: set[str] = set()
    for row in rows:
        proposal = row.proposal
        if (
            isinstance(proposal, dict)
            and isinstance(proposal.get("text"), str)
            and int_or_none(proposal.get("stream_id")) == stream_id
            and (row.kind == FACT_KIND or proposal.get("action") == "add")
        ):
            found.add(normalised(proposal["text"]))
    return found


_ADD = FactAddition()
_DELETE = FactDeletion()


class UpgradeChange:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        proposal = suggestion.proposal
        stream_id = int_or_none(proposal.get("stream_id"))
        highest = _highest(suggestion.evidence.get("change_ids"))
        # Without the upgrade it names, whether the stream was upgraded again cannot be known.
        if stream_id is None or highest is None:
            raise NotApplicable(REFUSED)
        if await upgraded_since(conn, stream_id, highest):
            raise NotApplicable(UPGRADED_AGAIN)
        action = proposal.get("action")
        if action == "add":
            return await _ADD.apply(conn, suggestion, now_ms)
        if action != "remove":
            raise NotApplicable(REFUSED)
        fact_id, text = int_or_none(proposal.get("fact_id")), proposal.get("text")
        if fact_id is None or not isinstance(text, str):
            raise NotApplicable(REFUSED)
        row = (await conn.execute(select(facts).where(facts.c.id == fact_id))).one_or_none()
        if row is None:
            raise NotApplicable(REMOVED)
        # The owner decided on the words the card showed; a fact rewritten since is one they
        # have not been asked about.
        if row.text != text or row.stream_id != stream_id:
            raise NotApplicable(CHANGED)
        await conn.execute(delete(facts).where(facts.c.id == fact_id))
        return {"facts": [dict(row._mapping)]}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        if suggestion.proposal.get("action") == "add":
            await _ADD.undo(conn, suggestion, applied, now_ms)
        else:
            await _DELETE.undo(conn, suggestion, applied, now_ms)


APPLIERS[KIND] = UpgradeChange()
