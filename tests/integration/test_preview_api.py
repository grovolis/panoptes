"""The 24-hour preview of what each volume preset would have sent to the model and cost."""

from math import ceil
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.model.base import Usage
from panoptes.model.presets import PRESETS
from panoptes.model.spend import cost_micro, usd_text
from panoptes.store.model import set_model_settings
from panoptes.store.settings import VOLUME_PRESETS, set_pipeline_settings
from panoptes.triage.prompt import FIXED
from seed import DAY, MIN, H, Seed

PATH = "/api/settings/volume/preview"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def configure(engine: AsyncEngine, **triage: Any) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": triage}, box=BOX)


async def preview(client: AsyncClient) -> dict[str, Any]:
    r = await client.get(PATH)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def created(seed: Seed, issue_id: int, at_ms: int, kind: str = "created") -> None:
    await seed.insert(schema.issue_events, issue_id=issue_id, at_ms=at_ms, type=kind, detail={})


async def sample(seed: Seed, issue_id: int, text: str) -> None:
    await seed.insert(
        schema.issue_samples, issue_id=issue_id, at_ms=seed.now_ms, slot="first", text=text
    )


async def two_errors(seed: Seed) -> int:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    for title in ("ERROR one", "ERROR two"):
        issue = await seed.issue(nas, app, title, level=40)
        await created(seed, issue, seed.now_ms - H)
    return app


async def test_preview_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get(PATH)).status_code == 401


async def test_preview_without_price(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    await configure(engine, preset="openai")
    await two_errors(seed)
    body = await preview(signed_in)
    assert body["cost_unknown"] == "unpriced"
    assert body["window_hours"] == 24
    expected = {"groups": 2, "requests": 1, "cost_usd": None}
    assert body["presets"]["balanced"] == expected
    assert body["presets"]["frugal"] == expected
    assert body["current"] == expected
    assert set(body["presets"]) == set(VOLUME_PRESETS)


async def test_preview_without_provider(signed_in: AsyncClient, seed: Seed) -> None:
    await two_errors(seed)
    body = await preview(signed_in)
    assert body["cost_unknown"] == "no_provider"
    assert body["current"]["cost_usd"] is None


async def test_preview_local_is_free(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    await configure(engine, preset="ollama", model="local-model")
    await two_errors(seed)
    body = await preview(signed_in)
    assert body["cost_unknown"] is None
    assert body["presets"]["thorough"]["cost_usd"] == "0.000000"


async def test_preview_priced(signed_in: AsyncClient, engine: AsyncEngine, seed: Seed) -> None:
    await configure(engine, preset="anthropic")
    await two_errors(seed)
    body = await preview(signed_in)
    assert body["cost_unknown"] is None
    balanced, thorough = body["presets"]["balanced"], body["presets"]["thorough"]
    assert balanced["cost_usd"] is not None and thorough["cost_usd"] is not None
    # More samples with context lines around them cost more for the same groups.
    assert float(thorough["cost_usd"]) > float(balanced["cost_usd"]) > 0


async def test_preview_current_follows_the_settings(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    warning = await seed.issue(nas, app, "WARN slow", level=30)
    await created(seed, warning, seed.now_ms - H)
    async with engine.begin() as conn:
        await set_pipeline_settings(conn, VOLUME_PRESETS["frugal"])
    body = await preview(signed_in)
    assert body["current"]["groups"] == 0
    assert body["presets"]["balanced"]["groups"] == 1


async def test_preview_recorded_from_runs(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.run(seed.now_ms - H, triaged=4, model_cost_micro=2_500)
    await seed.run(seed.now_ms - 2 * DAY, triaged=9, model_cost_micro=9_000)
    body = await preview(signed_in)
    assert body["recorded"] == {
        "runs": 1,
        "triaged": 4,
        "cost_usd": "0.002500",
        "cost_known": True,
    }


async def test_preview_recorded_cost_unknown_with_an_unpriced_call(
    signed_in: AsyncClient, seed: Seed
) -> None:
    old = await seed.run(seed.now_ms - 2 * DAY, triaged=1)
    await seed.call(seed.now_ms - 2 * DAY, old, "unpriced")
    assert (await preview(signed_in))["recorded"]["cost_known"] is True
    run = await seed.run(seed.now_ms - H, triaged=1)
    await seed.call(seed.now_ms - H, run, "unpriced")
    assert (await preview(signed_in))["recorded"]["cost_known"] is False


async def test_preview_counts_escalations_returns_and_observations(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    issue = await seed.issue(nas, app, "ERROR one", level=40)
    await created(seed, issue, seed.now_ms - 3 * H, "escalated")
    await created(seed, issue, seed.now_ms - 2 * H, "returned")
    await created(seed, issue, seed.now_ms - H, "resolved")
    gone = await seed.observation(nas, None, "unreachable", hard_rule=True)
    await created(seed, gone, seed.now_ms - H)
    balanced = (await preview(signed_in))["presets"]["balanced"]
    assert balanced["groups"] == 3
    # The issue's two sendings fall in different passes; the source's is a request of its own.
    assert balanced["requests"] == 3


async def test_preview_ignores_older_and_learning_and_ignored(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    quiet = await seed.stream(nas, "quiet", pin="ignore")
    old = await seed.issue(nas, app, "ERROR old", level=40)
    await created(seed, old, seed.now_ms - 2 * DAY)
    learned = await seed.issue(nas, app, "ERROR learned", level=40, during_learning=True)
    await created(seed, learned, seed.now_ms - H)
    pinned = await seed.issue(nas, app, "ERROR pinned", level=40, pin="ignore")
    await created(seed, pinned, seed.now_ms - H)
    muted_stream = await seed.issue(nas, quiet, "ERROR quiet", level=40)
    await created(seed, muted_stream, seed.now_ms - H)
    silent = await seed.observation(nas, app, "silent")
    await created(seed, silent, seed.now_ms - H)
    # Its own pin beats its stream's.
    kept = await seed.issue(nas, quiet, "ERROR kept", level=40, pin="alert")
    await created(seed, kept, seed.now_ms - H)
    body = await preview(signed_in)
    assert body["presets"]["balanced"]["groups"] == 1


async def test_preview_leaves_out_what_is_muted_now(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    for title, until in (
        ("ERROR muted", seed.now_ms + H),
        ("ERROR forever", 2**63 - 1),
        ("ERROR was muted", seed.now_ms - MIN),
    ):
        issue = await seed.issue(nas, app, title, level=40, muted_until_ms=until)
        await created(seed, issue, seed.now_ms - H)
    assert (await preview(signed_in))["presets"]["balanced"]["groups"] == 1


async def test_preview_first_sightings(signed_in: AsyncClient, seed: Seed) -> None:
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    young = await seed.stream(nas, "young", first_seen_ms=seed.now_ms - H)
    learning = await seed.source("learning", learning_until_ms=seed.now_ms + DAY)
    learner = await seed.stream(learning, "app")

    async def pattern(stream_id: int, fingerprint: str, level: int | None, at_ms: int) -> None:
        await seed.insert(
            schema.patterns,
            stream_id=stream_id,
            fingerprint=fingerprint,
            level=level,
            count=1,
            first_seen_ms=at_ms,
            last_seen_ms=at_ms,
        )

    await pattern(app, "a" * 32, 20, seed.now_ms - H)
    await pattern(app, "b" * 32, None, seed.now_ms - H)
    await pattern(app, "c" * 32, 20, seed.now_ms - 2 * DAY)
    await pattern(app, "overflow", 20, seed.now_ms - H)
    await pattern(young, "d" * 32, 20, seed.now_ms - 30 * MIN)
    await pattern(learner, "e" * 32, 20, seed.now_ms - H)
    body = await preview(signed_in)
    assert body["presets"]["thorough"]["groups"] == 1
    assert body["presets"]["balanced"]["groups"] == 0


async def test_preview_uses_the_stored_sample_sizes(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    await configure(engine, preset="anthropic")
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    issue = await seed.issue(nas, app, "ERROR big", level=40)
    await created(seed, issue, seed.now_ms - H)
    small = (await preview(signed_in))["presets"]["thorough"]["cost_usd"]
    await sample(seed, issue, "x" * 4_000)
    large = (await preview(signed_in))["presets"]["thorough"]["cost_usd"]
    assert float(large) > float(small)


async def test_preview_cuts_each_sample_at_the_request_cap(
    signed_in: AsyncClient, engine: AsyncEngine, seed: Seed
) -> None:
    await configure(engine, preset="anthropic")
    nas = await seed.source()
    app = await seed.stream(nas, "app")
    capped = await seed.issue(nas, app, "ERROR capped", level=40)
    await created(seed, capped, seed.now_ms - H)
    await sample(seed, capped, "x" * 10_000)
    body = await preview(signed_in)
    anthropic = PRESETS["anthropic"]
    price = anthropic.prices[anthropic.triage_model or ""]
    values = VOLUME_PRESETS["balanced"]
    tokens_in = ceil((400 + int(values["triage_samples"]) * 2_048) / 4)
    fixed = ceil(len(FIXED.encode()) / 4)
    expected = cost_micro(Usage(tokens_in, 120, fixed, 0), price)[0]
    assert body["presets"]["balanced"]["cost_usd"] == usd_text(expected)
