"""What a call to a model costs, the monthly caps, and whether triage or the digest may call a
model at all.

Spend is counted in whole micro-dollars. Every call is written to `model_calls` at its worst-case
cost before it is sent and settled at its real cost afterwards, so that a call that times out, a
pass that is stopped and a hub that dies mid-request all leave their reservation counted.
"""

import math
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.model.base import Usage
from panoptes.model.presets import PRESETS, Preset, Price, price_for
from panoptes.store.model import (
    JobSettings,
    ModelSettings,
    finish_call,
    get_model_settings,
    insert_call,
    key_name,
    month_of,
    month_spend,
    record_spend_event,
)
from panoptes.store.model import usd_text as usd_text
from panoptes.store.secrets import get_secret

CostSource = Literal["provider", "price_table", "free", "unpriced"]
GateReason = Literal["no_provider", "no_key", "needs_price", "capped", "dry_run", "unreadable_key"]
SpendState = Literal["ok", "warning", "capped"]

_MICRO = Decimal(1_000_000)
# A billion dollars, or tokens, for any one call: far past any cap, and well inside SQLite's
# integers however absurd a figure a provider reports.
MAX_PER_CALL = 10**15


def _micro(amount: Decimal) -> int:
    # Up, so that rounding never lets spend creep past a cap.
    return min(max(0, math.ceil(amount)), MAX_PER_CALL)


def cost_micro(usage: Usage, price: Price | None) -> tuple[int, CostSource]:
    """What a call cost: the provider's own figure when it gives one, else its tokens at the
    price. A missing cache price is taken as the input price, which never makes a cache write
    look cheaper than it may be."""
    if usage.reported_cost_usd is not None:
        return _micro(usage.reported_cost_usd * _MICRO), "provider"
    if price is None:
        return 0, "unpriced"
    if not any((price.input, price.output, price.cache_read, price.cache_write)):
        return 0, "free"
    # A price per million tokens is the price in micro-dollars of a single token.
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_tokens * _or_input(price.cache_read, price)
        + usage.cache_write_tokens * _or_input(price.cache_write, price)
    )
    return _micro(total), "price_table"


def _or_input(amount: Decimal | None, price: Price) -> Decimal:
    return price.input if amount is None else amount


def reservation_micro(request_bytes: int, max_tokens: int, price: Price | None) -> int:
    """The most a call can cost: no tokeniser makes more tokens than bytes, each priced as the
    dearer of input and a cache write, and the whole of `max_tokens` written back."""
    if price is None:
        return 0
    per_input = max(price.input, _or_input(price.cache_write, price))
    return _micro(request_bytes * per_input + max_tokens * price.output)


@dataclass(frozen=True)
class Gate:
    """Whether a job may call a model now, and with what: for triage, one consistent view of the
    settings for the whole pass."""

    available: bool
    reason: GateReason | None
    preset: Preset | None
    model: str | None
    # Never in a repr, so that a gate in a log line or a traceback does not carry the key.
    key: str | None = field(repr=False)
    price: Price | None
    job: JobSettings | None
    settings: ModelSettings


@dataclass(frozen=True)
class Spend:
    month: str
    spent_micro: int
    tokens: int
    state: SpendState


def cap_micro(settings: ModelSettings) -> int | None:
    cap = settings.monthly_cap_usd
    # The cap has at most six decimals, so this is exact.
    return None if cap is None else int(cap * _MICRO)


async def spend_state(conn: AsyncConnection, settings: ModelSettings, now_ms: int) -> Spend:
    """This month's spend, reservations included, against the caps as they are now. A refused
    reservation counts for nothing here, so that one large request does not close the month to
    the smaller ones that still fit."""
    month = month_of(now_ms)
    spent, tokens = await month_spend(conn, now_ms)
    state: SpendState = "ok"
    for used, cap in ((spent, cap_micro(settings)), (tokens, settings.monthly_token_cap)):
        if cap is None:
            continue
        if used >= cap:
            return Spend(month, spent, tokens, "capped")
        if used * 5 >= cap * 4:
            state = "warning"
    return Spend(month, spent, tokens, state)


Choice = tuple[Preset | None, str | None, Price | None]


def _choice(job: JobSettings, default_model: Callable[[Preset], str | None]) -> Choice:
    preset = None if job.preset is None else PRESETS[job.preset]
    model = None if preset is None else job.model or default_model(preset)
    if preset is None or model is None:
        return preset, model, None
    return preset, model, price_for(preset, model, job.price)


def triage_choice(settings: ModelSettings) -> Choice:
    """The preset, model and price triage uses, which the gate and the cost preview share so
    that an estimate is always of what a pass would call."""
    return _choice(settings.triage, lambda preset: preset.triage_model)


def digest_choice(settings: ModelSettings) -> Choice:
    return _choice(settings.digest, lambda preset: preset.digest_model)


async def triage_gate(
    conn: AsyncConnection, box: SecretBox, now_ms: int, *, dry_run: bool = False
) -> Gate:
    """`dry_run` is a caller asking for one without the setting, as `run-once --dry-run` does for
    its one pass, so that the owner's own setting is never touched."""
    settings = await get_model_settings(conn)
    return await _gate(conn, box, now_ms, settings, settings.triage, triage_choice, dry_run)


async def digest_gate(
    conn: AsyncConnection, box: SecretBox, now_ms: int, *, dry_run: bool = False
) -> Gate:
    """As `triage_gate`, for the digest's own provider and model; the caps and the key of each
    preset are the same for both jobs."""
    settings = await get_model_settings(conn)
    return await _gate(conn, box, now_ms, settings, settings.digest, digest_choice, dry_run)


async def _gate(
    conn: AsyncConnection,
    box: SecretBox,
    now_ms: int,
    settings: ModelSettings,
    job: JobSettings,
    choose: Callable[[ModelSettings], Choice],
    dry_run: bool,
) -> Gate:
    preset, model, price = choose(settings)

    def closed(reason: GateReason, price: Price | None = None) -> Gate:
        return Gate(False, reason, preset, model, None, price, job, settings)

    if preset is None or model is None:
        return closed("no_provider")
    # A dry run calls nothing and spends nothing, so it needs neither a key nor room under a cap.
    if settings.dry_run or dry_run:
        return closed("dry_run", price)
    key = None
    if preset.auth != "none":
        try:
            key = await get_secret(conn, box, key_name(preset.id))
        except SecretUnreadable:
            return closed("unreadable_key", price)
        if key is None and preset.key_required:
            return closed("no_key", price)
    has_cap = settings.monthly_cap_usd is not None
    if price is None and has_cap and settings.monthly_token_cap is None:
        return closed("needs_price")
    if (await spend_state(conn, settings, now_ms)).state == "capped":
        return closed("capped", price)
    return Gate(True, None, preset, model, key, price, job, settings)


@asynccontextmanager
async def _write_locked(conn: AsyncConnection) -> AsyncIterator[None]:
    """A transaction that holds SQLite's writer lock from its first statement. pysqlite begins a
    transaction only before a write, so without this the month's total would be read outside it
    and two reservations could each see room that only one of them has."""
    if conn.in_transaction():
        raise RuntimeError("The connection already has a transaction open.")
    async with conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield


async def record_cap_events(
    conn: AsyncConnection,
    settings: ModelSettings,
    now_ms: int,
) -> None:
    """Record the warning and cap events the month's counted spend has reached under these caps.
    Spend reaches a cap when a call is counted or when the cap is lowered to what is spent."""
    month = month_of(now_ms)
    spent, tokens = await month_spend(conn, now_ms)
    for prefix, used, cap in (
        ("", spent, cap_micro(settings)),
        ("token_", tokens, settings.monthly_token_cap),
    ):
        if cap is None:
            continue
        kinds = []
        if used * 5 >= cap * 4:
            kinds.append(f"{prefix}warning")
        if used >= cap:
            kinds.append(f"{prefix}cap")
        for kind in kinds:
            await record_spend_event(
                conn, month=month, kind=kind, cap=cap, at_ms=now_ms, spent=used
            )


class Budget:
    """The calls of one pass. A call is reserved in the database before it is sent and settled
    after, so that nothing held here is needed for the spend to be right after a crash."""

    def __init__(self) -> None:
        self._prices: dict[int, tuple[Price | None, int]] = {}

    async def reserve(
        self,
        conn: AsyncConnection,
        *,
        job: str,
        gate: Gate,
        request_bytes: int,
        max_tokens: int,
        stream_id: int | None,
        run_id: int | None,
        now_ms: int,
        share: tuple[int, int] = (1, 1),
    ) -> int | None:
        """The call's id in `model_calls`, or None when the call could pass a cap, or, with a
        `share` of (numerator, denominator) below one, that share of a cap. `conn` must
        have no transaction open: the reservation commits in a transaction of its own. It waits
        up to the busy timeout for SQLite's writer lock, then raises `OperationalError`, which
        is best treated as a refusal; holding a write transaction on another connection of the
        same task while reserving would stall it every time."""
        if not gate.available or gate.preset is None or gate.model is None:
            raise ValueError("The gate is closed.")
        reserved = reservation_micro(request_bytes, max_tokens, gate.price)
        estimated = request_bytes + max_tokens
        async with _write_locked(conn):
            # The caps as they are now, so that a cap lowered during the pass holds at once.
            settings = await get_model_settings(conn)
            spent, tokens = await month_spend(conn, now_ms)
            for prefix, used, adding, cap in (
                ("", spent, reserved, cap_micro(settings)),
                ("token_", tokens, estimated, settings.monthly_token_cap),
            ):
                # Short of the cap itself, so it records no event: the owner is told of the month
                # reaching its caps, not of a share kept back.
                if (
                    cap is not None
                    and share != (1, 1)
                    and (used + adding) * share[1] > cap * share[0]
                ):
                    return None
                if cap is not None and (used >= cap or used + adding > cap):
                    # A refused call is never counted, so spend that climbs in the ordinary
                    # way stops short of the cap and would never record its event. From 80 %
                    # a refusal records it for the notice; the state and the gate still come
                    # from counted spend, so smaller calls go on. Below that it is one
                    # outsize request, which the run's error names.
                    if used * 5 >= cap * 4:
                        await record_spend_event(
                            conn,
                            month=month_of(now_ms),
                            kind=f"{prefix}cap",
                            cap=cap,
                            at_ms=now_ms,
                            spent=used,
                        )
                    return None
            call_id = await insert_call(
                conn,
                at_ms=now_ms,
                job=job,
                preset=gate.preset.id,
                model=gate.model,
                run_id=run_id,
                stream_id=stream_id,
                estimated_tokens=(request_bytes, max_tokens),
                reserved_micro=reserved,
            )
            await record_cap_events(conn, settings, now_ms)
        self._prices[call_id] = (gate.price, now_ms)
        return call_id

    async def settle(
        self,
        conn: AsyncConnection,
        call_id: int,
        *,
        outcome: str,
        usage: Usage | None,
        body: str | None,
    ) -> None:
        """Replace a reservation with what the call cost. Without usage, as after a time-out,
        the reservation stays as the cost, since the provider may have billed for it anyway.
        Like `reserve`, it can raise `OperationalError` after the busy timeout, and the call can
        then be settled again."""
        if call_id not in self._prices:
            raise ValueError("Not a call this budget reserved.")
        price, reserved_ms = self._prices[call_id]
        async with _write_locked(conn):
            settings = await get_model_settings(conn)
            await finish_call(
                conn,
                call_id,
                outcome=outcome,
                tokens=None
                if usage is None
                else (
                    min(usage.input_tokens, MAX_PER_CALL),
                    min(usage.output_tokens, MAX_PER_CALL),
                    min(usage.cache_read_tokens, MAX_PER_CALL),
                    min(usage.cache_write_tokens, MAX_PER_CALL),
                ),
                cost=None if usage is None else cost_micro(usage, price),
                body=body if settings.keep_request_bodies else None,
            )
            # Counted in the month the call was reserved in, as its row is.
            await record_cap_events(conn, settings, reserved_ms)
        del self._prices[call_id]
