"""The numbers that stand for addresses and hostnames, kept in the database and the same in every
request, and what a Strict request carries."""

import asyncio
import json

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from fakes.anthropic import FakeAnthropic
from fakes.server import Verdicts
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.pipeline.redact import Redactor
from panoptes.store import placeholders as store
from panoptes.triage.privacy import TooManyPlaceholders, prepare_placeholders
from panoptes.triage.request import Sample, StreamRef, TriageGroup, build_request

T = 1_800_000_000_000
LINES = [
    "Connection to 192.0.2.10 refused by nas.example.org (ops@example.org)",
    "peer aa:bb:cc:dd:ee:ff at [2001:db8::1]:8080 http://queue.example.lan/x password=hunter2",
]


async def stored(engine: AsyncEngine) -> dict[tuple[str, str], int]:
    p = schema.placeholders.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(p.kind, p.value, p.number))
        return {(kind, value): number for kind, value, number in rows}


async def test_same_value_same_placeholder_across_requests(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        first = await prepare_placeholders(conn, ["from 192.0.2.10 to 192.0.2.11"], now_ms=T)
    async with engine.begin() as conn:
        second = await prepare_placeholders(
            conn, ["192.0.2.11 then 192.0.2.12 and 192.0.2.10"], now_ms=T
        )
    assert first.hide("192.0.2.10 192.0.2.11") == "ip-1 ip-2"
    assert second.hide("192.0.2.10 192.0.2.11 192.0.2.12") == "ip-1 ip-2 ip-3"
    assert await stored(engine) == {
        ("ip", "192.0.2.10"): 1,
        ("ip", "192.0.2.11"): 2,
        ("ip", "192.0.2.12"): 3,
    }


async def test_each_kind_is_numbered_from_one(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(conn, ["\n".join(LINES)], now_ms=T)
    hidden = placeholders.hide(LINES[0])
    assert hidden == "Connection to ip-1 refused by host-1 (email-1)"
    assert placeholders.hide(LINES[1]).startswith("peer mac-1 at [ip-2]:8080 http://host-2/x")


async def test_reveal_maps_back_only_known_tokens(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await prepare_placeholders(conn, ["nas.example.org", "db.example.org"], now_ms=T)
    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(conn, ["nas.example.org"], now_ms=T)
    placeholders.hide("nas.example.org")
    revealed = placeholders.reveal("host-1 is down; host-99 too")
    assert revealed == "nas.example.org is down; host-99 too"
    # host-2 exists in the database, but this request never handed it out.
    assert placeholders.reveal("host-2") == "host-2"


async def test_the_numbers_survive_a_value_seen_again_and_new_ones_continue(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        await store.assign_placeholders(conn, [("host", "a.example.org")], now_ms=T)
    async with engine.begin() as conn:
        assigned = await store.assign_placeholders(
            conn,
            [("host", "a.example.org"), ("host", "b.example.org"), ("ip", "192.0.2.1")],
            now_ms=T,
        )
    assert assigned == {
        ("host", "a.example.org"): 1,
        ("host", "b.example.org"): 2,
        ("ip", "192.0.2.1"): 1,
    }
    async with engine.connect() as conn:
        assert await store.load_placeholders(
            conn, [("host", "b.example.org"), ("host", "none.example.org")]
        ) == {("host", "b.example.org"): 2}


async def test_concurrent_requests_agree_on_the_numbers(engine: AsyncEngine) -> None:
    async def assign(values: list[tuple[str, str]]) -> dict[tuple[str, str], int]:
        async with engine.begin() as conn:
            return await store.assign_placeholders(conn, values, now_ms=T)

    wanted = [[("ip", f"192.0.2.{n}") for n in range(1, 40)] for _ in range(4)]
    results = await asyncio.gather(*(assign(values) for values in wanted))
    assert all(result == results[0] for result in results)
    assert sorted(results[0].values()) == list(range(1, 40))
    assert len(await stored(engine)) == 39


async def test_a_number_taken_meanwhile_is_skipped(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with engine.begin() as conn:
        await store.assign_placeholders(conn, [("ip", "192.0.2.1")], now_ms=T)
    real = store._highest
    reads = 0

    async def stale(conn: AsyncConnection) -> dict[str, int]:
        # What a request that read the maximum before another one wrote would have seen.
        nonlocal reads
        reads += 1
        return {"ip": 0} if reads == 1 else await real(conn)

    monkeypatch.setattr(store, "_highest", stale)
    async with engine.begin() as conn:
        assigned = await store.assign_placeholders(conn, [("ip", "192.0.2.2")], now_ms=T)
    assert assigned == {("ip", "192.0.2.2"): 2}
    assert reads == 2


async def test_too_many_placeholders_fails_closed(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_PLACEHOLDERS", 3)
    async with engine.begin() as conn:
        await store.assign_placeholders(
            conn, [("ip", f"192.0.2.{n}") for n in range(1, 4)], now_ms=T
        )
    async with engine.begin() as conn:
        # What exists is still served at the limit; only a new value is refused.
        again = await prepare_placeholders(conn, ["192.0.2.1 192.0.2.3"], now_ms=T)
        assert again.hide("192.0.2.3") == "ip-3"
        with pytest.raises(TooManyPlaceholders):
            await prepare_placeholders(conn, ["192.0.2.3 192.0.2.4"], now_ms=T)
    assert len(await stored(engine)) == 3


async def test_the_limit_counts_every_kind(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_PLACEHOLDERS", 2)
    async with engine.begin() as conn:
        await store.assign_placeholders(
            conn, [("ip", "192.0.2.1"), ("host", "a.example.org")], now_ms=T
        )
        with pytest.raises(TooManyPlaceholders):
            await store.assign_placeholders(conn, [("mac", "aa:bb:cc:dd:ee:ff")], now_ms=T)


async def test_nothing_to_hide_writes_nothing(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(
            conn, ["plain text", "Connection to <ip>"], now_ms=T
        )
    assert placeholders.hide("plain text") == "plain text"
    assert await stored(engine) == {}


async def test_mapping_never_leaves_the_database(
    engine: AsyncEngine, fake_anthropic: FakeAnthropic
) -> None:
    redactor = Redactor()
    group = TriageGroup(
        issue_id=4,
        kind="log",
        title="Connection to <ip> refused",
        level="error",
        count=3,
        first_seen_ms=1_700_000_000_000,
        last_seen_ms=1_700_000_060_000,
        rate_vs_baseline=None,
        reason="new",
        samples=[Sample(1_700_000_001_000, line, context=[LINES[0]]) for line in LINES],
        changes=[],
    )
    stream = StreamRef(source="docker-host", stream="web", image="registry.example.org/web:1.4")

    def strings() -> list[str]:
        seen: list[str] = []

        def collect(text: str) -> str:
            seen.append(text)
            return text

        build_request(
            stream, [group], about="", model="m", timeout_s=5.0, redactor=redactor, hide=collect
        )
        return seen

    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(conn, strings(), now_ms=T)
    built = build_request(
        stream,
        [group],
        about="",
        model="claude-haiku-5-5",
        timeout_s=5.0,
        redactor=redactor,
        hide=placeholders.hide,
    )
    tokens = {value: token for token, (_, value) in placeholders.used.items()}
    assert len(tokens) == 7
    nas, address, owner, mac = (
        tokens[value]
        for value in ("nas.example.org", "192.0.2.10", "ops@example.org", "aa:bb:cc:dd:ee:ff")
    )
    fake_anthropic.script(
        Verdicts(
            [
                {
                    "group": "g1",
                    "severity": "alert",
                    "summary": f"{address} refused by {nas}.",
                    "cause": f"{owner} owns it.",
                    "next_step": f"Check {mac}.",
                }
            ]
        )
    )
    provider = AnthropicProvider(base_url=fake_anthropic.base_url, key="hunter2-provider-key")
    try:
        reply = await provider.complete(built.request)
    finally:
        await provider.aclose()

    [sent] = fake_anthropic.requests
    body = json.dumps(sent.json)
    for original in (
        "192.0.2.10",
        "nas.example.org",
        "ops@example.org",
        "aa:bb:cc:dd:ee:ff",
        "2001:db8::1",
        "queue.example.lan",
        "registry.example.org",
        "hunter2",
    ):
        assert original not in body
    for token in tokens.values():
        assert token in body
    # Only the tokens go to the model; the values come back from the mapping here.
    verdict = json.loads(reply.text)["verdicts"][0]
    assert placeholders.reveal(verdict["summary"]) == "192.0.2.10 refused by nas.example.org."
    assert placeholders.reveal(verdict["cause"]) == "ops@example.org owns it."
    assert placeholders.reveal(verdict["next_step"]) == "Check aa:bb:cc:dd:ee:ff."
    assert (await stored(engine))[("mac", "aa:bb:cc:dd:ee:ff")] == 1


async def test_names_are_numbered_as_hosts_whatever_their_shape(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        placeholders = await prepare_placeholders(
            conn, ["from nas.example.org"], names=["NAS"], now_ms=T
        )
    assert placeholders.hide_name("nas") == placeholders.hide_name("NAS")
    assert placeholders.hide_name("nas").startswith("host-")
    assert placeholders.hide("from nas.example.org") != placeholders.hide_name("nas")


async def test_hiding_stamps_last_used(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await prepare_placeholders(conn, ["192.0.2.1 and 192.0.2.2"], now_ms=T)
    async with engine.begin() as conn:
        await prepare_placeholders(conn, ["192.0.2.2 and nas.example.org"], now_ms=T + 1_000)
    p = schema.placeholders.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(p.value, p.last_used_ms))
        assert {value: stamp for value, stamp in rows} == {
            "192.0.2.1": T,
            "192.0.2.2": T + 1_000,
            "nas.example.org": T + 1_000,
        }
    # In the caller's transaction, so a request that is not built leaves no stamp.
    with pytest.raises(RuntimeError):
        async with engine.begin() as conn:
            await prepare_placeholders(conn, ["192.0.2.1"], now_ms=T + 2_000)
            raise RuntimeError
    async with engine.connect() as conn:
        stamp = await conn.execute(sa.select(p.last_used_ms).where(p.value == "192.0.2.1"))
        assert stamp.scalar_one() == T
