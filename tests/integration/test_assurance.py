"""What "Nothing needs you" rests on: whether the hosts are read, what is found is judged, and a
message would reach the owner."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.store.assurance import Assurance, read_assurance
from seed import DAY, MIN, H, Seed

TIMEOUT = "The channel did not answer in time."


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def read(
    seed: Seed, model: str = "on", reason: str | None = None, preset: str | None = "anthropic"
) -> Assurance:
    async with seed.engine.connect() as conn:
        return await read_assurance(
            conn,
            now_ms=seed.now_ms,
            interval_seconds=300,
            model_state=model,
            model_reason=reason,
            preset=preset,
        )


async def channel(seed: Seed, name: str = "Email", **values: Any) -> int:
    row: dict[str, Any] = {
        "kind": "email",
        "alerts": True,
        "digest": True,
        "notices": True,
        "created_ms": 1,
    }
    return await seed.insert(schema.channels, name=name, **(row | values))


async def sending(seed: Seed, channel_id: int, status: str, ago: int, **values: Any) -> None:
    at = seed.now_ms - ago
    told = await seed.notification("alert", at)
    row: dict[str, Any] = {"channel_id": channel_id, "attempts": 1, "last_attempt_ms": at}
    if status == "sent":
        row["sent_ms"] = at
    await seed.delivery(told, status, **(row | values))


# --- watching ----------------------------------------------------------------------------------


async def test_every_host_read_is_working_as_of_the_one_read_longest_ago(seed: Seed) -> None:
    await seed.source("a", last_ok_ms=seed.now_ms - MIN)
    await seed.source("b", last_ok_ms=seed.now_ms - 3 * MIN)
    await seed.source("off", enabled=False, last_ok_ms=1)
    found = (await read(seed)).watching
    assert (found.state, found.why) == ("ok", None)
    assert found.read_ms == seed.now_ms - 3 * MIN
    assert [(h.name, h.why) for h in found.hosts] == [("a", None), ("b", None)]


async def test_a_host_not_read_yet_is_neither_read_nor_in_trouble(seed: Seed) -> None:
    await seed.source("a")
    await seed.source("fresh", first_read_ms=None, last_ok_ms=None)
    found = (await read(seed)).watching
    assert found.state == "ok" and found.read_ms == seed.now_ms - MIN
    assert [(h.name, h.why) for h in found.hosts] == [("a", None), ("fresh", "new")]


async def test_an_agents_hello_at_pairing_reads_nothing(seed: Seed) -> None:
    # It marks the host as reached between two passes, with no checks read.
    await seed.run(seed.now_ms - 4 * MIN)
    await seed.source("again", last_ok_ms=seed.now_ms - MIN, last_checked_ms=seed.now_ms - DAY)
    await seed.source("fresh", last_ok_ms=seed.now_ms - MIN, first_read_ms=None)
    found = (await read(seed)).watching
    assert found.state == "ok"
    assert [(h.why, h.read_ms) for h in found.hosts] == [
        (None, seed.now_ms - MIN),
        ("new", None),
    ]


@pytest.mark.parametrize(
    ("values", "why"),
    [
        ({"unreachable_since_ms": 5}, "host"),
        # Read in the last pass but one is within reason; longer ago, reads have stopped.
        ({"last_ok_ms": -11 * MIN}, "late"),
        ({"last_ok_ms": -MIN, "last_checked_ms": -9 * MIN}, "checks"),
        ({"last_ok_ms": -MIN, "last_checked_ms": -MIN}, None),
        ({"last_ok_ms": -9 * MIN, "last_checked_ms": -9 * MIN}, None),
        # Never known, as after the upgrade that began to keep it.
        ({"last_ok_ms": -MIN, "last_checked_ms": None}, None),
    ],
)
async def test_a_host_that_is_not_read_is_trouble(
    seed: Seed, values: dict[str, Any], why: str | None
) -> None:
    times = {k: v if v is None or v > 0 else seed.now_ms + v for k, v in values.items()}
    await seed.source("a", **times)
    await seed.source("b")
    await seed.run(seed.now_ms - MIN)
    found = (await read(seed)).watching
    assert (found.state, found.why) == ("ok" if why is None else "trouble", why)
    assert found.hosts[0].why == why and found.hosts[1].why is None


async def test_a_service_that_cannot_be_read_is_trouble_and_an_ignored_one_only_counted(
    seed: Seed,
) -> None:
    source = await seed.source("a")
    out = await seed.source("out", unreachable_since_ms=5)
    await seed.stream(source, "bad", last_error="No answer.")
    await seed.stream(source, "ignored", ignored=True, last_error="No answer.")
    await seed.stream(source, "gone", gone=True, last_error="No answer.")
    # Its host says it.
    await seed.stream(out, "within", last_error="No answer.")
    found = (await read(seed)).watching
    assert (found.state, found.why) == ("trouble", "host")
    assert [(s.name, s.source) for s in found.services] == [("bad", "a")]
    assert (found.services_unread, found.ignored) == (1, 1)
    await seed.update(schema.sources, out, enabled=False)
    assert (await read(seed)).watching.why == "service"


# --- judging -----------------------------------------------------------------------------------


async def waiting(seed: Seed, count: int, ago: int = MIN) -> None:
    source = await seed.source("w")
    stream = await seed.stream(source, "app")
    for n in range(count):
        await seed.issue(
            source,
            stream,
            f"ERROR {n}",
            status="new",
            severity=None,
            first_seen_ms=seed.now_ms - ago,
            episode_started_ms=seed.now_ms - ago,
        )


@pytest.mark.parametrize(
    ("model", "reason", "preset", "count", "ago", "expected"),
    [
        ("on", None, "anthropic", 0, 0, ("ok", None)),
        ("on", None, "anthropic", 3, MIN, ("ok", None)),
        ("on", None, "anthropic", 1, 7 * H, ("trouble", "backlog")),
        # One failed request with nothing waiting changes nothing for the owner.
        ("failing", None, "anthropic", 0, 0, ("ok", None)),
        ("failing", None, "anthropic", 1, MIN, ("trouble", "failing")),
        ("off", "capped", "anthropic", 0, 0, ("trouble", "off")),
        ("off", "no_key", "anthropic", 1, 7 * H, ("trouble", "off")),
        ("off", "no_provider", "anthropic", 0, 0, ("trouble", "off")),
        ("off", "no_provider", None, 1, 7 * H, ("chosen", "no_model")),
        ("dry_run", "dry_run", "anthropic", 1, 7 * H, ("chosen", "dry_run")),
    ],
)
async def test_what_is_found_is_judged_unless_the_model_fails_it(
    seed: Seed,
    model: str,
    reason: str | None,
    preset: str | None,
    count: int,
    ago: int,
    expected: tuple[str, str | None],
) -> None:
    await waiting(seed, count, ago)
    found = (await read(seed, model, reason, preset)).judging
    assert (found.state, found.why) == expected
    assert found.waiting == count
    assert found.oldest_ms == (seed.now_ms - ago if count else None)


async def test_the_model_last_answered_at_its_last_call_that_did(seed: Seed) -> None:
    assert (await read(seed)).judging.answered_ms is None
    await seed.call(seed.now_ms - 2 * H, None, "usage")
    late = await seed.call(seed.now_ms - H, None, "usage")
    await seed.update(schema.model_calls, late, outcome="timeout")
    assert (await read(seed)).judging.answered_ms == seed.now_ms - 2 * H


# --- reaching ----------------------------------------------------------------------------------


async def test_without_a_channel_for_alerts_nothing_would_reach_the_owner(seed: Seed) -> None:
    await channel(seed, "Digest only", alerts=False)
    await channel(seed, "Off", enabled=False)
    found = (await read(seed)).reaching
    assert (found.state, found.why, found.channels) == ("chosen", "no_channel", [])


async def test_a_dry_run_sends_nothing(seed: Seed) -> None:
    await channel(seed)
    found = (await read(seed, "dry_run", "dry_run")).reaching
    assert (found.state, found.why) == ("chosen", "dry_run")


async def test_a_channel_nothing_was_sent_to_is_taken_at_its_word(seed: Seed) -> None:
    await channel(seed)
    found = (await read(seed)).reaching
    assert (found.state, found.sent_ms) == ("ok", None)


async def test_the_last_message_sent_is_the_newest_of_every_channel_for_alerts(
    seed: Seed,
) -> None:
    email, phone = await channel(seed), await channel(seed, "Phone", digest=False)
    other = await channel(seed, "Digest only", alerts=False)
    await sending(seed, email, "sent", 2 * H)
    await sending(seed, phone, "sent", H)
    await sending(seed, other, "sent", MIN)
    found = (await read(seed)).reaching
    assert (found.state, found.why, found.sent_ms) == ("ok", None, seed.now_ms - H)


@pytest.mark.parametrize(
    ("status", "attempts", "failing"),
    [
        ("pending", 0, False),
        ("pending", 1, False),
        ("pending", 2, True),
        ("sending", 2, True),
        ("failed", 6, True),
        ("failed", 1, True),
    ],
)
async def test_a_channel_fails_from_the_second_try_and_not_only_when_given_up(
    seed: Seed, status: str, attempts: int, failing: bool
) -> None:
    email = await channel(seed)
    await sending(seed, email, "sent", DAY)
    await sending(seed, email, status, H, attempts=attempts, error=TIMEOUT)
    found = (await read(seed)).reaching
    assert (found.state, found.why) == (("trouble", "failing") if failing else ("ok", None))
    assert found.since_ms == (seed.now_ms - H if failing else None)
    assert found.channels[0].error == (TIMEOUT if failing else None)


async def test_one_channel_of_two_failing_still_reaches_and_is_told(seed: Seed) -> None:
    email, phone = await channel(seed), await channel(seed, "Phone")
    await sending(seed, email, "failed", H, error=TIMEOUT)
    await sending(seed, phone, "sent", H)
    found = (await read(seed)).reaching
    assert (found.state, found.why) == ("ok", "partly")
    assert [(c.name, c.failing_since_ms) for c in found.channels] == [
        ("Email", seed.now_ms - H),
        ("Phone", None),
    ]


async def test_a_channel_works_again_once_a_message_is_sent(seed: Seed) -> None:
    email = await channel(seed)
    await sending(seed, email, "failed", H, error=TIMEOUT)
    await sending(seed, email, "sent", MIN)
    assert (await read(seed)).reaching.state == "ok"


# --- the dashboard -----------------------------------------------------------------------------


async def test_the_dashboard_carries_the_three(
    account: Owner, client: AsyncClient, seed: Seed
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    await seed.source("a")
    r = await client.get("/api/dashboard")
    assert r.status_code == 200, r.text
    found = r.json()["assurance"]
    assert set(found) == {"watching", "judging", "reaching"}
    assert found["watching"]["state"] == "ok"
    assert (found["judging"]["state"], found["judging"]["why"]) == ("chosen", "no_model")
    assert (found["reaching"]["state"], found["reaching"]["why"]) == ("chosen", "no_channel")
