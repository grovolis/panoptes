"""Learning from decisions: facts a model proposes from the reasons the owner gave when resolving,
muting or ignoring issues, offered to the owner one by one.

This is where text a model wrote can come to persist, so nothing it proposes is kept without the
owner's acceptance, and nothing is even offered unless it passes `model_problem`. A crafted log
line that the owner's reason echoes can at worst get a fact proposed, which the owner reads in full
before deciding."""

import contextlib
import functools
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import ColumnElement, Text, and_, cast, delete, exists, func, literal, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    conversation_turns,
    conversations,
    facts,
    ignore_rules,
    issue_events,
    issues,
    settings,
    sources,
    streams,
    suggestions,
    watches,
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
    open_additions,
    write_locked,
)
from panoptes.learning.decisions_request import (
    ASKED,
    MAX_FACTS_PER_REPLY,
    MAX_REASONS,
    WATCHED,
    BuiltDecisions,
    Reason,
    RequestStream,
    build_decisions_request,
    clean_fact,
    model_problem,
    parse_facts,
)
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import Night, Produced
from panoptes.model.base import Provider
from panoptes.model.spend import Gate, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store.facts import FULL, MAX_FACTS, SUGGESTION, Fact, normalised
from panoptes.store.scorecard import by_owner
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    DAY_MS,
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

__all__ = [
    "ALREADY",
    "CAPPED",
    "DEADLINE_MARGIN_S",
    "DRY_RUN",
    "FULL",
    "GONE",
    "GONE_HOST",
    "IGNORED",
    "JOB",
    "KIND",
    "LOOKBACK_DAYS",
    "MAX_FACTS_PER_REPLY",
    "MAX_REASONS",
    "NO_MODEL",
    "REFUSED",
    "SINCE",
    "UNDO_CHANGED",
    "UNDO_REMOVED",
    "Decisions",
    "FactAddition",
]

logger = logging.getLogger(__name__)

KIND = "fact"
LOOKBACK_DAYS = 7
# {source id: ms}: for each source, the newest reason of the last request a provider answered whose
# facts all found room (or that gave none that could be used); reasons after it are sent next.
SINCE = "learning.decisions_since"
JOB = "learning"
# One request a source, each up to the model's time-out, one after another.
DECISIONS_SECONDS = 1800.0
_ACTIONS = ("resolved", "muted", "ignored")

WHY = (
    "Suggested by the model from {count} you gave on {host} when you resolved, muted, ignored or "
    "watched an issue."
)
NO_MODEL = (
    "Learning from your reasons needs a model that Panoptes can call. Check the Model providers "
    "page."
)
DRY_RUN = "Learning from your reasons is paused while dry run is on."
CAPPED = "Learning from your reasons waits while the monthly spending cap is reached."
GONE = "This stream is no longer there."
GONE_HOST = "This host is no longer there."
IGNORED = "This stream is ignored, so this fact would never be sent."
ALREADY = "This fact is already known."
REFUSED = "This fact can no longer be accepted as it is."
UNDO_REMOVED = "This fact has already been removed."
UNDO_CHANGED = "This fact has been edited since, so it has been kept."


WORDING = Wording(
    one_unanswerable=(
        "The model provider could not answer one host's reasons (%s); the other hosts are still "
        "asked."
    ),
    unreachable=(
        "The model provider could not be reached (%s), so learning from the owner's reasons "
        "stopped for the night."
    ),
    spend_busy="The record of spending was busy, so no reasons were sent to learn from.",
    capped="The monthly spending cap left no room to learn from the owner's reasons.",
    unreadable="The model's answer about the owner's reasons could not be read.",
    out_of_time=(
        "Learning from the owner's reasons ran out of time; the hosts left wait for a later night."
    ),
    room_used="Today's suggested facts are already offered; the hosts left wait for a later night.",
    skips_in_a_row=(
        "The model provider refused more than one host's reasons in a row, so learning from them "
        "stopped for the night."
    ),
    one_failed="learning from one host's reasons",
)


def _count(n: int) -> str:
    return "1 reason" if n == 1 else f"{n} reasons"


async def _markers(conn: AsyncConnection) -> dict[int, int]:
    """Each source's marker; an entry that cannot be read is no marker."""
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
        ms = int_or_none(value)
        if isinstance(key, str) and key.isdecimal() and ms is not None:
            found[int(key)] = ms
    return found


async def _advance(conn: AsyncConnection, source_id: int, newest_ms: int) -> None:
    held = await _markers(conn)
    held[source_id] = max(held.get(source_id, newest_ms), newest_ms)
    await set_setting(conn, SINCE, {str(key): held[key] for key in sorted(held)})


async def _reasons(
    conn: AsyncConnection, markers: dict[int, int], now_ms: int
) -> dict[int, list[Reason]]:
    """The reasons of each source that has any since its marker, newest first, at most
    `MAX_REASONS`. Nothing older than the lookback is read, whatever the marker, so that a model
    set up after months is not sent them all."""
    floor = now_ms - LOOKBACK_DAYS * DAY_MS
    e, i = issue_events.c, issues.c
    rows = await conn.execute(
        select(
            e.id,
            e.at_ms,
            e.type,
            func.json_extract(e.detail, "$.reason").label("reason"),
            i.source_id,
            i.stream_id,
            i.title,
            i.topic,
            func.json_extract(i.verdict, "$.summary").label("summary"),
        )
        .join(issues, i.id == e.issue_id)
        .where(
            e.type.in_(_ACTIONS),
            by_owner(e.detail),
            func.json_type(e.detail, "$.reason") == "text",
            e.at_ms > floor,
            e.at_ms <= now_ms,
        )
        .order_by(e.at_ms.desc(), e.id.desc())
    )
    found: dict[int, list[Reason]] = {}
    said = await _said(conn, floor, now_ms)
    watched = await _watched(conn, floor, now_ms)
    # Newest first across all three, so that the cap keeps the newest of any.
    for row in sorted([*rows, *said, *watched], key=lambda r: (r.at_ms, r.id), reverse=True):
        if row.at_ms <= max(floor, markers.get(row.source_id, floor)):
            continue
        if not isinstance(row.reason, str) or not row.reason.strip():
            continue
        held = found.setdefault(row.source_id, [])
        if len(held) < MAX_REASONS:
            held.append(
                Reason(
                    event_id=row.id,
                    at_ms=row.at_ms,
                    action=row.type,
                    stream_id=row.stream_id,
                    reason=row.reason,
                    title=row.title,
                    topic=row.topic,
                    summary=row.summary if isinstance(row.summary, str) else None,
                )
            )
    return found


async def _said(conn: AsyncConnection, floor: int, now_ms: int) -> list[Any]:
    """What the owner wrote in conversations, as rows shaped as `_reasons` reads an event's: each
    on the issue the thread is about, or for a story or a topic its first issue. Only the owner's
    turns: a model's were written after reading untrusted text, and none feeds a producer."""
    t, c, i = conversation_turns.c, conversations.c, issues.c
    first = func.json_extract(c.member_ids, "$[0]")
    issue_id = func.coalesce(c.issue_id, first)
    rows = await conn.execute(
        select(
            t.id,
            t.at_ms,
            literal(ASKED).label("type"),
            t.text.label("reason"),
            i.source_id,
            i.stream_id,
            i.title,
            i.topic,
            func.json_extract(i.verdict, "$.summary").label("summary"),
        )
        .join(conversations, c.id == t.conversation_id)
        .join(issues, i.id == issue_id)
        .where(t.role == "owner", t.at_ms > floor, t.at_ms <= now_ms)
    )
    return list(rows)


async def _watched(conn: AsyncConnection, floor: int, now_ms: int) -> list[Any]:
    """The reasons the owner gave with their watches, as rows shaped as `_reasons` reads an
    event's: each on the issue the watch was made from, while that issue is kept. A watch
    Panoptes made from a suggestion has no reason of the owner's."""
    w, i = watches.c, issues.c
    rows = await conn.execute(
        select(
            w.id,
            w.created_ms.label("at_ms"),
            literal(WATCHED).label("type"),
            w.reason,
            i.source_id,
            i.stream_id,
            i.title,
            i.topic,
            func.json_extract(i.verdict, "$.summary").label("summary"),
        )
        .join(issues, i.id == w.from_issue_id)
        .where(
            w.origin == "owner",
            w.reason.is_not(None),
            w.created_ms > floor,
            w.created_ms <= now_ms,
        )
    )
    return list(rows)


async def _waiting_scopes(conn: AsyncConnection) -> set[tuple[int | None, int | None]]:
    """(source, stream) of every fact this producer offered that still waits for the owner.

    The model words a lesson afresh each night, so a check of the words alone lets the same lesson
    about one stream be offered again on another night while the first still waits."""
    rows = await conn.execute(
        select(suggestions.c.source_id, suggestions.c.stream_id).where(
            suggestions.c.kind == KIND, suggestions.c.status == Status.OPEN
        )
    )
    return {(row.source_id, row.stream_id) for row in rows}


def _stream_open() -> ColumnElement[bool]:
    """Whether a fact about the stream joined as `streams` could ever be sent: rhythms' scope
    without its quiet-hours clause."""
    s, rule = streams.c, ignore_rules.c
    return and_(
        s.gone.is_(False),
        s.ignored.is_(False),
        s.pin.is_distinct_from("ignore"),
        ~exists().where(rule.kind == "stream", rule.stream_id == s.id),
    )


def _known(held: Sequence[Fact], source_id: int, stream_ids: Sequence[int]) -> list[Fact]:
    """The facts the model is told are known: those of the streams the reasons name, then the
    source's and the hub's, as triage chooses them, within the same budget."""
    own = sorted(
        (f for f in held if f.stream_id is not None and f.stream_id in stream_ids),
        key=lambda f: (f.origin != facts_store.OWNER, f.created_ms, f.id),
    )
    left = facts_store.FACTS_BYTES
    found: list[Fact] = []
    for fact in own:
        size = len(fact.text.encode())
        if size <= left:
            found.append(fact)
            left -= size
    return found + facts_store.chosen(held, source_id, None, left)


class Decisions:
    name = "decisions"
    kind = KIND
    timeout_s = DECISIONS_SECONDS
    # A night sees only the reasons given since the last, so it says nothing of what it offered
    # before. Its facts are offered as it goes, each source's with its marker, so it returns none.
    retires = False

    def __init__(self, box: SecretBox) -> None:
        self.box = box
        self.clock: Callable[[], float] = time.monotonic
        self.night: Night | None = None

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        deadline = self.clock() + self.timeout_s
        stamps = self.night or Night(self.clock, self.clock())
        async with engine.connect() as conn:
            held_markers = await _markers(conn)
            reasons = await _reasons(conn, held_markers, now_ms)
        if not reasons:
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
            # The host that has waited longest first, one never asked before any, so that a host
            # whose facts were crowded out by the cap is not crowded out by the same hosts again.
            await in_turn(
                sorted(reasons, key=lambda key: (held_markers.get(key, -1), key)),
                lambda source_id: night.ask(source_id, reasons[source_id]),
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

    async def ask(self, source_id: int, reasons: Sequence[Reason]) -> None:
        """Send one source's request and offer the facts it gives. Raises `Stop` when nothing
        more is to be sent, and `Skip` when this host's request failed in a way that may be its
        own."""
        wanted = sorted({r.stream_id for r in reasons if r.stream_id is not None})
        async with self.engine.connect() as conn:
            host = await conn.scalar(select(sources.c.name).where(sources.c.id == source_id))
            if host is None:
                return
            rows = await conn.execute(
                select(streams.c.id, streams.c.name, streams.c.image).where(
                    streams.c.source_id == source_id, streams.c.id.in_(wanted)
                )
            )
            listed = {row.id: RequestStream(row.id, row.name, row.image) for row in rows}
            # A stream deleted since the reasons were read would leave its reasons reading as
            # about the host as a whole.
            reasons = [r for r in reasons if r.stream_id is None or r.stream_id in listed]
            if not reasons:
                return
            known = _known(await facts_store.all_facts(conn), source_id, list(listed))
        build = functools.partial(
            build_decisions_request,
            source=host,
            streams=listed,
            known=[fact.text for fact in known],
            reasons=reasons,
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
                    "There were too many addresses and hostnames to hide, so one host's reasons "
                    "were not sent to learn from."
                )
                return
        found, call_id = await self.calls.send(
            built.request, functools.partial(parse_facts, labels=built.streams)
        )
        try:
            await self._keep(source_id, host, listed, built, found or [], call_id, placeholders)
        except OperationalError:
            logger.warning(
                "What one host's reasons taught could not be recorded, so learning stopped for the "
                "night; they are sent again on a later night."
            )
            # The database would most likely refuse the next host's answer too, after it had been
            # paid for.
            raise Stop from None

    async def _keep(
        self,
        source_id: int,
        host: str,
        listed: dict[int, RequestStream],
        built: BuiltDecisions,
        found: list[tuple[str, int | None]],
        call_id: int,
        placeholders: Placeholders | None,
    ) -> None:
        """Offer the facts that pass the check and move the source's marker, in one transaction,
        so that a night stopped between two sources keeps what the first was paid for."""
        refused: Counter[str] = Counter()
        proposed: list[Proposed] = []
        seen: set[tuple[str, int | None]] = set()
        async with write_locked(self.engine) as conn:
            open_streams = set(
                await conn.scalars(
                    select(streams.c.id).where(
                        streams.c.id.in_(list(listed)),
                        streams.c.source_id == source_id,
                        _stream_open(),
                    )
                )
            )
            already_open = await open_additions(conn)
            # Read before tonight's are offered, so that one answer may still give several.
            waiting = await _waiting_scopes(conn)
            for raw, stream_id in found:
                text = checked_fact(raw, placeholders, self.redactor, refused)
                if text is None:
                    continue
                if stream_id is not None and stream_id not in open_streams:
                    continue
                if (source_id, stream_id) in waiting:
                    continue
                same = (normalised(text), stream_id)
                if (
                    same in seen
                    or (source_id, *same) in already_open
                    or await facts_store.exists_same(conn, text, source_id, stream_id)
                ):
                    continue
                seen.add(same)
                proposed.append(
                    _proposed(
                        text,
                        source_id,
                        host,
                        stream_id,
                        listed,
                        built.event_ids,
                        call_id,
                        built.turn_ids,
                        built.watch_ids,
                    )
                )
            outcome = await offer_counted(conn, KIND, proposed, self.at())
            # The oldest marker goes first, so the hosts offered tonight do not crowd out one left
            # waiting again.
            await advance_unless_crowded(
                outcome,
                lambda: _advance(conn, source_id, built.newest_ms),
                "Today's room for suggested facts ran out, so one host's reasons wait for a later "
                "night.",
            )
        log_refused(refused)


def _proposed(
    text: str,
    source_id: int,
    host: str,
    stream_id: int | None,
    listed: dict[int, RequestStream],
    event_ids: Sequence[int],
    call_id: int,
    turn_ids: Sequence[int] = (),
    watch_ids: Sequence[int] = (),
) -> Proposed:
    digest = hashlib.sha256(normalised(text).encode()).hexdigest()[:16]
    if stream_id is None:
        scope_key, name = f"source:{source_id}", host
    else:
        scope_key, name = f"stream:{stream_id}", listed[stream_id].name
    return Proposed(
        dedupe_key=f"{scope_key}:{digest}",
        title=f"Remember a fact about {_cut(name)}",
        why=WHY.format(
            count=_count(len(event_ids) + len(turn_ids) + len(watch_ids)), host=_cut(host)
        ),
        # The fact is only ever in the proposal; the title and why are Panoptes's own words.
        proposal={"text": text, "source_id": source_id, "stream_id": stream_id},
        evidence={
            "source_id": source_id,
            "stream_id": stream_id,
            "event_ids": list(event_ids),
            "call_id": call_id,
        }
        | ({"turn_ids": list(turn_ids)} if turn_ids else {})
        | ({"watch_ids": list(watch_ids)} if watch_ids else {}),
        strength=0,
        source_id=source_id,
        stream_id=stream_id,
    )


class FactAddition:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        proposal = suggestion.proposal
        text = proposal.get("text")
        source_id, stream_id = (
            int_or_none(proposal.get("source_id")),
            int_or_none(proposal.get("stream_id")),
        )
        if not isinstance(text, str) or source_id is None:
            raise NotApplicable(REFUSED)
        if stream_id is not None:
            found = (
                await conn.execute(
                    select(streams.c.source_id, streams.c.gone).where(streams.c.id == stream_id)
                )
            ).one_or_none()
            if found is None or found.gone or found.source_id != source_id:
                raise NotApplicable(GONE)
            still = select(streams.c.id).where(streams.c.id == stream_id, _stream_open())
            if (await conn.execute(still)).first() is None:
                raise NotApplicable(IGNORED)
        elif await conn.scalar(select(sources.c.id).where(sources.c.id == source_id)) is None:
            raise NotApplicable(GONE_HOST)
        if await facts_store.exists_same(conn, text, source_id, stream_id):
            raise NotApplicable(ALREADY)
        if await facts_store.count(conn) >= MAX_FACTS:
            raise NotApplicable(FULL)
        # The check the producer made, made again on the text as stored; the hub's own secrets were
        # searched for when it was offered.
        if model_problem(text) is not None:
            raise NotApplicable(REFUSED)
        cleaned = clean_fact(text)
        try:
            fact_id = await facts_store.add(
                conn,
                text=cleaned,
                source_id=source_id,
                stream_id=stream_id,
                now_ms=now_ms,
                origin=SUGGESTION,
                suggestion_id=suggestion.id,
            )
        except ValueError:
            raise NotApplicable(REFUSED) from None
        return {"fact_id": fact_id, "text": cleaned}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        fact_id = int(applied["fact_id"])
        removed = await conn.execute(
            delete(facts).where(
                facts.c.id == fact_id,
                facts.c.origin == SUGGESTION,
                facts.c.suggestion_id == suggestion.id,
                facts.c.text == applied.get("text"),
            )
        )
        if removed.rowcount:
            return
        if await conn.scalar(select(facts.c.id).where(facts.c.id == fact_id)) is not None:
            raise NotApplicable(UNDO_CHANGED)
        raise NotApplicable(UNDO_REMOVED)


APPLIERS[KIND] = FactAddition()
