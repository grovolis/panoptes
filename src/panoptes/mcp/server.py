"""The MCP server at /mcp, over the official SDK's Streamable HTTP transport.

The guard and the grant gate in front of it are its authentication: by the time a request is
here it carries its grant in `scope["state"]["grant"]`, so the SDK's own authentication is not
used. Each request stands alone (stateless, answered in one JSON body), so that nothing about a
program is kept between its calls but its grant.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from mcp.server import Server, ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)
from starlette.datastructures import State
from starlette.types import Message, Receive, Scope, Send

import panoptes
from panoptes.api.guard import MAX_BODY_BYTES, refuse
from panoptes.mcp import registry
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.store.grants import Grant

__all__ = ["McpMount", "build_mcp"]

NOT_RUNNING = "The hub is starting or stopping. Try again shortly."
OUT_OF_SCOPE = "This grant does not allow {name}. The owner can make one that does."
UNKNOWN_TOOL = "There is no such tool."


class McpMount:
    """The server as the hub serves it: `asgi` at /mcp, and `lifespan()` entered in the hub's."""

    def __init__(self, server: Server[Any]) -> None:
        self._server = server
        self._manager: StreamableHTTPSessionManager | None = None
        self.asgi = _Endpoint(self)

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        # A manager runs only once, so each start of the hub gets its own.
        manager = StreamableHTTPSessionManager(
            app=self._server,
            json_response=True,
            stateless=True,
            # The hub's host check and the grant gate's origin check stand in front of this.
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            max_request_body_size=MAX_BODY_BYTES,
        )
        started = asyncio.Event()
        stop = asyncio.Event()

        # In a task of its own, since the manager's task group must end in the task that began
        # it, and whoever runs the hub's lifespan may enter and leave it from different tasks.
        async def run() -> None:
            async with manager.run():
                self._manager = manager
                started.set()
                try:
                    await stop.wait()
                finally:
                    self._manager = None

        task = asyncio.create_task(run())
        waiting = asyncio.create_task(started.wait())
        await asyncio.wait([task, waiting], return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        if task.done():
            task.result()
        try:
            yield
        finally:
            stop.set()
            await task

    async def serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        manager = self._manager
        if manager is None:
            await refuse(503, NOT_RUNNING, headers={"retry-after": "5"})(scope, receive, send)
            return
        body = await _whole_body(receive)
        if body is None:
            # The program went away, or the gate has answered 413 already: nothing to serve.
            return
        given: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> Message:
            return given.pop() if given else await receive()

        await manager.handle_request(scope, replay, send)


async def _whole_body(receive: Receive) -> bytes | None:
    """The request's body, read here so that one cut short ends quietly; the SDK logs an error
    with a traceback for every body that does not arrive whole."""
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            return b"".join(chunks)


class _Endpoint:
    # An object rather than a bound method, which a route would take for a request handler.
    def __init__(self, mount: McpMount) -> None:
        self._mount = mount

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._mount.serve(scope, receive, send)


def _grant(ctx: ServerRequestContext[Any, Any]) -> Grant:
    if ctx.request is None:
        # Only /mcp serves this server, and the gate there has always found the grant.
        raise RuntimeError("A request reached the MCP server without passing the grant gate.")
    grant: Grant = ctx.request.scope["state"]["grant"]
    return grant


def _refusal(code: str, detail: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=detail)],
        structured_content={"code": code, "detail": detail},
        is_error=True,
    )


def _checked(tools: Sequence[ToolSpec]) -> dict[str, ToolSpec]:
    by_name: dict[str, ToolSpec] = {}
    for tool in tools:
        if not tool.scope:
            raise ValueError(f"The tool {tool.name} names no scope, so no grant is denied it.")
        if tool.name in by_name:
            raise ValueError(f"Two tools are named {tool.name}.")
        by_name[tool.name] = tool
    return by_name


def build_mcp(state: State, tools: Sequence[ToolSpec] | None = None) -> McpMount:
    by_name = _checked(registry.TOOLS if tools is None else tools)

    async def list_tools(
        ctx: ServerRequestContext[Any, Any], _params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        scopes = _grant(ctx).scopes
        shown = [
            Tool(
                name=tool.name,
                description=tool.description,
                input_schema=dict(tool.input_schema),
                annotations=tool.annotations,
            )
            for tool in by_name.values()
            if tool.scope <= scopes
        ]
        # Private, since another grant is shown another list.
        return ListToolsResult(tools=shown, cache_scope="private")

    async def call_tool(
        ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams
    ) -> CallToolResult:
        grant = _grant(ctx)
        tool = by_name.get(params.name)
        if tool is None:
            raise MCPError(INVALID_PARAMS, UNKNOWN_TOOL)
        # Checked again here, since a program may call a tool it was never shown.
        if not tool.scope <= grant.scopes:
            return _refusal("scope", OUT_OF_SCOPE.format(name=tool.name))
        return await tool.handler(ToolCall(grant, params.arguments or {}, state))

    server: Server[Any] = Server(
        "panoptes",
        version=panoptes.__version__,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    return McpMount(server)
