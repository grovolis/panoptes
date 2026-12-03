"""Learning from decisions: facts a model proposes from the reasons the owner gave when resolving,
muting or ignoring issues, offered to the owner one by one.

This is where text a model wrote can come to persist, so nothing it proposes is kept without the
owner's acceptance, and nothing is even offered unless it passes `model_problem`. A crafted log
line that the owner's reason echoes can at worst get a fact proposed, which the owner reads in full
before deciding."""

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import ColumnElement, Text, and_, cast, delete, exists, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.db.schema import (
    facts,
    ignore_rules,
    issue_events,
    issues,
    settings,
    sources,
    streams,
    suggestions,
)
from panoptes.errors import log_unexpected
from panoptes.learning.calibration import _by_owner
from panoptes.learning.decisions_request import (
    MAX_FACTS_PER_REPLY,
    MAX_REASONS,
    BuiltDecisions,
    InvalidFacts,
    Reason,
    RequestStream,
    build_decisions_request,
    clean_fact,
    model_problem,
    parse_facts,
)
from panoptes.learning.forgetting import _cut
from panoptes.learning.producers import Produced
from panoptes.model.base import ErrorKind, Provider, ProviderError, Usage
from panoptes.model.spend import Budget, Gate, triage_gate
from panoptes.pipeline.redact import Redactor
from panoptes.store import facts as facts_store
from panoptes.store.facts import FULL, MAX_FACTS, SUGGESTION, Fact, normalised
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
# A source is sent only while one more time-out and this much besides still fit, so that the night
# ends by itself and keeps what it found rather than being stopped from outside.
DEADLINE_MARGIN_S = 60
_ACTIONS = ("resolved", "muted", "ignored")

WHY = (
    "Suggested by the model from {count} you gave on {host} when you resolved, muted or ignored an "
    "issue. If you accept, triage can be told it when it assesses problems of {scope}."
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


class _Stop(Exception):
    """Nothing more is to be sent tonight."""


class _Skip(Exception):
    """This host's request failed in a way that may be its own, so the next host is asked."""


# Failures that may come of one host's request, such as a body too large or one too slow to
# answer, rather than of the provider or the key, which would fail every host alike.
_ONE_HOST: frozenset[ErrorKind] = frozenset({"refused_request", "bad_response", "timeout"})
# A failure that may be one host's, met this many times running, is most likely the provider's or
# the model's settings, and would only be paid for again by every host left.
SKIPS_IN_A_ROW = 2


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _count(n: int) -> str:
    return "1 reason" if n == 1 else f"{n} reasons"


@asynccontextmanager
async def _write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    # The markers of every source are one row, read and then written.
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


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
        ms = _int(value)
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
            _by_owner(e.detail),
            func.json_type(e.detail, "$.reason") == "text",
            e.at_ms > floor,
            e.at_ms <= now_ms,
        )
        .order_by(e.at_ms.desc(), e.id.desc())
    )
    found: dict[int, list[Reason]] = {}
    for row in rows:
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


def _closed(gate: Gate) -> str:
    if gate.reason == "dry_run":
        return DRY_RUN
    if gate.reason == "capped":
        return CAPPED
    return NO_MODEL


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

    async def __call__(self, engine: AsyncEngine, now_ms: int) -> Produced:
        deadline = self.clock() + self.timeout_s
        async with engine.connect() as conn:
            held_markers = await _markers(conn)
            reasons = await _reasons(conn, held_markers, now_ms)
        if not reasons:
            return Produced()
        async with engine.connect() as conn:
            gate = await triage_gate(conn, self.box, now_ms)
            if not gate.available:
                return Produced(skipped=_closed(gate))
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
        )
        needed = gate.settings.timeout_seconds + DEADLINE_MARGIN_S
        skipped = 0
        try:
            # The host that has waited longest first, one never asked before any, so that a host
            # whose facts were crowded out by the cap is not crowded out by the same hosts again.
            for source_id in sorted(reasons, key=lambda key: (held_markers.get(key, -1), key)):
                if deadline - self.clock() < needed:
                    logger.info(
                        "Learning from the owner's reasons ran out of time; the hosts left wait "
                        "for the next night."
                    )
                    break
                async with engine.connect() as conn:
                    full = await room(conn, KIND, now_ms) == 0
                if full:
                    # Asked now, its facts could not be offered, and would be paid for again.
                    logger.info(
                        "Today's suggested facts are already offered; the hosts left wait for the "
                        "next night."
                    )
                    break
                try:
                    await night.ask(source_id, reasons[source_id])
                except _Stop:
                    break
                except _Skip:
                    # Its marker stays, so it goes first again on a later night; were the night
                    # to stop here, it would hold up every other host until its reasons aged out.
                    skipped += 1
                    if skipped >= SKIPS_IN_A_ROW:
                        logger.warning(
                            "The model provider refused more than one host's reasons in a row, so "
                            "learning from them stopped for the night."
                        )
                        break
                    continue
                except Exception as exc:
                    # What the hosts before it gave is kept, as it was offered as their markers
                    # moved, and its own marker stays, so it is asked again on a later night.
                    log_unexpected(logger, "learning from one host's reasons", exc)
                    continue
                skipped = 0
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
    ) -> None:
        self.engine = engine
        self.gate = gate
        self.model = model
        self.provider = provider
        self.redactor = redactor
        self.names = names
        self.now_ms = now_ms
        self.budget = Budget()

    async def ask(self, source_id: int, reasons: Sequence[Reason]) -> None:
        """Send one source's request and offer the facts it gives. Raises `_Stop` when nothing
        more is to be sent, and `_Skip` when this host's request failed in a way that may be its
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
        found, call_id = await self._send(built)
        try:
            await self._keep(source_id, host, listed, built, found or [], call_id, placeholders)
        except OperationalError:
            logger.warning(
                "What one host's reasons taught could not be recorded, so learning stopped for the "
                "night; they are sent again on a later night."
            )
            # The database would most likely refuse the next host's answer too, after it had been
            # paid for.
            raise _Stop from None

    async def _send(self, built: BuiltDecisions) -> tuple[list[tuple[str, int | None]] | None, int]:
        """The facts the answer gives, or None for an answer that cannot be read, and the call's
        id."""
        sent = built.request
        request_bytes = (
            len(sent.fixed.encode())
            + len(sent.data.encode())
            + len(json.dumps(sent.schema).encode())
        )
        gate = self.gate
        try:
            async with self.engine.connect() as conn:
                call_id = await self.budget.reserve(
                    conn,
                    job=JOB,
                    gate=gate,
                    request_bytes=request_bytes,
                    max_tokens=sent.max_tokens,
                    stream_id=None,
                    run_id=None,
                    now_ms=self.now_ms,
                )
        except OperationalError:
            logger.warning(
                "The record of spending was busy, so no reasons were sent to learn from."
            )
            raise _Stop from None
        if call_id is None:
            logger.info("The monthly spending cap left no room to learn from the owner's reasons.")
            raise _Stop
        body = sent.data if gate.settings.keep_request_bodies else None
        outcome, usage = "error", None
        found = None
        try:
            try:
                reply = await self.provider.complete(sent)
            except ProviderError as error:
                outcome, usage = error.kind, error.usage
                # The model's status is triage's to report, so this is only logged.
                if error.kind in _ONE_HOST:
                    logger.warning(
                        "The model provider could not answer one host's reasons (%s); the other "
                        "hosts are still asked.",
                        error.kind,
                    )
                    raise _Skip from None
                logger.warning(
                    "The model provider could not be reached (%s), so learning from the owner's "
                    "reasons stopped for the night.",
                    error.kind,
                )
                raise _Stop from None
            usage = reply.usage
            outcome = reply.stop if reply.stop != "done" else "invalid"
            if reply.stop == "done":
                try:
                    found = parse_facts(reply.text, built.streams)
                except InvalidFacts:
                    found = None
                if found is not None:
                    outcome = "ok"
        finally:
            # Shielded, so that a night stopped from outside still settles what it reserved.
            await asyncio.shield(self._settle(call_id, outcome, usage, body))
        if found is None:
            logger.info("The model's answer about the owner's reasons could not be read.")
        return found, call_id

    async def _settle(
        self, call_id: int, outcome: str, usage: Usage | None, body: str | None
    ) -> None:
        for attempt in range(2):
            try:
                async with self.engine.connect() as conn:
                    await self.budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)
            except OperationalError:
                if attempt == 0:
                    continue
                # The reservation stays as the call's cost, which is never less than it was.
                logger.warning("A call to the model could not be settled; its reservation stays.")
            return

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
        async with _write_locked(self.engine) as conn:
            open_streams = set(
                await conn.scalars(
                    select(streams.c.id).where(
                        streams.c.id.in_(list(listed)),
                        streams.c.source_id == source_id,
                        _stream_open(),
                    )
                )
            )
            already_open = await _open_facts(conn)
            for raw, stream_id in found:
                # Revealed before the check, so that the length and the secrets are judged on
                # what would be stored.
                text = raw if placeholders is None else placeholders.reveal_in_words(raw)
                problem = model_problem(text, self.redactor)
                if problem is not None:
                    refused[problem] += 1
                    continue
                text = clean_fact(text)
                if stream_id is not None and stream_id not in open_streams:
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
                    _proposed(text, source_id, host, stream_id, listed, built.event_ids, call_id)
                )
            outcome = await offer_counted(conn, KIND, proposed, self.now_ms)
            if outcome.crowded:
                # Left where it was, the marker has the reasons sent again, in a new request, on a
                # later night while they are less than a week old, when the facts already offered
                # are known and the rest find room. The oldest marker goes first, so the hosts
                # offered tonight do not crowd it out again.
                logger.info(
                    "Today's room for suggested facts ran out, so one host's reasons wait for the "
                    "next night."
                )
            else:
                # Moved whatever the answer, so that a reply that cannot be used is not paid for
                # again each night.
                await _advance(conn, source_id, built.newest_ms)
        if refused:
            # Counts and fixed words only: the text may have been steered by a log line.
            logger.info(
                "Left out %d fact%s the model proposed: %s.",
                sum(refused.values()),
                "" if sum(refused.values()) == 1 else "s",
                ", ".join(f"{reason} {n}" for reason, n in sorted(refused.items())),
            )


async def _open_facts(conn: AsyncConnection) -> set[tuple[int | None, str, int | None]]:
    """(source, normalised text, stream) of every open fact suggestion."""
    rows = await conn.scalars(
        select(suggestions.c.proposal).where(
            suggestions.c.kind == KIND, suggestions.c.status == Status.OPEN
        )
    )
    found: set[tuple[int | None, str, int | None]] = set()
    for proposal in rows:
        if isinstance(proposal, dict) and isinstance(proposal.get("text"), str):
            found.add(
                (
                    _int(proposal.get("source_id")),
                    normalised(proposal["text"]),
                    _int(proposal.get("stream_id")),
                )
            )
    return found


def _proposed(
    text: str,
    source_id: int,
    host: str,
    stream_id: int | None,
    listed: dict[int, RequestStream],
    event_ids: Sequence[int],
    call_id: int,
) -> Proposed:
    digest = hashlib.sha256(normalised(text).encode()).hexdigest()[:16]
    if stream_id is None:
        scope_key, name, scope = f"source:{source_id}", host, _cut(host)
    else:
        stream = listed[stream_id].name
        scope_key, name = f"stream:{stream_id}", stream
        scope = f"{_cut(stream)} on {_cut(host)}"
    return Proposed(
        dedupe_key=f"{scope_key}:{digest}",
        title=f"Remember a fact about {_cut(name)}",
        why=WHY.format(count=_count(len(event_ids)), host=_cut(host), scope=scope),
        # The fact is only ever in the proposal; the title and why are Panoptes's own words.
        proposal={"text": text, "source_id": source_id, "stream_id": stream_id},
        evidence={
            "source_id": source_id,
            "stream_id": stream_id,
            "event_ids": list(event_ids),
            "call_id": call_id,
        },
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
        source_id, stream_id = _int(proposal.get("source_id")), _int(proposal.get("stream_id"))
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
