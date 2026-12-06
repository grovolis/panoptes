"""Spend in the database: the gate before triage, reservations under the caps, and the events
recorded when a month reaches a cap."""

import asyncio
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.base import Usage
from panoptes.model.presets import PRESETS
from panoptes.model.spend import Budget, Gate, triage_gate
from panoptes.store.model import (
    get_model_settings,
    key_name,
    month_spend,
    set_model_settings,
    spend_events,
)
from panoptes.store.secrets import put_secret

KEY = "synthetic-provider-key-0123456789abcdef"
HAIKU = PRESETS["anthropic"].prices["claude-haiku-5-5"]
# 2027-02-01T00:00:00Z, the month after the clock fixture's.
NEXT_MONTH_MS = 1_801_440_000_000
DOLLAR = 1_000_000


async def configure(engine: AsyncEngine, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}} | changes, box=BOX)


async def add_key(engine: AsyncEngine, box: SecretBox, preset: str = "anthropic") -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name(preset), KEY, 0)


async def gate(engine: AsyncEngine, box: SecretBox, now_ms: int, *, dry_run: bool = False) -> Gate:
    async with engine.connect() as conn:
        return await triage_gate(conn, box, now_ms, dry_run=dry_run)


async def spent(engine: AsyncEngine, now_ms: int) -> tuple[int, int]:
    async with engine.connect() as conn:
        return await month_spend(conn, now_ms)


async def events(engine: AsyncEngine) -> list[tuple[str, str, int, int]]:
    async with engine.connect() as conn:
        return [(e.month, e.kind, e.cap_micro, e.spent_micro) for e in await spend_events(conn, 0)]


async def call_row(engine: AsyncEngine, call_id: int) -> Any:
    async with engine.connect() as conn:
        c = schema.model_calls.c
        return (await conn.execute(sa.select(schema.model_calls).where(c.id == call_id))).one()


async def reserve(
    engine: AsyncEngine,
    budget: Budget,
    g: Gate,
    now_ms: int,
    *,
    request_bytes: int = 0,
    max_tokens: int = 0,
    share: tuple[int, int] = (1, 1),
) -> int | None:
    async with engine.connect() as conn:
        return await budget.reserve(
            conn,
            job="triage",
            gate=g,
            request_bytes=request_bytes,
            max_tokens=max_tokens,
            stream_id=None,
            run_id=None,
            now_ms=now_ms,
            share=share,
        )


async def settle(
    engine: AsyncEngine,
    budget: Budget,
    call_id: int,
    *,
    outcome: str = "ok",
    usage: Usage | None = None,
    body: str | None = None,
) -> None:
    async with engine.connect() as conn:
        await budget.settle(conn, call_id, outcome=outcome, usage=usage, body=body)


async def spend(engine: AsyncEngine, box: SecretBox, now_ms: int, dollars: str) -> int:
    """A call that cost what the provider reported, through a reservation and its settlement."""
    budget = Budget()
    g = await gate(engine, box, now_ms)
    assert g.available, g.reason
    call_id = await reserve(engine, budget, g, now_ms)
    assert call_id is not None
    await settle(engine, budget, call_id, usage=Usage(1, 1, reported_cost_usd=Decimal(dollars)))
    return call_id


async def test_gate_reasons(engine: AsyncEngine, box: SecretBox, clock: Clock) -> None:
    now = clock.now_ms
    assert (await gate(engine, box, now)).reason == "no_provider"

    await configure(engine)
    closed = await gate(engine, box, now)
    assert (closed.available, closed.reason, closed.key) == (False, "no_key", None)

    await add_key(engine, box)
    open_ = await gate(engine, box, now)
    assert open_.available and open_.reason is None
    assert open_.preset == PRESETS["anthropic"] and open_.model == "claude-haiku-5-5"
    assert open_.key == KEY and open_.price == HAIKU
    assert open_.job is not None and open_.job.preset == "anthropic"
    assert open_.settings.triage.preset == "anthropic"

    await configure(engine, dry_run=True)
    assert (await gate(engine, box, now)).reason == "dry_run"
    await configure(engine, dry_run=False, monthly_cap_usd="1.00")
    assert (await gate(engine, box, now)).available

    await spend(engine, box, now, "1.00")
    assert (await gate(engine, box, now)).reason == "capped"


async def test_dry_run_needs_no_key_and_still_names_the_model(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, dry_run=True)
    g = await gate(engine, box, clock.now_ms)
    assert (g.available, g.reason, g.key) == (False, "dry_run", None)
    assert g.preset == PRESETS["anthropic"] and g.model == "claude-haiku-5-5"


async def test_a_dry_run_asked_for_by_the_caller_closes_the_gate_without_the_setting(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine)
    await add_key(engine, box)
    assert (await gate(engine, box, clock.now_ms)).available
    g = await gate(engine, box, clock.now_ms, dry_run=True)
    assert (g.available, g.reason, g.key) == (False, "dry_run", None)
    assert g.preset == PRESETS["anthropic"] and g.model == "claude-haiku-5-5"
    async with engine.connect() as conn:
        assert (await get_model_settings(conn)).dry_run is False


async def test_a_key_that_will_not_open_closes_the_gate(engine: AsyncEngine, clock: Clock) -> None:
    await configure(engine)
    await add_key(engine, SecretBox(bytes(32)))
    g = await gate(engine, SecretBox(bytes(range(32))), clock.now_ms)
    assert (g.available, g.reason, g.key) == (False, "unreadable_key", None)


async def test_a_cap_needs_a_price_or_a_token_cap(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, triage={"preset": "openai"}, monthly_cap_usd="5")
    await add_key(engine, box, "openai")
    assert (await gate(engine, box, clock.now_ms)).reason == "needs_price"

    await configure(engine, triage={"preset": "openai"}, monthly_token_cap=100_000)
    unpriced = await gate(engine, box, clock.now_ms)
    assert unpriced.available and unpriced.price is None

    no_caps = {"monthly_cap_usd": None, "monthly_token_cap": None}
    await configure(engine, triage={"preset": "openai"}, **no_caps)
    assert (await gate(engine, box, clock.now_ms)).available


async def test_a_preset_without_a_model_is_no_provider(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, triage={"preset": "ollama"})
    assert (await gate(engine, box, clock.now_ms)).reason == "no_provider"
    await configure(engine, triage={"preset": "ollama", "model": "example-model"})
    local = await gate(engine, box, clock.now_ms)
    assert local.available and local.key is None and local.price is not None
    assert local.price.input == 0


async def test_reservation_refused_past_the_cap(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.99")
    g = await gate(engine, box, now)
    assert g.available
    budget = Budget()
    # 40 000 output tokens at $0.50 per million: $0.02.
    assert await reserve(engine, budget, g, now, max_tokens=40_000) is None
    # A refusal at 80 % or more records the cap's event, for its notice, but counts nothing,
    # so the gate stays open to smaller requests.
    assert await events(engine) == [
        ("2027-01", "warning", DOLLAR, 990_000),
        ("2027-01", "cap", DOLLAR, 990_000),
    ]
    assert await spent(engine, now) == (990_000, 2)
    assert (await gate(engine, box, now)).available
    assert await reserve(engine, budget, g, now, max_tokens=40_000) is None
    assert await reserve(engine, budget, g, now, max_tokens=20_000) is not None
    assert (await spent(engine, now))[0] == DOLLAR
    assert len(await events(engine)) == 2


async def test_a_share_of_the_cap_refuses_past_its_line_and_records_nothing(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.78")
    g = await gate(engine, box, now)
    budget = Budget()
    # $0.02 would bring the month to 80 %, which is the line; $0.025 would pass it.
    assert await reserve(engine, budget, g, now, max_tokens=50_000, share=(4, 5)) is None
    assert await events(engine) == []
    assert (await spent(engine, now))[0] == 780_000
    assert await reserve(engine, budget, g, now, max_tokens=40_000, share=(4, 5)) is not None
    # Counted spend reaching 80 % is told as ever; a share refused at the line adds nothing.
    reached = await events(engine)
    assert reached == [("2027-01", "warning", DOLLAR, 800_000)]
    assert await reserve(engine, budget, g, now, max_tokens=2, share=(4, 5)) is None
    assert await events(engine) == reached
    # The whole cap is still open to the passes.
    assert await reserve(engine, budget, g, now, max_tokens=40_000) is not None


async def test_an_oversized_request_far_below_the_cap_leaves_the_month_open(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.10")
    g = await gate(engine, box, now)
    budget = Budget()
    # A worst case of $1.00 on its own.
    assert await reserve(engine, budget, g, now, max_tokens=2_000_000) is None
    assert await events(engine) == []
    after = await gate(engine, box, now)
    assert after.available
    assert await reserve(engine, budget, after, now, max_tokens=1_000) is not None


async def test_cap_moved_away_and_back_with_spend_below_it_stays_open(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.10")
    g = await gate(engine, box, now)
    assert await reserve(engine, Budget(), g, now, max_tokens=2_000_000) is None
    await configure(engine, monthly_cap_usd="2.00")
    await configure(engine, monthly_cap_usd="1.00")
    assert (await gate(engine, box, now)).available
    assert await events(engine) == []


async def test_a_reservation_that_fits_is_granted_up_to_the_cap(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.98")
    g = await gate(engine, box, now)
    budget = Budget()
    call_id = await reserve(engine, budget, g, now, max_tokens=40_000)
    assert call_id is not None
    assert (await spent(engine, now))[0] == DOLLAR
    assert (await gate(engine, box, now)).reason == "capped"
    # The worst case was far above what the call cost, so the month opens again.
    await settle(engine, budget, call_id, usage=Usage(1_000, 1_000))
    assert (await spent(engine, now))[0] == 980_000 + 100 + 500
    assert (await gate(engine, box, now)).available


async def test_concurrent_reservations_cannot_together_pass_the_cap(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    g = await gate(engine, box, now)
    budget = Budget()
    # Each $0.30, so that three fit under the cap and four do not.
    granted = await asyncio.gather(
        *(reserve(engine, budget, g, now, max_tokens=600_000) for _ in range(4))
    )
    assert sum(1 for call_id in granted if call_id is not None) == 3
    assert (await spent(engine, now))[0] <= DOLLAR


async def test_timeout_keeps_its_reservation(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    g = await gate(engine, box, now)
    call_id = await reserve(engine, budget, g, now, request_bytes=8_000, max_tokens=1_000)
    assert call_id is not None
    # 8 000 bytes at the cache-write price, 1 000 tokens at the output price.
    assert await spent(engine, now) == (1_000 + 500, 9_000)
    await settle(engine, budget, call_id, outcome="timeout")
    row = await call_row(engine, call_id)
    assert (row.outcome, row.cost_micro, row.cost_source) == ("timeout", 1_500, "reservation")
    assert await spent(engine, now) == (1_500, 9_000)


async def test_a_call_never_settled_stays_reserved(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    call_id = await reserve(engine, Budget(), await gate(engine, box, now), now, max_tokens=2_000)
    assert call_id is not None
    row = await call_row(engine, call_id)
    assert (row.outcome, row.cost_micro, row.job, row.preset, row.model) == (
        "reserved",
        1_000,
        "triage",
        "anthropic",
        "claude-haiku-5-5",
    )
    assert await spent(engine, now) == (1_000, 2_000)


async def test_settling_replaces_the_reservation_with_the_cost(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    call_id = await reserve(
        engine, budget, await gate(engine, box, now), now, request_bytes=80_000, max_tokens=4_000
    )
    assert call_id is not None
    usage = Usage(1_000_000, 10_000, cache_read_tokens=100_000, cache_write_tokens=8_000)
    await settle(engine, budget, call_id, usage=usage)
    row = await call_row(engine, call_id)
    assert (row.outcome, row.cost_source) == ("ok", "price_table")
    assert row.cost_micro == 100_000 + 5_000 + 1_000 + 1_000
    assert (row.input_tokens, row.output_tokens) == (1_000_000, 10_000)
    assert (row.cache_read_tokens, row.cache_write_tokens) == (100_000, 8_000)
    assert await spent(engine, now) == (107_000, 1_118_000)


async def test_a_reported_cost_above_the_reservation_is_recorded_as_reported(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    budget = Budget()
    call_id = await reserve(engine, budget, await gate(engine, box, now), now, max_tokens=2_000)
    assert call_id is not None
    await settle(engine, budget, call_id, usage=Usage(10, 10, reported_cost_usd=Decimal("1.5")))
    row = await call_row(engine, call_id)
    assert (row.cost_micro, row.cost_source) == (1_500_000, "provider")
    assert ("2027-01", "cap", DOLLAR, 1_500_000) in await events(engine)
    assert (await gate(engine, box, now)).reason == "capped"


async def test_warning_at_80_percent_once_per_month_and_cap(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "0.79")
    assert await events(engine) == []
    await spend(engine, box, now, "0.01")
    await spend(engine, box, now, "0.05")
    assert await events(engine) == [("2027-01", "warning", DOLLAR, 800_000)]

    await configure(engine, monthly_cap_usd="2.00")
    await spend(engine, box, now, "0.74")
    assert len(await events(engine)) == 1
    await spend(engine, box, now, "0.01")
    assert await events(engine) == [
        ("2027-01", "warning", DOLLAR, 800_000),
        ("2027-01", "warning", 2 * DOLLAR, 1_600_000),
    ]


async def test_the_token_cap_counts_reservations(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_token_cap=10_000)
    await add_key(engine, box)
    budget = Budget()
    g = await gate(engine, box, now)
    first = await reserve(engine, budget, g, now, request_bytes=6_000, max_tokens=1_000)
    assert first is not None
    assert await events(engine) == []
    assert await reserve(engine, budget, g, now, request_bytes=2_000, max_tokens=1_001) is None
    assert await events(engine) == []
    assert (await gate(engine, box, now)).available
    assert await reserve(engine, budget, g, now, request_bytes=2_000, max_tokens=1_000) is not None
    assert await events(engine) == [
        ("2027-01", "token_warning", 10_000, 10_000),
        ("2027-01", "token_cap", 10_000, 10_000),
    ]
    assert (await gate(engine, box, now)).reason == "capped"


async def test_a_refusal_at_80_percent_of_the_token_cap_records_its_cap_once(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_token_cap=10_000)
    await add_key(engine, box)
    budget = Budget()
    g = await gate(engine, box, now)
    assert await reserve(engine, budget, g, now, max_tokens=8_500) is not None
    assert await reserve(engine, budget, g, now, max_tokens=2_000) is None
    assert await reserve(engine, budget, g, now, max_tokens=2_000) is None
    assert await events(engine) == [
        ("2027-01", "token_warning", 10_000, 8_500),
        ("2027-01", "token_cap", 10_000, 8_500),
    ]
    assert (await gate(engine, box, now)).available


async def test_a_refusal_under_the_token_cap_at_no_use_leaves_the_month_open(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_token_cap=5_000)
    await add_key(engine, box)
    g = await gate(engine, box, now)
    assert await reserve(engine, Budget(), g, now, request_bytes=4_000, max_tokens=2_000) is None
    assert await events(engine) == []
    assert (await gate(engine, box, now)).available
    assert await spent(engine, now) == (0, 0)


async def test_the_token_cap_warns_at_80_percent(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_token_cap=10_000)
    await add_key(engine, box)
    budget = Budget()
    call_id = await reserve(engine, budget, await gate(engine, box, now), now, max_tokens=8_000)
    assert call_id is not None
    assert await events(engine) == [("2027-01", "token_warning", 10_000, 8_000)]
    await settle(engine, budget, call_id, usage=Usage(5_000, 5_000))
    assert ("2027-01", "token_cap", 10_000, 10_000) in await events(engine)
    assert (await gate(engine, box, now)).reason == "capped"


async def test_raising_the_cap_reopens_the_gate(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, now, "1.00")
    assert (await gate(engine, box, now)).reason == "capped"
    await configure(engine, monthly_cap_usd="1.50")
    assert (await gate(engine, box, now)).available
    await configure(engine, monthly_cap_usd=None)
    assert (await gate(engine, box, now)).available


async def test_new_month_reopens_the_gate(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, clock.now_ms, "1.00")
    assert (await gate(engine, box, NEXT_MONTH_MS - 1)).reason == "capped"
    assert (await gate(engine, box, NEXT_MONTH_MS)).available
    assert await spent(engine, NEXT_MONTH_MS) == (0, 0)
    assert await spent(engine, NEXT_MONTH_MS - 1) == (DOLLAR, 2)


async def test_request_bodies_kept_only_when_asked(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    g = await gate(engine, box, now)
    dropped = await reserve(engine, budget, g, now)
    assert dropped is not None
    await settle(engine, budget, dropped, usage=Usage(1, 1), body='{"data": "dropped"}')
    assert (await call_row(engine, dropped)).request_body is None

    await configure(engine, keep_request_bodies=True)
    kept = await reserve(engine, budget, g, now)
    assert kept is not None
    await settle(engine, budget, kept, usage=Usage(1, 1), body='{"data": "kept"}')
    assert (await call_row(engine, kept)).request_body == '{"data": "kept"}'


async def test_events_are_listed_from_a_time(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, monthly_cap_usd="1.00")
    await add_key(engine, box)
    await spend(engine, box, clock.now_ms, "0.80")
    async with engine.connect() as conn:
        assert len(await spend_events(conn, clock.now_ms)) == 1
        assert await spend_events(conn, clock.now_ms + 1) == []


async def test_a_reservation_needs_a_connection_without_a_transaction(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    async with engine.connect() as conn:
        g = await triage_gate(conn, box, clock.now_ms)
        with pytest.raises(RuntimeError, match="already has a transaction"):
            await budget.reserve(
                conn,
                job="triage",
                gate=g,
                request_bytes=0,
                max_tokens=0,
                stream_id=None,
                run_id=None,
                now_ms=clock.now_ms,
            )


async def test_a_closed_gate_cannot_reserve(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    closed = await gate(engine, box, clock.now_ms)
    with pytest.raises(ValueError, match="closed"):
        await reserve(engine, Budget(), closed, clock.now_ms)


async def test_only_a_call_of_this_budget_can_be_settled(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine)
    await add_key(engine, box)
    call_id = await reserve(engine, Budget(), await gate(engine, box, clock.now_ms), clock.now_ms)
    assert call_id is not None
    with pytest.raises(ValueError, match="Not a call"):
        await settle(engine, Budget(), call_id)


async def test_absurd_token_counts_are_stored(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    call_id = await reserve(engine, budget, await gate(engine, box, clock.now_ms), clock.now_ms)
    assert call_id is not None
    await settle(engine, budget, call_id, usage=Usage(10**30, 0, reported_cost_usd=Decimal(0)))
    assert (await call_row(engine, call_id)).input_tokens == 10**15


async def test_a_reservation_that_cannot_take_the_lock_leaves_nothing_behind(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    g = await gate(engine, box, now)
    async with engine.connect() as holder, engine.connect() as conn:
        await conn.exec_driver_sql("PRAGMA busy_timeout=50")
        await conn.commit()
        await holder.exec_driver_sql("BEGIN IMMEDIATE")
        with pytest.raises(sa.exc.OperationalError):
            await budget.reserve(
                conn,
                job="triage",
                gate=g,
                request_bytes=0,
                max_tokens=1_000,
                stream_id=None,
                run_id=None,
                now_ms=now,
            )
        assert not conn.in_transaction()
        await holder.rollback()
    assert await spent(engine, now) == (0, 0)


async def test_a_settlement_that_cannot_take_the_lock_can_be_made_again(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    now = clock.now_ms
    await configure(engine)
    await add_key(engine, box)
    budget = Budget()
    call_id = await reserve(engine, budget, await gate(engine, box, now), now, max_tokens=2_000)
    assert call_id is not None
    async with engine.connect() as holder, engine.connect() as conn:
        await conn.exec_driver_sql("PRAGMA busy_timeout=50")
        await conn.commit()
        await holder.exec_driver_sql("BEGIN IMMEDIATE")
        with pytest.raises(sa.exc.OperationalError):
            await budget.settle(conn, call_id, outcome="ok", usage=Usage(10, 10), body=None)
        await holder.rollback()
    await settle(engine, budget, call_id, usage=Usage(10, 10))
    assert (await call_row(engine, call_id)).outcome == "ok"
