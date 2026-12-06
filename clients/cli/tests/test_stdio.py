"""`pan mcp`: a local client that starts pan as a subprocess sees the hub's own server, with the
profile's grant, and nothing pan says of itself ever reaches the protocol's channel."""

import asyncio
import json
import os
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import anyio
import httpx2
import pytest
import sqlalchemy as sa
import uvicorn
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import INTERNAL_ERROR

from pan.hub import SIGN_IN_AGAIN, Session, connect
from panoptes.auth.grants import Scope
from panoptes.db.schema import grants, mcp_audit

from .conftest import URL, Hub, Pan, Ran
from .test_failures import ESC, Hostile, rpc, when_called
from .test_hub_answers import StandIn, pan_for, standing_in

EVERY = (Scope.READ, Scope.LOGS, Scope.ACT)
Mode = Literal["legacy", "auto"]


@asynccontextmanager
async def through_pan(pan: Pan, *argv: str, mode: Mode = "legacy") -> AsyncIterator[Client]:
    """A local MCP client talking to `pan mcp` over a pipe, as a client that started it would.
    Once the client hangs up, pan must end by itself, with exit 0."""
    ran: list[Ran] = []
    async with create_client_server_memory_streams() as (client_side, pan_side):

        @asynccontextmanager
        async def stdio() -> AsyncIterator[Any]:
            yield pan_side

        @asynccontextmanager
        async def pipe() -> AsyncIterator[Any]:
            yield client_side

        pan.stdio = stdio
        # A pan that never answers would otherwise hold the test for ever.
        with anyio.fail_after(30):
            async with anyio.create_task_group() as tasks:

                async def serve() -> None:
                    ran.append(await pan("mcp", *argv))

                tasks.start_soon(serve)
                async with Client(pipe(), mode=mode, cache=None) as local:
                    yield local
                await client_side[1].aclose()
    assert ran and ran[0].code == 0, ran
    assert ran[0].out == "" and ran[0].err == ""


@asynccontextmanager
async def straight_to(hub: Hub, token: str) -> AsyncIterator[Session]:
    async with connect(URL, token, transport=httpx2.ASGITransport(app=hub.app)) as session:
        yield session


def signed(pan: Pan, token: str) -> Pan:
    pan.env.update({"PAN_TOKEN": token, "PAN_URL": URL})
    return pan


def dumped(items: list[Any]) -> list[dict[str, Any]]:
    return [item.model_dump(by_alias=True, mode="json", exclude_none=True) for item in items]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_a_local_client_sees_the_hubs_own_discovery(hub: Hub, pan: Pan, mode: Mode) -> None:
    token = await hub.token(*EVERY)
    async with (
        straight_to(hub, token) as direct,
        through_pan(signed(pan, token), mode=mode) as local,
    ):
        hub_client = direct.client
        assert local.server_info is not None and hub_client.server_info is not None
        assert local.server_info.name == hub_client.server_info.name == "panoptes"
        assert local.server_info.version == hub_client.server_info.version
        assert local.instructions is not None
        assert local.instructions == hub_client.instructions
        theirs, ours = hub_client.server_capabilities, local.server_capabilities
        assert (ours.tools, ours.resources, ours.prompts) == (
            theirs.tools,
            theirs.resources,
            theirs.prompts,
        )
        assert ours.completions is None and ours.logging is None
        assert dumped((await local.list_tools()).tools) == dumped(
            (await hub_client.list_tools()).tools
        )
        assert dumped((await local.list_resources()).resources) == dumped(
            (await hub_client.list_resources()).resources
        )
        assert dumped((await local.list_resource_templates()).resource_templates) == dumped(
            (await hub_client.list_resource_templates()).resource_templates
        )
        prompts = (await local.list_prompts()).prompts
        assert dumped(prompts) == dumped((await hub_client.list_prompts()).prompts)
        assert prompts
        name = prompts[0].name
        assert (await local.get_prompt(name)).model_dump() == (
            await hub_client.get_prompt(name)
        ).model_dump()


async def test_calls_and_reads_are_answered_with_the_hubs_answers(hub: Hub, pan: Pan) -> None:
    token = await hub.token(*EVERY)
    async with straight_to(hub, token) as direct, through_pan(signed(pan, token)) as local:
        for tool, arguments in (("overview", {}), ("list_issues", {"limit": 3}), ("doctor", {})):
            mine = await local.call_tool(tool, arguments)
            theirs = await direct.client.call_tool(tool, arguments)
            assert not mine.is_error
            assert mine.model_dump() == theirs.model_dump()
        mine_read = await local.read_resource("panoptes://facts")
        theirs_read = await direct.client.read_resource("panoptes://facts")
        assert mine_read.model_dump() == theirs_read.model_dump()


async def test_refusals_and_errors_come_back_as_the_hub_gave_them(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    async with straight_to(hub, token) as direct, through_pan(signed(pan, token)) as local:
        for tool, arguments in (
            ("get", {"kind": "issue", "id": 999}),
            ("list_issues", {"limit": "many"}),
            ("note_issue", {"id": 1, "text": "out of scope"}),
        ):
            mine = await local.call_tool(tool, arguments)
            theirs = await direct.client.call_tool(tool, arguments)
            assert mine.is_error
            assert mine.model_dump() == theirs.model_dump()
        asks: list[Callable[[Client], Awaitable[object]]] = [
            lambda client: client.read_resource("panoptes://nothing"),
            lambda client: client.call_tool("no_such_tool", {}),
        ]
        for ask in asks:
            with pytest.raises(MCPError) as mine_error:
                await ask(local)
            with pytest.raises(MCPError) as theirs_error:
                await ask(direct.client)
            assert mine_error.value.error == theirs_error.value.error


async def grant_id(hub: Hub, name: str) -> int:
    async with hub.engine.connect() as conn:
        return int(
            (await conn.execute(sa.select(grants.c.id).where(grants.c.name == name))).one()[0]
        )


def files_under(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


async def test_it_answers_for_the_profiles_grant_and_reads_nothing_else(hub: Hub, pan: Pan) -> None:
    narrow = await hub.token(Scope.READ, name="narrow")
    wide = await hub.token(*EVERY, name="wide")
    await pan.signed_in(wide, "--profile", "wide")
    await pan.signed_in(narrow, "--profile", "narrow")
    before = files_under(pan.config_dir)
    async with hub.engine.connect() as conn:
        audited = (await conn.execute(sa.select(sa.func.max(mcp_audit.c.id)))).scalar() or 0
    async with straight_to(hub, narrow) as direct, through_pan(pan, "--profile", "narrow") as local:
        names = {tool.name for tool in (await local.list_tools()).tools}
        assert names == {tool.name for tool in (await direct.client.list_tools()).tools}
        assert "note_issue" not in names and "read_logs" not in names
        await local.call_tool("overview", {})
        with pytest.raises(MCPError):
            # No digest has been written; refused, the read is still the grant's.
            await local.read_resource("panoptes://digest/latest")
    async with hub.engine.connect() as conn:
        callers = (
            await conn.execute(
                sa.select(mcp_audit.c.grant_id, mcp_audit.c.tool).where(mcp_audit.c.id > audited)
            )
        ).all()
    assert {"overview", "resources/read"} <= {row.tool for row in callers}
    assert {row.grant_id for row in callers} == {await grant_id(hub, "narrow")}
    assert files_under(pan.config_dir) == before


async def test_the_version_is_checked_before_anything_is_served(tmp_path: Path) -> None:
    async with standing_in(StandIn("0.2.0", {})) as transport:
        pan = pan_for(tmp_path, transport)
        opened: list[bool] = []

        @asynccontextmanager
        async def stdio() -> AsyncIterator[Any]:
            opened.append(True)
            yield None

        pan.stdio = stdio
        ran = await pan("mcp")
    assert ran.code == 1
    assert "upgrade pan to 0.2" in ran.err
    assert ran.out == "" and opened == []


async def test_without_a_token_pan_mcp_says_so_and_serves_nothing(pan: Pan) -> None:
    ran = await pan("mcp")
    assert ran.code == 3
    assert "pan login" in ran.err and ran.out == ""


async def test_a_token_the_hub_stops_taking_is_said_in_pans_words(hub: Hub, pan: Pan) -> None:
    token = await hub.token(*EVERY)
    async with through_pan(signed(pan, token)) as local:
        await local.call_tool("overview", {})
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=hub.app)) as http:
            revoked = await http.post(
                f"{URL}/mcp/revoke", headers={"Authorization": f"Bearer {token}"}
            )
        assert revoked.status_code == 204
        with pytest.raises(MCPError) as refused:
            await local.call_tool("overview", {})
    assert refused.value.error.code == INTERNAL_ERROR
    assert refused.value.error.message == SIGN_IN_AGAIN


def hostile_tools(id_: object) -> httpx2.Response:
    return httpx2.Response(200, content=b"hello", headers={"content-type": "text/plain" + ESC})


@pytest.mark.parametrize(
    "answer",
    [
        hostile_tools,
        lambda id_: httpx2.Response(
            200, content=(ESC + "{").encode(), headers={"content-type": "application/json"}
        ),
        lambda id_: httpx2.Response(502, content=ESC.encode()),
        lambda id_: rpc(id_, {"tools": [{"name": ESC}]}),
    ],
    ids=["content-type", "bad-json", "502", "bad-shape"],
)
async def test_what_pan_cannot_read_is_said_in_its_own_words(
    tmp_path: Path, answer: Callable[[object], httpx2.Response]
) -> None:
    pan = pan_for(tmp_path, when_called("tools/list", answer))
    async with through_pan(pan) as local:
        with pytest.raises(MCPError) as failed:
            await local.list_tools()
    message = failed.value.error.message
    assert failed.value.error.code == INTERNAL_ERROR
    assert "OWNED" not in message and "\x1b" not in message
    assert failed.value.error.data is None
    assert message.startswith(("The hub at", "The server at"))


@pytest.mark.parametrize("status", [400, 200])
async def test_a_refusal_in_the_hubs_words_passes_unchanged(tmp_path: Path, status: int) -> None:
    error = {"code": -32602, "message": "No such resource.", "data": {"code": "not_found"}}
    transport = Hostile(
        lambda method, id_: (
            httpx2.Response(status, json={"jsonrpc": "2.0", "id": id_, "error": error})
            if method == "tools/list"
            else None
        )
    )
    async with through_pan(pan_for(tmp_path, transport)) as local:
        with pytest.raises(MCPError) as refused:
            await local.list_tools()
    assert refused.value.error.model_dump(exclude_none=True) == error


class _GoesAway(httpx2.AsyncBaseTransport):
    """The hub, until it is told to go: then nothing answers."""

    def __init__(self, app: Any) -> None:
        self.inner = httpx2.ASGITransport(app=app)
        self.gone = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.gone:
            raise httpx2.ConnectError("refused", request=request)
        return await self.inner.handle_async_request(request)


async def test_a_hub_that_goes_away_ends_pan_mcp_as_unreachable(hub: Hub, pan: Pan) -> None:
    token = await hub.token(*EVERY)
    pan.transport = going = _GoesAway(hub.app)
    signed(pan, token)
    ran: list[Ran] = []
    async with create_client_server_memory_streams() as (client_side, pan_side):

        @asynccontextmanager
        async def stdio() -> AsyncIterator[Any]:
            yield pan_side

        @asynccontextmanager
        async def pipe() -> AsyncIterator[Any]:
            yield client_side

        pan.stdio = stdio
        async with anyio.create_task_group() as tasks:

            async def serve() -> None:
                ran.append(await pan("mcp"))

            tasks.start_soon(serve)
            async with Client(pipe(), mode="legacy", cache=None, read_timeout_seconds=10) as local:
                await local.list_tools()
                going.gone = True
                with pytest.raises(MCPError):
                    await local.call_tool("overview", {})
            await client_side[1].aclose()
    assert ran[0].code == 4
    assert ran[0].err == f"pan could not reach the hub at {URL}.\n"
    assert ran[0].out == ""


# --- the real thing: pan started as a subprocess, against the hub served on a socket ---------


@asynccontextmanager
async def served(hub: Hub) -> AsyncIterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(hub.app, lifespan="off", log_config=None, access_log=False)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    # uvicorn says it has started only through this flag.
    while not server.started:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        sock.close()


def lines_of(messages: Iterator[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(message).encode() + b"\n" for message in messages)


async def test_a_real_pan_mcp_speaks_only_the_protocol_on_standard_output(
    hub: Hub, tmp_path: Path
) -> None:
    token = await hub.token(*EVERY)
    async with served(hub) as url:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PAN_TOKEN": token,
            "PAN_URL": url,
            "XDG_CONFIG_HOME": str(tmp_path),
        }
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "from pan.main import main; main()",
            "mcp",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        assert process.stdin is not None and process.stdout is not None
        hello = {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "local", "version": "1"},
        }
        process.stdin.write(
            lines_of(
                iter(
                    [
                        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": hello},
                        {"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "overview", "arguments": {}},
                        },
                    ]
                )
            )
        )
        await process.stdin.drain()
        answers: dict[int, dict[str, Any]] = {}
        while len(answers) < 3:
            line = await asyncio.wait_for(process.stdout.readline(), 60)
            assert line, "pan mcp ended before answering"
            message = json.loads(line)
            assert message["jsonrpc"] == "2.0"
            answers[message["id"]] = message
        process.stdin.close()
        out, err = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode == 0, err
    assert out == b"" and err == b""
    assert answers[1]["result"]["serverInfo"]["name"] == "panoptes"
    assert answers[1]["result"]["instructions"]
    assert {tool["name"] for tool in answers[2]["result"]["tools"]} >= {"overview", "propose"}
    assert answers[3]["result"]["isError"] is False
