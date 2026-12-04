"""The steps a learning producer that asks a model takes for each request: reserve its worst case,
send it, settle what it cost, and ask one key after another while the night has time and the
inbox has room."""

import asyncio
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db.schema import suggestions
from panoptes.errors import log_unexpected
from panoptes.learning.decisions_request import clean_fact, model_problem
from panoptes.model.base import ErrorKind, ModelRequest, Provider, ProviderError, Usage
from panoptes.model.spend import Budget, Gate
from panoptes.pipeline.redact import Redactor
from panoptes.store.facts import normalised
from panoptes.store.suggestions import Offered, Status
from panoptes.triage.privacy import Placeholders

logger = logging.getLogger(__name__)

# A request is sent only while one more time-out and this much besides still fit, so that the night
# ends by itself and keeps what it found rather than being stopped from outside.
DEADLINE_MARGIN_S = 60
# Failures that may come of one request, such as a body too large or one too slow to answer,
# rather than of the provider or the key, which would fail every request alike.
ONE_REQUEST: frozenset[ErrorKind] = frozenset({"refused_request", "bad_response", "timeout"})
# A failure that may be one request's, met this many times running, is most likely the provider's
# or the model's settings, and would only be paid for again by every request left.
SKIPS_IN_A_ROW = 2


class Stop(Exception):
    """Nothing more is to be sent tonight."""


class Skip(Exception):
    """This request failed in a way that may be its own, so the next is sent."""


@dataclass(frozen=True)
class Wording:
    """The log sentences of one producer. `one_unanswerable` and `unreachable` take the error's
    kind; `one_failed` is the place `log_unexpected` names."""

    one_unanswerable: str
    unreachable: str
    spend_busy: str
    capped: str
    unreadable: str
    out_of_time: str
    room_used: str
    skips_in_a_row: str
    one_failed: str


@asynccontextmanager
async def write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    # What is read here is then written, and a night run alongside the owner's changes must not
    # interleave the two.
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


def int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def checked_fact(
    raw: str, placeholders: Placeholders | None, redactor: Redactor, refused: Counter[str]
) -> str | None:
    """A fact the model proposed, in the form it is offered and kept, or None when it cannot be
    offered, counted in `refused` under `model_problem`'s word."""
    # Revealed before the check, so that the length and the secrets are judged on what would be
    # stored.
    text = raw if placeholders is None else placeholders.reveal_in_words(raw)
    problem = model_problem(text, redactor)
    if problem is not None:
        refused[problem] += 1
        return None
    return clean_fact(text)


async def open_additions(
    conn: AsyncConnection, *, except_kind: str | None = None
) -> set[tuple[int | None, str, int | None]]:
    """(source, normalised text, stream) of every fact an open suggestion of any kind but
    `except_kind` would add."""
    found: set[tuple[int | None, str, int | None]] = set()
    query = select(suggestions.c.proposal).where(suggestions.c.status == Status.OPEN)
    if except_kind is not None:
        query = query.where(suggestions.c.kind != except_kind)
    # Told apart by the proposal's shape rather than by kind, so that a kind added later is seen.
    for proposal in await conn.scalars(query):
        if (
            isinstance(proposal, dict)
            and isinstance(proposal.get("text"), str)
            and proposal.get("action", "add") == "add"
        ):
            found.add(
                (
                    int_or_none(proposal.get("source_id")),
                    normalised(proposal["text"]),
                    int_or_none(proposal.get("stream_id")),
                )
            )
    return found


async def open_removals(conn: AsyncConnection, *, except_kind: str | None = None) -> set[int]:
    """The id of every fact an open suggestion of any kind but `except_kind` would remove."""
    found: set[int] = set()
    query = select(suggestions.c.proposal).where(suggestions.c.status == Status.OPEN)
    if except_kind is not None:
        query = query.where(suggestions.c.kind != except_kind)
    for proposal in await conn.scalars(query):
        if not isinstance(proposal, dict):
            continue
        deleting = proposal.get("delete_facts")
        if isinstance(deleting, list):
            found.update(i for value in deleting if (i := int_or_none(value)) is not None)
        fact_id = int_or_none(proposal.get("fact_id"))
        if proposal.get("action") == "remove" and fact_id is not None:
            found.add(fact_id)
    return found


def log_refused(refused: Counter[str], after: str = "") -> None:
    if not refused:
        return
    total = sum(refused.values())
    # Counts and fixed words only: the text may have been steered by a log line.
    logger.info(
        "Left out %d fact%s the model proposed%s: %s.",
        total,
        "" if total == 1 else "s",
        after,
        ", ".join(f"{reason} {n}" for reason, n in sorted(refused.items())),
    )


async def advance_unless_crowded(
    outcome: Offered, advance: Callable[[], Awaitable[None]], crowded: str
) -> None:
    """Move the marker once what was offered all found room; log `crowded` when some did not."""
    if outcome.crowded:
        # Left where it was, the marker has what was sent asked about again, in a new request, on
        # a later night within its lookback, when what was offered already is known and what the
        # model gives again finds room; a change it does not give again is lost.
        logger.info(crowded)
        return
    # Moved whatever the answer, so that a reply that cannot be used is not paid for again each
    # night.
    await advance()


def closed_sentence(gate: Gate, *, no_model: str, dry_run: str, capped: str) -> str:
    if gate.reason == "dry_run":
        return dry_run
    if gate.reason == "capped":
        return capped
    return no_model


class ModelCalls:
    def __init__(
        self,
        engine: AsyncEngine,
        gate: Gate,
        provider: Provider,
        now_ms: int,
        *,
        job: str,
        wording: Wording,
    ) -> None:
        self.engine = engine
        self.gate = gate
        self.provider = provider
        self.now_ms = now_ms
        self.job = job
        self.wording = wording
        self.budget = Budget()

    async def send[T](
        self, request: ModelRequest, parse: Callable[[str], T]
    ) -> tuple[T | None, int]:
        """What `parse` makes of the answer, or None for an answer that cannot be read, and the
        call's id. Raises `Stop` when nothing more is to be sent, and `Skip` when this request
        failed in a way that may be its own."""
        request_bytes = (
            len(request.fixed.encode())
            + len(request.data.encode())
            + len(json.dumps(request.schema).encode())
        )
        gate = self.gate
        try:
            async with self.engine.connect() as conn:
                call_id = await self.budget.reserve(
                    conn,
                    job=self.job,
                    gate=gate,
                    request_bytes=request_bytes,
                    max_tokens=request.max_tokens,
                    stream_id=None,
                    run_id=None,
                    now_ms=self.now_ms,
                )
        except OperationalError:
            logger.warning(self.wording.spend_busy)
            raise Stop from None
        if call_id is None:
            logger.info(self.wording.capped)
            raise Stop
        body = request.data if gate.settings.keep_request_bodies else None
        outcome, usage = "error", None
        found: T | None = None
        try:
            try:
                reply = await self.provider.complete(request)
            except ProviderError as error:
                outcome, usage = error.kind, error.usage
                # The model's status is triage's to report, so this is only logged.
                if error.kind in ONE_REQUEST:
                    logger.warning(self.wording.one_unanswerable, error.kind)
                    raise Skip from None
                logger.warning(self.wording.unreachable, error.kind)
                raise Stop from None
            usage = reply.usage
            outcome = reply.stop if reply.stop != "done" else "invalid"
            if reply.stop == "done":
                try:
                    found = parse(reply.text)
                except ValueError:
                    found = None
                if found is not None:
                    outcome = "ok"
        finally:
            # Shielded, so that a night stopped from outside still settles what it reserved.
            await asyncio.shield(self._settle(call_id, outcome, usage, body))
        if found is None:
            logger.info(self.wording.unreadable)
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


async def in_turn[K](
    keys: Sequence[K],
    ask: Callable[[K], Awaitable[None]],
    *,
    clock: Callable[[], float],
    deadline: float,
    needed: float,
    has_room: Callable[[], Awaitable[bool]],
    wording: Wording,
) -> None:
    """Ask each key in order, until the night runs short of time, the inbox of room, or `ask`
    raises `Stop` or `Skip` too many times running."""
    skipped = 0
    for key in keys:
        if deadline - clock() < needed:
            logger.info(wording.out_of_time)
            break
        if not await has_room():
            # Asked now, what it found could not be offered, and would be paid for again.
            logger.info(wording.room_used)
            break
        try:
            await ask(key)
        except Stop:
            break
        except Skip:
            # Its marker stays, so it goes first again on a later night; were the night to stop
            # here, it would hold up every other key until what it would send aged out.
            skipped += 1
            if skipped >= SKIPS_IN_A_ROW:
                logger.warning(wording.skips_in_a_row)
                break
            continue
        except Exception as exc:
            # What the keys before it gave is kept, as each was recorded as it went, and its own
            # marker stays, so it is asked again on a later night.
            log_unexpected(logger, wording.one_failed, exc)
            continue
        skipped = 0
