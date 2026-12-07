from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.base import Usage
from panoptes.model.spend import Budget, triage_gate
from panoptes.store.model import key_name, spend_events
from panoptes.store.secrets import put_secret
from seed import DAY, Seed

INVALID = "Some settings are not valid."
KEY = "synthetic-provider-key-0123456789abcdef"
CAP_RULE = "Must be an amount of dollars from 0.01 to 100000, or null."
TOKEN_CAP_RULE = "Must be a whole number from 1000 to 10000000000, or null."  # noqa: S105


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def patch(client: AsyncClient, body: object) -> dict[str, object]:
    r = await client.patch("/api/settings/model", json=body, headers=await csrf_headers(client))
    result: dict[str, object] = r.json()
    result["status"] = r.status_code
    return result


async def spend(engine: AsyncEngine, box: SecretBox, now_ms: int, dollars: str) -> None:
    budget = Budget()
    async with engine.connect() as conn:
        gate = await triage_gate(conn, box, now_ms)
    async with engine.connect() as conn:
        call_id = await budget.reserve(
            conn,
            job="triage",
            gate=gate,
            request_bytes=0,
            max_tokens=0,
            stream_id=None,
            run_id=None,
            now_ms=now_ms,
        )
        assert call_id is not None
        usage = Usage(400, 100, reported_cost_usd=Decimal(dollars))
        await budget.settle(conn, call_id, outcome="ok", usage=usage, body=None)


async def test_spend_route_with_nothing_set(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/settings/spend")
    assert r.status_code == 200
    assert r.json() == {
        "cap_usd": None,
        "token_cap": None,
        "spent_usd": "0.000000",
        "spent_known": True,
        "tokens": 0,
        "month": "2027-01",
        "state": "ok",
        "gate": "no_provider",
        "priced": False,
        "model": {
            "state": "off",
            "reason": "no_provider",
            "sentence": "No model provider is set up, so Panoptes runs without the model.",
            "preset": None,
            "model": None,
            "priced": False,
            "last_error": None,
        },
        "months": [],
        "days": [],
    }


async def test_spend_route(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("anthropic"), KEY, clock.now_ms)
    changed = await patch(
        signed_in,
        {"triage": {"preset": "anthropic"}, "monthly_cap_usd": "1.00", "monthly_token_cap": 5_000},
    )
    assert changed["status"] == 200

    await spend(engine, box, clock.now_ms, "0.50")
    r = await signed_in.get("/api/settings/spend")
    assert r.json() == {
        "cap_usd": "1.00",
        "token_cap": 5_000,
        "spent_usd": "0.500000",
        "spent_known": True,
        "tokens": 500,
        "month": "2027-01",
        "state": "ok",
        "gate": None,
        "priced": True,
        "model": {
            "state": "on",
            "reason": None,
            "sentence": None,
            "preset": "anthropic",
            "model": "claude-haiku-5-5",
            "priced": True,
            "last_error": None,
        },
        "months": [],
        "days": [{"day": "2027-01-15", "cost_usd": "0.500000", "cost_known": True, "tokens": 500}],
    }

    await spend(engine, box, clock.now_ms, "0.30")
    body = (await signed_in.get("/api/settings/spend")).json()
    assert (body["state"], body["gate"], body["spent_usd"]) == ("warning", None, "0.800000")

    await spend(engine, box, clock.now_ms, "0.20")
    r = await signed_in.get("/api/settings/spend")
    assert (r.json()["state"], r.json()["gate"]) == ("capped", "capped")
    assert KEY not in r.text


async def test_the_token_cap_alone_can_warn(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("anthropic"), KEY, clock.now_ms)
    await patch(signed_in, {"triage": {"preset": "anthropic"}, "monthly_token_cap": 1_000})
    await spend(engine, box, clock.now_ms, "0")
    await spend(engine, box, clock.now_ms, "0")
    body = (await signed_in.get("/api/settings/spend")).json()
    assert (body["tokens"], body["state"], body["gate"]) == (1_000, "capped", "capped")


async def test_a_cap_lowered_to_the_spend_is_reached_at_once(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("anthropic"), KEY, clock.now_ms)
    await patch(signed_in, {"triage": {"preset": "anthropic"}})
    await spend(engine, box, clock.now_ms, "0.50")
    clock.advance(1_000)

    assert (await patch(signed_in, {"monthly_cap_usd": "0.50"}))["status"] == 200
    async with engine.connect() as conn:
        events = await spend_events(conn, 0)
    # Nothing more is spent under this cap, so the change is when the spend reaches it.
    assert [(e.kind, e.cap_micro, e.spent_micro, e.at_ms) for e in events] == [
        ("warning", 500_000, 500_000, clock.now_ms),
        ("cap", 500_000, 500_000, clock.now_ms),
    ]

    # Raised above the spend, and changed in other ways, the caps record nothing more.
    assert (await patch(signed_in, {"monthly_cap_usd": "5.00"}))["status"] == 200
    assert (await patch(signed_in, {"dry_run": True}))["status"] == 200
    async with engine.connect() as conn:
        assert len(await spend_events(conn, 0)) == 2


async def test_the_caps_are_bounded(signed_in: AsyncClient) -> None:
    for value in ("0", "0.009", "0.0000001", "100000.000001", 100_001, -1, True, "NaN"):
        r = await patch(signed_in, {"monthly_cap_usd": value})
        assert r["status"] == 422 and r["detail"] == INVALID, value
        assert r["fields"] == {"monthly_cap_usd": CAP_RULE}
    for token_cap in (0, 999, 10_000_000_001, 1.5, "5000", True):
        r = await patch(signed_in, {"monthly_token_cap": token_cap})
        assert r["status"] == 422 and r["fields"] == {"monthly_token_cap": TOKEN_CAP_RULE}
    for cap, tokens in (("0.01", 1_000), ("100000", 10_000_000_000), (None, None)):
        r = await patch(signed_in, {"monthly_cap_usd": cap, "monthly_token_cap": tokens})
        assert r["status"] == 200
        assert (r["monthly_cap_usd"], r["monthly_token_cap"]) == (cap, tokens)


async def test_spend_is_not_known_with_an_unpriced_call_this_month(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    await seed.call(clock.now_ms - 40 * DAY, None, "unpriced")
    await seed.call(clock.now_ms, None, "provider", 2_000)
    assert (await signed_in.get("/api/settings/spend")).json()["spent_known"] is True
    await seed.call(clock.now_ms, None, "unpriced")
    body = (await signed_in.get("/api/settings/spend")).json()
    assert (body["spent_usd"], body["spent_known"]) == ("0.002000", False)


async def test_months_lists_earlier_months_newest_first(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    await seed.call(clock.now_ms - 70 * DAY, None, "provider", 1_000)
    await seed.call(clock.now_ms - 60 * DAY, None, "unpriced")
    await seed.call(clock.now_ms - 20 * DAY, None, "provider", 2_500)
    await seed.call(clock.now_ms, None, "provider", 9_000)
    await seed.put(
        schema.spend_months, month="2026-10", cost_micro=4_000, tokens=50, calls=1, unpriced=False
    )
    body = (await signed_in.get("/api/settings/spend")).json()
    assert body["months"] == [
        {"month": "2026-12", "cost_usd": "0.002500", "cost_known": True, "tokens": 110},
        {"month": "2026-11", "cost_usd": "0.001000", "cost_known": False, "tokens": 220},
        {"month": "2026-10", "cost_usd": "0.004000", "cost_known": True, "tokens": 50},
    ]


async def test_days_lists_this_months_days_with_spend_oldest_first(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    # The last second of December and the first of January, in UTC, either side of the month.
    start_of_month = clock.now_ms - 14 * DAY - 8 * 3_600_000
    await seed.call(start_of_month - 1_000, None, "provider", 7_000)
    await seed.call(start_of_month, None, "provider", 1_000)
    await seed.call(start_of_month + 2 * DAY, None, "provider", 2_000)
    await seed.call(start_of_month + 2 * DAY + 3_600_000, None, "unpriced")
    await seed.call(clock.now_ms, None, "provider", 9_000)
    await seed.call(clock.now_ms - 1_000, None, "provider", 500)
    body = (await signed_in.get("/api/settings/spend")).json()
    assert body["days"] == [
        {"day": "2027-01-01", "cost_usd": "0.001000", "cost_known": True, "tokens": 110},
        {"day": "2027-01-03", "cost_usd": "0.002000", "cost_known": False, "tokens": 220},
        {"day": "2027-01-15", "cost_usd": "0.009500", "cost_known": True, "tokens": 220},
    ]
    assert body["spent_usd"] == "0.012500"
