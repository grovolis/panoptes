"""The model's status as the dashboard, the spending page and the diagnostics page report it, and
the recent runs."""

from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.base import Usage
from panoptes.model.spend import Budget, triage_gate
from panoptes.store.model import LAST_ERROR, key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting
from seed import DAY, MIN, H, Seed

KEY = "test-key-not-real"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def configure(engine: AsyncEngine, box: SecretBox, preset: str, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": preset}} | changes, box=box)
        await put_secret(conn, box, key_name(preset), KEY, 0)


async def spend(engine: AsyncEngine, box: SecretBox, now_ms: int, micro: int) -> None:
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
        usage = Usage(0, 0, reported_cost_usd=Decimal(micro).scaleb(-6))
        await budget.settle(conn, call_id, outcome="ok", usage=usage, body=None)


async def body(client: AsyncClient, path: str) -> dict[str, Any]:
    r = await client.get(path)
    assert r.status_code == 200, r.text
    found: dict[str, Any] = r.json()
    return found


async def test_diagnostics_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/diagnostics")).status_code == 401


async def test_diagnostics_with_nothing_set(signed_in: AsyncClient) -> None:
    assert await body(signed_in, "/api/diagnostics") == {
        "model": {
            "state": "off",
            "reason": "no_provider",
            "sentence": "No model provider is set up, so Panoptes runs without the model.",
            "preset": None,
            "model": None,
            "priced": False,
            "last_error": None,
        },
        "runs": [],
        "deliveries": {"failed_24h": 0, "latest": []},
        "heartbeat": {"configured": False, "last_ms": None, "ok": None, "failing_since_ms": None},
    }


async def test_capped_everywhere_agrees(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    await configure(engine, box, "anthropic", monthly_cap_usd="0.01")
    await spend(engine, box, clock.now_ms, 10_000)
    spent = await body(signed_in, "/api/settings/spend")
    assert spent["state"] == "capped" and spent["model"]["reason"] == "capped"
    assert spent["model"]["state"] == "off" and spent["priced"] is True
    dashboard = await body(signed_in, "/api/dashboard")
    assert dashboard["model"]["reason"] == "capped"
    diagnostics = await body(signed_in, "/api/diagnostics")
    assert diagnostics["model"]["reason"] == "capped"
    assert spent["model"] == dashboard["model"] == diagnostics["model"]


async def test_spend_says_unpriced(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    await configure(engine, box, "openai", triage={"preset": "openai", "model": "gpt-unpriced"})
    spent = await body(signed_in, "/api/settings/spend")
    assert spent["priced"] is False
    assert spent["model"]["model"] == "gpt-unpriced" and spent["model"]["priced"] is False


async def test_failing_is_reported_with_the_providers_trouble(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    await configure(engine, box, "anthropic")
    async with engine.begin() as conn:
        await set_setting(conn, LAST_ERROR, {"kind": "rate_limited", "at_ms": 42})
    model = (await body(signed_in, "/api/diagnostics"))["model"]
    assert model == {
        "state": "failing",
        "reason": None,
        "sentence": (
            "The model provider is limiting requests. The last run went on without the model."
        ),
        "preset": "anthropic",
        "model": "claude-haiku-5-5",
        "priced": True,
        "last_error": {
            "kind": "rate_limited",
            "sentence": "The model provider is limiting requests.",
            "at_ms": 42,
        },
    }


async def test_recent_runs_newest_first_with_errors(signed_in: AsyncClient, seed: Seed) -> None:
    older = await seed.run(seed.now_ms - 10 * MIN, events_read=5)
    newer = await seed.run(
        seed.now_ms - 2 * MIN,
        events_read=9,
        candidates=4,
        new_issues=2,
        triaged=3,
        model_cost_micro=4_200,
        digest_items=2,
        alerts=1,
        error="A\nB",
    )
    runs = (await body(signed_in, "/api/diagnostics"))["runs"]
    assert [r["id"] for r in runs] == [newer, older]
    assert runs[0] == {
        "id": newer,
        "started_ms": seed.now_ms - 2 * MIN,
        "finished_ms": seed.now_ms - 2 * MIN + 2_000,
        "events_read": 9,
        "candidates": 4,
        "new_issues": 2,
        "triaged": 3,
        "cost_usd": "0.004200",
        "cost_known": True,
        "digest_items": 2,
        "alerts": 1,
        "errors": ["A", "B"],
    }
    assert runs[1]["errors"] == [] and runs[1]["cost_usd"] == "0.000000"


async def test_an_unfinished_run_is_listed(signed_in: AsyncClient, seed: Seed) -> None:
    run = await seed.run(seed.now_ms - MIN, finished_ms=None)
    [found] = (await body(signed_in, "/api/diagnostics"))["runs"]
    assert (found["id"], found["finished_ms"]) == (run, None)


async def test_recent_runs_capped_at_50(signed_in: AsyncClient, seed: Seed) -> None:
    ids = [await seed.run(seed.now_ms - (60 - n) * MIN) for n in range(55)]
    runs = (await body(signed_in, "/api/diagnostics"))["runs"]
    assert [r["id"] for r in runs] == ids[::-1][:50]


async def test_dashboard_counts_model_work_today(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.run(seed.now_ms - 3 * MIN, triaged=2, model_cost_micro=4_000, digest_items=2)
    await seed.run(seed.now_ms - 2 * MIN, triaged=1, model_cost_micro=200, alerts=1)
    await seed.run(seed.now_ms - DAY - MIN, triaged=50, model_cost_micro=9_999, alerts=9)
    # Still going, so not counted yet.
    await seed.run(seed.now_ms - MIN, finished_ms=None, triaged=7, alerts=7)
    p = (await body(signed_in, "/api/dashboard"))["pipeline"]
    assert p["triaged"] == 3 and p["model_cost_usd"] == "0.004200"
    assert p["model_cost_known"] is True
    assert p["digest_items"] == 2 and p["alerts"] == 1


async def test_no_body_holds_the_key(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    await configure(engine, box, "anthropic")
    for path in ("/api/dashboard", "/api/settings/spend", "/api/diagnostics"):
        r = await signed_in.get(path)
        assert r.status_code == 200
        assert KEY not in r.text


async def test_a_run_with_an_unpriced_call_has_no_known_cost(
    signed_in: AsyncClient, seed: Seed
) -> None:
    priced = await seed.run(seed.now_ms - 3 * MIN, triaged=1, model_cost_micro=300)
    await seed.call(seed.now_ms - 3 * MIN, priced, "price_table", 300)
    # A provider's own figure is known though the model has no price.
    reported = await seed.run(seed.now_ms - 2 * MIN, triaged=1, model_cost_micro=100)
    await seed.call(seed.now_ms - 2 * MIN, reported, "provider", 100)
    unpriced = await seed.run(seed.now_ms - MIN, triaged=2)
    await seed.call(seed.now_ms - MIN, unpriced, "price_table", 0)
    await seed.call(seed.now_ms - MIN, unpriced, "unpriced", 0)
    runs = {r["id"]: r for r in (await body(signed_in, "/api/diagnostics"))["runs"]}
    assert runs[priced]["cost_known"] is True
    assert runs[reported]["cost_known"] is True
    assert runs[unpriced]["cost_known"] is False


async def test_todays_cost_is_unknown_when_any_call_was_unpriced(
    signed_in: AsyncClient, seed: Seed
) -> None:
    run = await seed.run(seed.now_ms - 2 * MIN, triaged=1, model_cost_micro=300)
    await seed.call(seed.now_ms - 2 * MIN, run, "price_table", 300)
    old = await seed.run(seed.now_ms - DAY - MIN, triaged=1)
    await seed.call(seed.now_ms - DAY - MIN, old, "unpriced")
    assert (await body(signed_in, "/api/dashboard"))["pipeline"]["model_cost_known"] is True
    today = await seed.run(seed.now_ms - MIN, triaged=1)
    await seed.call(seed.now_ms - MIN, today, "unpriced")
    p = (await body(signed_in, "/api/dashboard"))["pipeline"]
    assert (p["model_cost_usd"], p["model_cost_known"]) == ("0.000300", False)


async def test_diagnostics_lists_failed_deliveries(signed_in: AsyncClient, seed: Seed) -> None:
    channel = await seed.insert(
        schema.channels,
        name="Phone",
        kind="pushover",
        alerts=True,
        digest=False,
        notices=False,
        created_ms=seed.now_ms - 3 * DAY,
    )
    note = await seed.insert(
        schema.notifications,
        kind="alert",
        created_ms=seed.now_ms - 2 * H,
        title="<b>web</b> is down",
        message={},
    )

    async def delivery(status: str, at_ms: int, error: str | None = None) -> int:
        return await seed.insert(
            schema.deliveries,
            notification_id=note,
            channel_id=channel,
            status=status,
            attempts=6 if status == "failed" else 1,
            last_attempt_ms=at_ms,
            sent_ms=at_ms if status == "sent" else None,
            error=error,
        )

    # Failed long ago, failed lately, and then a run of sent ones that push the first off the list.
    await delivery("failed", seed.now_ms - 2 * DAY, "Sending to the channel failed.")
    failed = await delivery("failed", seed.now_ms - H, "The channel did not answer in time.")
    sent = [await delivery("sent", seed.now_ms - n * MIN) for n in range(9, 0, -1)]
    found = (await body(signed_in, "/api/diagnostics"))["deliveries"]
    assert found["failed_24h"] == 1
    assert [d["id"] for d in found["latest"]] == [*sent[::-1], failed]
    assert found["latest"][-1] == {
        "id": failed,
        "created_ms": seed.now_ms - 2 * H,
        "kind": "alert",
        "title": "<b>web</b> is down",
        "channel": "Phone",
        "status": "failed",
        "attempts": 6,
        "sent_ms": None,
        "error": "The channel did not answer in time.",
    }


async def test_the_noise_route_gives_each_source_over_thirty_days_by_default(
    signed_in: AsyncClient, seed: Seed
) -> None:
    source = await seed.source("nas")
    await seed.issue(source, None, "recent", first_seen_ms=seed.now_ms - 3 * DAY)
    await seed.issue(source, None, "older", first_seen_ms=seed.now_ms - 40 * DAY)

    found = await body(signed_in, "/api/diagnostics/noise")
    assert found == {
        "days": 30,
        "sources": [
            {
                "source_id": source,
                "name": "nas",
                "kind": "docker_local",
                "raised": 1,
                "alerted": 0,
                "muted": 0,
                "ignored": 0,
                "pinned_down": 0,
                "resolved_untouched": 0,
            }
        ],
    }
    ninety = await body(signed_in, "/api/diagnostics/noise?days=90")
    assert ninety["days"] == 90
    assert ninety["sources"][0]["raised"] == 2


@pytest.mark.parametrize("days", ["14", "0", "abc", "", "-7", "7.0"])
async def test_the_noise_route_refuses_any_other_period(signed_in: AsyncClient, days: str) -> None:
    response = await signed_in.get(f"/api/diagnostics/noise?days={days}")
    assert response.status_code == 422
    assert response.json() == {"detail": "days must be 7, 30 or 90."}


async def test_the_noise_route_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/diagnostics/noise")).status_code == 401
