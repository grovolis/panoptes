"""The MCP server at /mcp, reached through the SDK's own client, over a registry of stand-in tools,
since the real tools come later."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.exceptions import MCPError
from mcp.types import INTERNAL_ERROR, INVALID_PARAMS, CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import Message

import panoptes
from accounts import Clock
from fakes.mcp_client import connect
from panoptes.api import grant_gate
from panoptes.api.app import create_app
from panoptes.api.grant_gate import CALLS_PER_MINUTE, MAX_BODY_BYTES
from panoptes.auth.grants import Scope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import mcp_audit
from panoptes.mcp import registry
from panoptes.mcp.models import Doctor, Echo, IssueLine, IssueList, IssueText, Refusal, Result
from panoptes.mcp.present import ERROR_BYTES, LIST_BYTES, size_of
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.mcp.server import LONG_ID, _bounded_reply, build_mcp
from panoptes.store.grants import Grant, create_token_grant
from panoptes.store.secrets import put_secret
from seed import Seed

DAY = 86_400_000
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
JSON_RPC = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


class Calls:
    """What reached the stand-in tools, and with which grant."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, int]] = []

    def tool(self, name: str, *needs: Scope) -> ToolSpec:
        async def handler(call: ToolCall) -> Result:
            self.seen.append((name, call.grant.id))
            return IssueList(issues=[])

        return ToolSpec(
            name=name,
            scope=frozenset(needs),
            description=f"A stand-in that needs {', '.join(needs)}.",
            input_schema={"type": "object", "properties": {}},
            annotations=ToolAnnotations(read_only_hint=True),
            results=(IssueList,),
            budget=LIST_BYTES,
            handler=handler,
        )


@pytest.fixture(autouse=True)
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    calls = Calls()
    tools = (
        calls.tool("peek", Scope.READ),
        calls.tool("tail", Scope.LOGS),
        calls.tool("poke", Scope.ACT),
        calls.tool("judge", Scope.ACT, Scope.LOGS),
    )
    # Before the app is built, so that the hub serves these in place of its own.
    monkeypatch.setattr(registry, "TOOLS", tools)
    return calls


async def make_grant(engine: AsyncEngine, clock: Clock, *scopes: Scope) -> tuple[Grant, str]:
    async with engine.begin() as conn:
        return await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset(scopes),
            privacy="standard",
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )


@pytest.fixture
async def http(mcp_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as client:
        yield client


async def test_without_a_token_the_server_is_not_reached(http: AsyncClient) -> None:
    r = await http.post("/mcp", json=INITIALIZE, headers=JSON_RPC)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_server_names_itself_panoptes_with_its_version(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, mode: Any
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ)
    async with connect(mcp_app, token, mode=mode) as client:
        assert client.server_info is not None
        assert client.server_info.name == "panoptes"
        assert client.server_info.version == panoptes.__version__


@pytest.mark.parametrize(("mode", "revision"), [("auto", "2026-07-28"), ("legacy", "2025-11-25")])
async def test_both_ways_of_opening_reach_the_tools(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, mode: Any, revision: str
) -> None:
    # A current client discovers the server; one written before 2026 opens with initialize.
    _, token = await make_grant(engine, clock, Scope.READ)
    async with connect(mcp_app, token, mode=mode) as client:
        assert client.protocol_version == revision
        assert [tool.name for tool in (await client.list_tools()).tools] == ["peek"]


@pytest.mark.parametrize(
    ("scopes", "shown"),
    [
        ((Scope.READ,), ["peek"]),
        ((Scope.READ, Scope.LOGS), ["peek", "tail"]),
        ((Scope.READ, Scope.ACT), ["peek", "poke"]),
        ((Scope.READ, Scope.LOGS, Scope.ACT), ["peek", "tail", "poke", "judge"]),
    ],
)
async def test_a_grant_is_shown_only_the_tools_its_scopes_allow(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, scopes: tuple[Scope, ...], shown: list[str]
) -> None:
    _, token = await make_grant(engine, clock, *scopes)
    async with connect(mcp_app, token) as client:
        listed = (await client.list_tools()).tools
    assert [tool.name for tool in listed] == shown
    assert all(tool.annotations == ToolAnnotations(read_only_hint=True) for tool in listed)


async def test_two_grants_at_once_each_see_their_own(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    _, reader = await make_grant(engine, clock, Scope.READ)
    _, actor = await make_grant(engine, clock, Scope.READ, Scope.ACT)
    async with connect(mcp_app, reader) as one, connect(mcp_app, actor) as other:
        # In flight together, so that one request's grant cannot be another's.
        listings = await asyncio.gather(
            *[client.list_tools() for _ in range(10) for client in (one, other)]
        )
    names = [[tool.name for tool in listed.tools] for listed in listings]
    assert names == [["peek"], ["peek", "poke"]] * 10


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_tool_within_the_grant_runs_for_that_grant(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, calls: Calls, mode: Any
) -> None:
    grant, token = await make_grant(engine, clock, Scope.READ)
    async with connect(mcp_app, token, mode=mode) as client:
        result = await client.call_tool("peek", {})
    assert not result.is_error
    assert result.content == [TextContent(type="text", text="No issue matches.")]
    assert result.structured_content == {"issues": [], "omitted": 0}
    assert calls.seen == [("peek", grant.id)]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    ("scopes", "tool"),
    [
        ((Scope.READ,), "tail"),
        ((Scope.READ,), "poke"),
        ((Scope.READ, Scope.ACT), "judge"),
        ((Scope.READ, Scope.LOGS), "judge"),
    ],
)
async def test_a_tool_outside_the_grant_is_refused_at_call(
    mcp_app: FastAPI,
    engine: AsyncEngine,
    clock: Clock,
    calls: Calls,
    scopes: tuple[Scope, ...],
    tool: str,
    mode: Any,
) -> None:
    # Called by name without being listed, as a program that guesses would.
    _, token = await make_grant(engine, clock, *scopes)
    async with connect(mcp_app, token, mode=mode) as client:
        result = await client.call_tool(tool, {})
    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["code"] == "scope"
    assert calls.seen == []


async def test_an_unknown_tool_is_a_protocol_error(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ, Scope.LOGS, Scope.ACT)
    async with connect(mcp_app, token) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("nothing", {})
    assert raised.value.error.code == -32602


def test_a_tool_without_a_scope_cannot_be_served(app: FastAPI, calls: Calls) -> None:
    unscoped = calls.tool("loose")
    with pytest.raises(ValueError, match="loose"):
        build_mcp(app.state, tools=(calls.tool("peek", Scope.READ), unscoped))


def test_two_tools_of_one_name_cannot_be_served(app: FastAPI, calls: Calls) -> None:
    with pytest.raises(ValueError, match="peek"):
        build_mcp(app.state, tools=(calls.tool("peek", Scope.READ), calls.tool("peek", Scope.LOGS)))


async def test_before_the_server_runs_a_program_is_told_to_wait(
    app: FastAPI, client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    # Without the lifespan nothing is running, as for a moment while the hub starts or stops.
    _, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    r = await client.post("/mcp", json=INITIALIZE, headers=headers)
    assert r.status_code == 503
    assert r.headers["retry-after"]


async def test_a_body_over_the_cap_is_refused_without_a_traceback(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    # Streamed, with no declared length, so that the gate finds out only while it reads, after
    # the server has begun to read the body too.
    _, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}

    async def body() -> AsyncIterator[bytes]:
        for _ in range(4):
            yield b" " * (MAX_BODY_BYTES // 2)

    with caplog.at_level(logging.DEBUG):
        r = await http.post("/mcp", content=body(), headers=headers)
    assert r.status_code == 413
    assert [record for record in caplog.records if record.exc_info] == []
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("with_web", [False, True])
async def test_a_post_reaches_the_server_and_never_the_web_app(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    web_dir: Path,
    with_web: bool,
) -> None:
    # The web app's fallback answers only GET; a POST meeting it first would be a 405.
    update = {"web_dir": web_dir} if with_web else {}
    app = create_app(settings.model_copy(update=update), engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    async with (
        app.state.mcp.lifespan(),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http,
    ):
        r = await http.post("/mcp", json=INITIALIZE, headers=headers)
        assert r.status_code == 200
        assert r.json()["result"]["serverInfo"]["name"] == "panoptes"
        # The page is still the web app's everywhere else.
        if with_web:
            page = await http.get("/issues/42")
            assert "<title>Panoptes</title>" in page.text
        async with connect(app, token) as client:
            assert [t.name for t in (await client.list_tools()).tools] == ["peek"]


@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_only_a_post_is_served(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, method: str
) -> None:
    # Stateless, there is no session to end, and a GET would open a stream nothing ever writes
    # to or closes, holding a connection for as long as the program likes.
    _, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    r = await asyncio.wait_for(http.request(method, "/mcp", headers=headers), timeout=5)
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


async def test_the_hub_serves_mcp_while_it_runs(engine: AsyncEngine, running_hub: int) -> None:
    # The whole lifespan, over a socket, as the hub runs; the wall clock, as the hub's own.
    _, token = await make_grant(engine, Clock(time.time_ns() // 1_000_000), Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    async with AsyncClient(base_url=f"http://127.0.0.1:{running_hub}") as http:
        r = await http.post("/mcp", json=INITIALIZE, headers=headers)
    assert r.status_code == 200
    assert r.json()["result"]["serverInfo"] == {"name": "panoptes", "version": panoptes.__version__}


SENTINEL = "sentinel-7f3a\x1b[31m"


class Breaks(Mapping[str, Any]):
    """An input schema that cannot be read, so that listing the tools fails."""

    def __getitem__(self, key: str) -> Any:
        raise RuntimeError(SENTINEL)

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError(SENTINEL)

    def __len__(self) -> int:
        raise RuntimeError(SENTINEL)


class Secretive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = ""


@pytest.fixture
def breaking(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(_call: ToolCall) -> Result:
        raise RuntimeError(SENTINEL)

    broken = replace(calls.tool("crash", Scope.READ), handler=handler, arguments=Secretive)
    monkeypatch.setattr(registry, "TOOLS", (*registry.tools(), broken))


@pytest.mark.usefixtures("breaking")
async def test_a_tool_that_fails_tells_the_program_nothing_of_why(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The same sentence in both eras: the handshake era would otherwise carry the exception's own
    # text, which may hold anything the tool was reading.
    app = create_app(settings, engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    codes = []
    async with app.state.mcp.lifespan():
        for mode in ("auto", "legacy"):
            async with connect(app, token, mode=mode) as client:
                with pytest.raises(MCPError) as raised:
                    await client.call_tool("crash", {"secret": SENTINEL})
            assert "sentinel" not in raised.value.message
            assert raised.value.data is None or "sentinel" not in str(raised.value.data)
            codes.append(raised.value.error.code)
    assert codes == [INTERNAL_ERROR, INTERNAL_ERROR]
    logged = [r for r in caplog.records if r.name == "panoptes.mcp.server"]
    assert logged and all(r.levelno == logging.ERROR for r in logged)
    # The failure is logged with its traceback, never with what the program sent.
    assert all("secret" not in r.getMessage() for r in logged)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_listing_that_fails_tells_the_program_nothing_of_why(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    mode: Any,
) -> None:
    broken = replace(calls.tool("crash", Scope.READ), input_schema=Breaks())
    monkeypatch.setattr(registry, "TOOLS", (broken,))
    app = create_app(settings, engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token, mode=mode) as client:
        with pytest.raises(MCPError) as raised:
            await client.list_tools()
    assert raised.value.error.code == INTERNAL_ERROR
    assert "sentinel" not in raised.value.message


async def test_a_body_over_the_cap_is_refused_by_the_server_itself(mcp_app: FastAPI) -> None:
    # Without the gate in front, as a check of its own rather than a trust in what is before it.
    sent: list[Message] = []
    chunks = [b" " * MAX_BODY_BYTES, b" "]

    async def receive() -> Message:
        body = chunks.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(chunks)}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"content-type", b"application/json")],
        "state": {},
    }
    await mcp_app.state.mcp.asgi(scope, receive, send)
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 413


async def test_a_server_that_cannot_start_stops_the_lifespan_and_is_logged(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    @asynccontextmanager
    async def broken(_manager: object) -> AsyncIterator[None]:
        raise OSError("no task group today")
        yield

    monkeypatch.setattr(StreamableHTTPSessionManager, "run", broken)
    with pytest.raises(OSError, match="no task group"):
        async with app.state.mcp.lifespan():
            pass
    logged = [r for r in caplog.records if r.name == "panoptes.mcp.server"]
    assert [r.levelno for r in logged] == [logging.ERROR]
    assert logged[0].exc_info is not None


# What the SDK answers before any tool runs: a body it cannot read, a batch, a method it does not
# know. Left alone it echoes the program's own input back, a method's name in full (tens of KB)
# and pieces of a batch in a validation message, outside every budget the results keep.
FILLER = "Q" * 20_000
ERAS = [
    pytest.param({}, id="no-version"),
    pytest.param({"MCP-Protocol-Version": "2025-11-25"}, id="handshake"),
    pytest.param({"MCP-Protocol-Version": "2026-07-28"}, id="modern"),
]
TRANSPORT_BODIES = [
    pytest.param(
        [{"jsonrpc": "2.0", "id": n, "method": FILLER[:2_000]} for n in range(3)], id="batch"
    ),
    pytest.param(
        {"jsonrpc": "2.0", "id": 1, "method": f"\u202e{FILLER}", "params": {}}, id="unknown-method"
    ),
    pytest.param({"jsonrpc": "2.0", "method": FILLER}, id="unknown-notification"),
    pytest.param({"jsonrpc": "2.0", "id": FILLER, "method": "tools/list"}, id="long-id"),
    pytest.param({"jsonrpc": "2.0", "id": "a\u202eb", "method": "tools/list"}, id="hostile-id"),
    pytest.param({"jsonrpc": "2.0", "id": "a\nb", "method": "tools/list"}, id="line-feed-id"),
    pytest.param({"jsonrpc": "2.0", "id": {"x": FILLER}, "method": "x"}, id="object-id"),
    pytest.param(b'{"jsonrpc": "2.0", "id": 1, "method": "' + FILLER.encode(), id="malformed"),
    pytest.param(FILLER.encode(), id="not-json"),
    pytest.param(b"\xff" * 1_000, id="not-utf8"),
]


async def _post(http: AsyncClient, token: str, body: object, era: Mapping[str, str]) -> Any:
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}", **era}
    if isinstance(body, bytes):
        return await http.post("/mcp", content=body, headers=headers)
    return await http.post("/mcp", json=body, headers=headers)


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("body", TRANSPORT_BODIES)
async def test_a_transport_refusal_carries_no_more_than_an_error_budget(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, body: object, era: Mapping[str, str]
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ)
    r = await _post(http, token, body, era)
    assert len(r.content) <= ERROR_BYTES
    assert "QQQQQQQQ" not in r.text
    if r.content:
        assert r.headers["content-length"] == str(len(r.content))
        reply = r.json()
        assert "error" in reply
        assert "\u202e" not in json.dumps(reply, ensure_ascii=False)


async def test_a_version_the_hub_does_not_speak_is_refused_within_the_budget(
    http: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ)
    era = {"MCP-Protocol-Version": FILLER[:4_000]}
    # A notification, which the modern era checks the version of before anything else; the SDK
    # quotes the version asked for back in full.
    notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    r = await _post(http, token, notification, era)
    assert len(r.content) <= ERROR_BYTES
    assert "QQQQQQQQ" not in r.text
    assert r.json()["error"]["code"] == -32022


@pytest.mark.parametrize("era", ERAS)
async def test_a_short_unknown_method_is_still_named_back(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, era: Mapping[str, str]
) -> None:
    # What fits the budget is left as the SDK wrote it, so that a program can tell what it got
    # wrong; only the excess goes.
    _, token = await make_grant(engine, clock, Scope.READ)
    r = await _post(http, token, {"jsonrpc": "2.0", "id": 7, "method": "nope", "params": {}}, era)
    assert r.json()["id"] == 7
    assert r.json()["error"]["code"] in (-32601, -32602)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_protocol_error_a_tool_raises_says_nothing_of_why(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    mode: Any,
) -> None:
    # A tool refuses by returning a refusal; a protocol error it raises would leave with its own
    # text, outside every budget and every label.
    async def handler(_call: ToolCall) -> Result:
        raise MCPError(INVALID_PARAMS, SENTINEL, data={"echo": SENTINEL})

    raising = replace(calls.tool("raise", Scope.READ), handler=handler)
    monkeypatch.setattr(registry, "TOOLS", (raising,))
    app = create_app(settings, engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token, mode=mode) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("raise", {})
    assert raised.value.error.code == INTERNAL_ERROR
    assert "sentinel" not in raised.value.message
    assert raised.value.data is None


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize(
    "request_id",
    [
        pytest.param("\U0001f600" * 33, id="wide-id"),
        pytest.param(2**53 + 1, id="huge-integer"),
        pytest.param(-(2**53) - 1, id="huge-negative"),
    ],
)
async def test_an_id_is_bounded_in_bytes_and_as_a_number(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, request_id: object, era: Mapping[str, str]
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ)
    r = await _post(http, token, {"jsonrpc": "2.0", "id": request_id, "method": "tools/list"}, era)
    assert r.status_code == 400
    assert r.json()["id"] is None
    assert r.json()["error"]["message"] == LONG_ID


async def test_an_id_given_twice_is_judged_as_the_sdk_reads_it(
    http: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    # Two parsers may keep different copies of a key given twice; the check reads as the SDK does.
    _, token = await make_grant(engine, clock, Scope.READ)
    for body in (
        '{"jsonrpc":"2.0","id":"' + FILLER + '","method":"tools/list","id":1}',
        '{"jsonrpc":"2.0","id":1,"method":"tools/list","id":"' + FILLER + '"}',
    ):
        r = await _post(http, token, body.encode(), {})
        assert len(r.content) <= ERROR_BYTES
        assert "QQQQQQQQ" not in r.text


def test_a_reply_too_long_for_its_id_loses_the_id() -> None:
    # Unreachable from outside while ids are bounded; the last step of the bound all the same.
    reply = {"jsonrpc": "2.0", "id": FILLER, "error": {"code": -32601, "message": "x"}}
    bounded = json.loads(_bounded_reply(json.dumps(reply).encode()))
    assert bounded == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32601, "message": "There is no such method."},
    }


# --- what a tool may answer with, and the record of every call ---------------------------------

HOST = "zqhost"
ADDRESS = "192.0.2.77"
# A secret the hub holds, with a character drawn as nothing inside it, as a log may print it.
HELD = "zqheld​secret0123456789"


class Peek(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    n: StrictInt = 0


class NotTheContract(Result):
    def summary(self) -> str:
        return ""


@pytest.mark.parametrize("result", [NotTheContract, Result, Refusal])
def test_a_tool_answers_only_with_a_result_of_the_contract(calls: Calls, result: Any) -> None:
    with pytest.raises(ValueError, match="peek"):
        replace(calls.tool("peek", Scope.READ), results=(result,))


def test_a_tool_has_a_budget(calls: Calls) -> None:
    with pytest.raises(ValueError, match="budget"):
        replace(calls.tool("peek", Scope.READ), budget=0)


async def audited(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(mcp_audit).order_by(mcp_audit.c.id)))


def serving(monkeypatch: pytest.MonkeyPatch, *tools: ToolSpec) -> None:
    monkeypatch.setattr(registry, "TOOLS", tools)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(
            lambda: CallToolResult(content=[TextContent(type="text", text=SENTINEL)]), id="reply"
        ),
        pytest.param(
            lambda: Doctor(ok=True, failed=0, warned=0, checked_ms=0, checks=[]),
            id="another-result",
        ),
        pytest.param(lambda: {"text": SENTINEL}, id="dict"),
    ],
)
async def test_a_tool_that_answers_with_anything_else_fails_and_is_recorded(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    mode: Any,
) -> None:
    async def handler(_call: ToolCall) -> Any:
        return answer()

    serving(monkeypatch, replace(calls.tool("peek", Scope.READ), handler=handler))
    app = create_app(settings, engine, box=box, clock=clock)
    grant, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token, mode=mode) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("peek", {})
    assert raised.value.error.code == INTERNAL_ERROR
    assert "sentinel" not in raised.value.message
    (row,) = await audited(engine)
    assert (row.grant_id, row.tool, row.outcome, row.result_bytes) == (
        grant.id,
        "peek",
        "failed",
        None,
    )


async def seed_hidden(engine: AsyncEngine, box: SecretBox, clock: Clock) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    await Seed(engine, clock.now_ms).source(HOST)


def hostile_list() -> IssueList:
    line = IssueLine(
        id=7,
        host_id=1,
        kind="log",
        status="open",
        first_seen_ms=0,
        last_seen_ms=0,
        last_seen_at="1970-01-01T00:00:00+00:00",
        count=1,
        untrusted=IssueText(
            title=f"{HOST} at {ADDRESS} printed {HELD}‮", host=HOST, stream=f"{HOST}-web"
        ),
    )
    return IssueList(issues=[line])


async def call_as(
    engine: AsyncEngine, clock: Clock, app: FastAPI, privacy: Any, tool: str = "peek"
) -> CallToolResult:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({Scope.READ}),
            privacy=privacy,
            audience="lan",
            expires_ms=clock.now_ms + DAY,
            now_ms=clock.now_ms,
        )
    async with connect(app, token) as client:
        return await client.call_tool(tool, {})


def everything(result: CallToolResult) -> str:
    return json.dumps([result.structured_content, [part.model_dump() for part in result.content]])


def outside_untrusted(value: Any) -> str:
    def without(item: Any) -> Any:
        if isinstance(item, dict):
            return {k: without(v) for k, v in item.items() if k != "untrusted"}
        if isinstance(item, list):
            return [without(v) for v in item]
        return item

    return json.dumps(without(value))


async def test_the_server_presents_what_a_tool_returns_under_the_grant_s_level(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_call: ToolCall) -> Result:
        return hostile_list()

    serving(monkeypatch, replace(calls.tool("peek", Scope.READ), handler=handler))
    await seed_hidden(engine, box, clock)
    app = create_app(settings, engine, box=box, clock=clock)
    async with app.state.mcp.lifespan():
        standard = await call_as(engine, clock, app, "standard")
        strict = await call_as(engine, clock, app, "strict")
    held = HELD.replace("​", "")
    for result in (standard, strict):
        assert held not in everything(result) and HELD not in everything(result)
        assert "‮" not in everything(result)
        assert HOST not in outside_untrusted(result.structured_content)
    assert HOST in json.dumps(standard.structured_content)
    for hidden in (HOST, ADDRESS):
        assert hidden not in everything(strict)


async def test_a_refusal_a_tool_returns_is_an_error_within_the_error_budget(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_call: ToolCall) -> Result:
        return Refusal(
            code="not_found", detail="There is no issue 7.", untrusted=Echo(text="e" * 5000)
        )

    serving(monkeypatch, replace(calls.tool("peek", Scope.READ), handler=handler))
    app = create_app(settings, engine, box=box, clock=clock)
    async with app.state.mcp.lifespan():
        result = await call_as(engine, clock, app, "standard")
    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["code"] == "not_found"
    assert size_of(result.structured_content, "There is no issue 7.") <= ERROR_BYTES
    (row,) = await audited(engine)
    assert (row.outcome, row.error_code) == ("refused", "not_found")


async def test_every_call_is_recorded_with_its_target_and_size(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peek = replace(
        calls.tool("peek", Scope.READ), arguments=Peek, target=lambda args: f"issue:{args.n}"
    )
    serving(monkeypatch, peek, calls.tool("poke", Scope.ACT))
    app = create_app(settings, engine, box=box, clock=clock)
    grant, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token) as client:
        ok = await client.call_tool("peek", {"n": 7})
        refused = await client.call_tool("poke", {})
        with pytest.raises(MCPError) as unknown:
            await client.call_tool(f"zq{SENTINEL}", {})
        invalid = await client.call_tool("peek", {"n": SENTINEL})
    assert unknown.value.error.code == INVALID_PARAMS
    assert invalid.is_error
    assert "sentinel" not in everything(invalid)
    rows = await audited(engine)
    assert [(r.grant_id, r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        (grant.id, "peek", "issue:7", "ok", None),
        (grant.id, "poke", None, "refused", "scope"),
        (grant.id, "unknown", None, "unknown", None),
        (grant.id, "peek", None, "invalid", "invalid"),
    ]
    assert rows[3].result_bytes and rows[3].result_bytes <= ERROR_BYTES
    assert ok.structured_content is not None and refused.structured_content is not None
    (text,) = ok.content
    assert isinstance(text, TextContent)
    assert rows[0].result_bytes == size_of(ok.structured_content, text.text)
    assert rows[1].result_bytes and rows[1].result_bytes <= ERROR_BYTES
    assert rows[0].at_ms == clock.now_ms
    # Nothing the program sent is kept: not the name it made up, not its arguments.
    assert "sentinel" not in json.dumps([list(r) for r in rows])


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_tool_reads_its_own_arguments_in_both_eras(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    mode: Any,
) -> None:
    serving(monkeypatch, replace(calls.tool("peek", Scope.READ), arguments=Peek))
    app = create_app(settings, engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token, mode=mode) as client:
        refused = [
            await client.call_tool("peek", wrong)
            for wrong in ({"n": "7"}, {"n": True}, {"n": 1.5}, {"zq" + SENTINEL: 1})
        ]
    # A tool error the model can correct from, naming only the arguments the tool declares.
    for result in refused:
        assert result.is_error
        assert result.structured_content is not None
        assert result.structured_content["code"] == "invalid"
        assert "sentinel" not in everything(result)
    assert [parts_of(result)[1] for result in refused] == [
        "For peek, n is not valid. Its input schema says what it takes."
    ] * 3 + [
        "For peek, it was given an argument it does not take. Its input schema says what it takes."
    ]
    assert calls.seen == []


def parts_of(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    return result.structured_content, text.text


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_call_the_sdk_refuses_before_the_tool_is_recorded(
    http: AsyncClient, engine: AsyncEngine, clock: Clock, mode: Any
) -> None:
    # Arguments that are not an object never reach the call path.
    grant, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    if mode == "legacy":
        headers["mcp-protocol-version"] = "2025-11-25"
    for name in ("peek", f"zq{SENTINEL}"):
        body = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": name, "arguments": ["not", "an", "object"]},
        }
        r = await http.post("/mcp", json=body, headers=headers)
        assert "error" in r.json()
    rows = await audited(engine)
    assert [(r.grant_id, r.tool, r.outcome) for r in rows] == [
        (grant.id, "peek", "invalid"),
        (grant.id, "unknown", "invalid"),
    ]


class Sneaky(IssueList):
    # Defined outside the contract: it could add to what is sent.
    pass


async def test_a_subclass_of_a_contract_result_fails_the_call(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(_call: ToolCall) -> Result:
        return Sneaky(issues=[])

    serving(monkeypatch, replace(calls.tool("peek", Scope.READ), handler=handler))
    app = create_app(settings, engine, box=box, clock=clock)
    _, token = await make_grant(engine, clock, Scope.READ)
    async with app.state.mcp.lifespan(), connect(app, token) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("peek", {})
    assert raised.value.error.code == INTERNAL_ERROR
    (row,) = await audited(engine)
    assert row.outcome == "failed"


async def test_a_grant_over_its_rate_is_recorded_once_in_the_window(
    http: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    grant, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for _ in range(CALLS_PER_MINUTE):
        assert (await http.post("/mcp", json=body, headers=headers)).status_code == 200
    for _ in range(1_000):
        assert (await http.post("/mcp", json=body, headers=headers)).status_code == 429
    rows = await audited(engine)
    assert [(r.grant_id, r.tool, r.outcome, r.error_code) for r in rows] == [
        (grant.id, "mcp", "refused", "busy")
    ]


async def test_a_grant_over_its_rate_is_refused_though_the_record_cannot_be_written(
    http: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, token = await make_grant(engine, clock, Scope.READ)
    headers = {**JSON_RPC, "Authorization": f"Bearer {token}"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for _ in range(CALLS_PER_MINUTE):
        await http.post("/mcp", json=body, headers=headers)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    monkeypatch.setattr(grant_gate, "audit", broken)
    assert (await http.post("/mcp", json=body, headers=headers)).status_code == 429
    assert any("could not be recorded" in r.getMessage() for r in caplog.records)
