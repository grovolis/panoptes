"""`read_logs` over a fake Docker host, through the SDK's own client: what it reads, how it folds
and cuts lines, how it shares the logs view's slots, what it hides and what it records."""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.mcp_client import connect
from panoptes.api.app import create_app
from panoptes.auth.grants import Privacy, Scope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.mcp.present import ERROR_BYTES, LOGS_BYTES, size_of
from panoptes.mcp.tools.logs import LINE_BYTES, _cut
from panoptes.sources.base import SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.store.grants import create_token_grant
from panoptes.store.model import set_model_settings
from panoptes.store.secrets import put_secret
from seed import DAY, MIN, Seed

CONTAINER = "c0ffee" + "0" * 58
MS = 1_000_000
HOST = "zqhost"
STREAM = "zqstream"
ADDRESS = "192.0.2.77"
HELD = "zqheldsecret0123456789abcdef"
PROSE = "zqprose"
TEXT = f"{PROSE} on {HOST}/{STREAM} at {ADDRESS} said {HELD}"
# Letters no hexadecimal holds, so that no two words are taken for the same pattern.
LETTERS = "ghijklmnopqrstuvwxyz"


def word(n: int) -> str:
    return LETTERS[n // len(LETTERS) % len(LETTERS)] + LETTERS[n % len(LETTERS)]


@dataclass
class Hub:
    app: FastAPI
    fake: FakeDocker
    engine: AsyncEngine
    clock: Clock
    box: SecretBox
    source_id: int
    stream_id: int

    def log(self, ms_ago: float, text: str, *, stderr: bool = False) -> int:
        ts_ns = (self.clock.now_ms - int(ms_ago)) * MS
        self.fake.containers[CONTAINER].lines.append((ts_ns, stderr, text.encode()))
        return ts_ns

    async def token(self, *scopes: Scope, privacy: Privacy = "standard") -> str:
        async with self.engine.begin() as conn:
            _, token = await create_token_grant(
                conn,
                name="Laptop agent",
                scopes=frozenset({Scope.READ, *scopes}),
                privacy=privacy,
                audience="lan",
                expires_ms=self.clock.now_ms + 30 * DAY,
                now_ms=self.clock.now_ms,
            )
        return token

    async def call(self, token: str, **arguments: Any) -> CallToolResult:
        async with connect(self.app, token) as client:
            try:
                return await client.call_tool("read_logs", {"stream": self.stream_id, **arguments})
            except MCPError as error:
                refused = error
        raise refused

    async def read(self, token: str, **arguments: Any) -> tuple[dict[str, Any], str]:
        result = await self.call(token, **arguments)
        structured, summary = parts(result)
        assert size_of(structured, summary) <= (ERROR_BYTES if result.is_error else LOGS_BYTES)
        assert len(summary) < 300
        return structured, summary


def parts(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    return result.structured_content, text.text


def texts(structured: dict[str, Any]) -> list[str]:
    return [line["untrusted"]["text"] for line in structured["lines"]]


async def make_hub(
    settings: Settings, engine: AsyncEngine, clock: Clock, box: SecretBox, host: str, stream: str
) -> AsyncIterator[Hub]:
    fake = FakeDocker()
    fake.add(FakeContainer(id=CONTAINER, name=stream))
    seed = Seed(engine, clock.now_ms)
    source_id = await seed.source(host)
    stream_id = await seed.stream(source_id, stream, container_id=CONTAINER)
    source = DockerSource(client_for(fake))
    app = create_app(settings, engine, box=box, clock=clock, sources={source_id: source})
    async with app.state.mcp.lifespan():
        yield Hub(app, fake, engine, clock, box, source_id, stream_id)
    await source.aclose()


@pytest.fixture
async def hub(
    settings: Settings, engine: AsyncEngine, clock: Clock, box: SecretBox
) -> AsyncIterator[Hub]:
    async for made in make_hub(settings, engine, clock, box, "nas", "app"):
        yield made


async def test_read_logs_is_shown_and_answered_only_with_the_logs_scope(hub: Hub) -> None:
    hub.log(MIN, "started")
    reading = await hub.token()
    async with connect(hub.app, reading) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
    assert "read_logs" not in names
    structured, _ = await hub.read(reading)
    assert structured["code"] == "scope"
    logs = await hub.token(Scope.LOGS)
    async with connect(hub.app, logs) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
    assert "read_logs" in names
    structured, summary = await hub.read(logs)
    assert texts(structured) == ["started"]
    assert structured["stream_id"] == hub.stream_id and structured["host_id"] == hub.source_id
    assert summary == "1 line of 1 matching line, repeats folded."


async def test_twenty_lines_by_default_newest_first_and_a_hundred_at_most(hub: Hub) -> None:
    for n in range(130):
        hub.log(10 * MIN - n * 1000, f"step {word(n)} done")
    token = await hub.token(Scope.LOGS)
    structured, summary = await hub.read(token)
    assert texts(structured) == [f"step {word(n)} done" for n in range(129, 109, -1)]
    assert structured["omitted"] == 110 and structured["matched"] == 130
    assert summary == "20 lines of 130 matching lines, repeats folded, 110 more patterns."
    structured, _ = await hub.read(token, limit=100)
    assert len(structured["lines"]) + structured["omitted"] == 130
    assert len(structured["lines"]) > 20
    for limit in (0, 101, "5"):
        refused, summary = await hub.read(token, limit=limit)
        assert refused["code"] == "invalid" and "limit" in summary


async def test_repeated_lines_are_folded_by_pattern_with_counts(hub: Hub) -> None:
    first = hub.log(9 * MIN, "GET /health 200 in 12 ms")
    for n in range(1, 4):
        hub.log(9 * MIN - n * 1000, f"GET /health 200 in {12 + n} ms")
    hub.log(8 * MIN, "disk full on /data", stderr=True)
    newest = hub.log(7 * MIN, "GET /health 200 in 99 ms")
    structured, _ = await hub.read(await hub.token(Scope.LOGS))
    health, disk = structured["lines"]
    assert health["untrusted"]["text"] == "GET /health 200 in 99 ms"
    assert (health["count"], health["first_ms"], health["last_ms"]) == (
        5,
        first // MS,
        newest // MS,
    )
    assert health["became"] == "new"
    assert disk["count"] == 1 and disk["stderr"] is True
    assert structured["matched"] == 6


async def test_a_line_is_cut_at_one_kib_only_once_redacted_whole(hub: Hub) -> None:
    async with hub.engine.begin() as conn:
        await put_secret(conn, hub.box, "channel:1", HELD, hub.clock.now_ms)
    # The secret runs across the cut, so cutting first would leave a part of it no rule knows.
    hub.log(MIN, "w " * 505 + HELD + " and more " * 50)
    structured, _ = await hub.read(await hub.token(Scope.LOGS))
    (line,) = structured["lines"]
    text = line["untrusted"]["text"]
    assert line["truncated"] is True
    assert len(text.encode()) <= 1024
    assert not any(HELD[:n] in text for n in range(6, len(HELD) + 1))


async def test_long_lines_in_number_stay_within_the_budget(hub: Hub) -> None:
    for n in range(200):
        hub.log(10 * MIN - n * 100, f"{word(n)} " + "lorem ipsum " * 1_365)
    structured, summary = await hub.read(await hub.token(Scope.LOGS), limit=100)
    assert structured["lines"]
    # Cut once cleaned, since a cut can leave an end that redaction reads anew.
    assert all(len(text.encode()) <= 1024 for text in texts(structured))
    assert all(line["truncated"] for line in structured["lines"])
    assert len(structured["lines"]) + structured["omitted"] == 200
    assert size_of(structured, summary) <= LOGS_BYTES


@pytest.mark.parametrize("holders", [("web", "web"), ("mcp", "web")])
async def test_a_third_read_at_once_is_busy_whoever_asks(
    hub: Hub, account: Owner, monkeypatch: pytest.MonkeyPatch, holders: tuple[str, str]
) -> None:
    monkeypatch.setattr("panoptes.api.logs.SLOT_WAIT_S", 0.05)
    hub.log(MIN, "slow line")
    hub.fake.slow = 0.5
    token = await hub.token(Scope.LOGS)
    transport = ASGITransport(app=hub.app)
    async with AsyncClient(transport=transport, base_url="http://test") as web:
        assert (await sign_in(web, account)).status_code == 200

        async def web_read() -> int:
            return (await web.get(f"/api/streams/{hub.stream_id}/logs")).status_code

        async def mcp_read() -> bool:
            return (await hub.call(token)).is_error

        held = [asyncio.create_task(web_read() if h == "web" else mcp_read()) for h in holders]
        for _ in range(200):
            if hub.app.state.log_reads.locked():
                break
            await asyncio.sleep(0.01)
        assert hub.app.state.log_reads.locked()
        structured, summary = await hub.read(token)
        assert structured["code"] == "busy"
        assert summary == "Too many log reads at once. Try again in a moment."
        assert (await web.get(f"/api/streams/{hub.stream_id}/logs")).status_code == 503
        hub.fake.slow = 0
        done = await asyncio.gather(*held)
    assert done == [200 if h == "web" else False for h in holders]


async def test_processing_stops_at_its_time_and_says_older_lines_went(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(50):
        hub.log(10 * MIN - n * 1000, f"step {word(n)} done")
    monkeypatch.setattr("panoptes.mcp.tools.logs.PROCESS_CPU_S", -1.0)
    structured, summary = await hub.read(await hub.token(Scope.LOGS))
    assert structured["spent"] is True
    assert structured["lines"] == []
    assert "Older lines were left out" in summary


async def test_since_reads_from_then_and_at_most_seven_days_back(hub: Hub) -> None:
    hub.log(8 * DAY, "too old")
    hub.log(6 * DAY, "six days ago")
    hub.log(30 * MIN, "half an hour ago")
    hub.log(MIN, "a minute ago")
    token = await hub.token(Scope.LOGS)
    structured, _ = await hub.read(token)
    assert texts(structured) == ["a minute ago"]
    structured, _ = await hub.read(token, since=0)
    assert texts(structured) == ["a minute ago", "half an hour ago", "six days ago"]
    assert structured["from_ms"] == hub.clock.now_ms - 7 * DAY


async def test_grep_finds_only_what_it_is_shown(hub: Hub) -> None:
    secret = "hunter2-" + "very-secret"
    hub.log(3 * MIN, f'login failed password="{secret}" user=alice')
    hub.log(2 * MIN, "hunter gatherer")
    token = await hub.token(Scope.LOGS)
    structured, _ = await hub.read(token, grep="hunter2")
    assert structured["lines"] == [] and structured["matched"] == 0
    structured, _ = await hub.read(token, grep="HUNTER")
    assert texts(structured) == ["hunter gatherer"]


async def test_under_strict_grep_finds_an_alias_and_never_the_name(hub: Hub) -> None:
    hub.log(MIN, "backup of nas finished")
    token = await hub.token(Scope.LOGS, privacy="strict")
    structured, _ = await hub.read(token)
    (shown,) = texts(structured)
    assert "nas" not in shown.split()
    alias = shown.split()[2]
    assert alias.startswith("host-")
    assert (await hub.read(token, grep="nas"))[0]["lines"] == []
    assert texts((await hub.read(token, grep=alias))[0]) == [shown]


class Unreachable:
    async def read_logs(self, *_args: Any, **_kwargs: Any) -> Any:
        raise SourceUnreachable(f"no route to {ADDRESS} with {HELD}")


async def test_refusals_say_nothing_a_source_said(hub: Hub) -> None:
    token = await hub.token(Scope.LOGS)
    async with connect(hub.app, token) as client:
        missing = await client.call_tool("read_logs", {"stream": 999})
    structured, summary = parts(missing)
    assert structured["code"] == "not_found" and summary == "There is no stream 999."
    hub.app.state.sources[hub.source_id] = Unreachable()
    structured, summary = await hub.read(token)
    assert structured["code"] == "busy"
    assert summary == "The stream's source could not be reached. Try again later."
    assert ADDRESS not in json.dumps(structured) and HELD not in json.dumps(structured)


async def test_every_read_is_recorded_with_its_stream(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub.log(MIN, "started")
    logs = await hub.token(Scope.LOGS)
    await hub.read(logs)
    await hub.read(await hub.token())
    await hub.read(logs, limit=0)
    monkeypatch.setattr("panoptes.api.logs.SLOT_WAIT_S", 0.01)
    slots = hub.app.state.log_reads
    for _ in range(2):
        await slots.acquire()
    await hub.read(logs)
    for _ in range(2):
        slots.release()
    async with hub.engine.connect() as conn:
        rows = list(await conn.execute(sa.select(schema.mcp_audit).order_by(schema.mcp_audit.c.id)))
    target = f"stream:{hub.stream_id}"
    assert [(r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        ("read_logs", target, "ok", None),
        ("read_logs", None, "refused", "scope"),
        ("read_logs", None, "invalid", "invalid"),
        ("read_logs", target, "refused", "busy"),
    ]
    assert all(r.result_bytes > 0 for r in rows)


def outside_untrusted(value: Any) -> str:
    def without(item: Any) -> Any:
        if isinstance(item, dict):
            return {k: without(v) for k, v in item.items() if k != "untrusted"}
        if isinstance(item, list):
            return [without(v) for v in item]
        return item

    return json.dumps(without(value))


@pytest.mark.parametrize("level", ["standard", "strict-grant", "strict-hub"])
async def test_no_sentinel_leaves_untrusted_and_strict_hides_every_name(
    settings: Settings, engine: AsyncEngine, clock: Clock, box: SecretBox, level: str
) -> None:
    async for hub in make_hub(settings, engine, clock, box, HOST, STREAM):
        async with engine.begin() as conn:
            await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
            if level == "strict-hub":
                await set_model_settings(conn, {"privacy": "strict"}, box=box)
        hub.log(2 * MIN, TEXT)
        hub.log(MIN, f"worker crashed: {TEXT}\n  at {HOST}.{STREAM}({ADDRESS})", stderr=True)
        privacy: Privacy = "strict" if level == "strict-grant" else "standard"
        structured, summary = await hub.read(await hub.token(Scope.LOGS, privacy=privacy))
        whole = json.dumps(structured) + summary
        assert len(structured["lines"]) == 2
        assert HELD not in whole
        for sentinel in (HOST, STREAM, ADDRESS, PROSE):
            assert sentinel not in outside_untrusted(structured)
            assert sentinel not in summary
        if level == "standard":
            assert PROSE in whole and HOST in whole
        else:
            assert PROSE in whole
            for name in (HOST, STREAM, ADDRESS):
                assert name not in whole


def test_a_cut_line_stays_within_its_bytes_though_cleaning_it_again_adds_to_it() -> None:
    # As redaction may read the end a cut leaves as something to redact, longer than it was.
    def clean(text: str) -> str:
        return text.replace("q…", "[redacted]…")

    text = _cut("q" * 4_000, clean)
    assert len(clean(text).encode()) <= LINE_BYTES
    assert _cut("short", clean) == "short"
