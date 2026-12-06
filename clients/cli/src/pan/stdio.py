"""`pan mcp`: an MCP server on standard input and output for a local client that starts pan as a
subprocess. It is the hub's own server seen through the profile's grant: every request goes to
the hub as it came, and every answer, refusal and error of the hub's comes back as the hub gave
it. pan adds nothing, keeps nothing and holds nothing but that grant."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import anyio
from mcp.server import Server, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INTERNAL_ERROR,
    CallToolRequestParams,
    CallToolResult,
    GetPromptRequestParams,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    ListToolsResult,
    PaginatedRequestParams,
    ReadResourceRequestParams,
    ReadResourceResult,
)

from pan.hub import Session

# The read and write streams `stdio_server` yields; the SDK names their types only privately.
Stdio = Callable[[], AbstractAsyncContextManager[tuple[Any, Any]]]
Context = ServerRequestContext[Any]


class _Forwarder:
    def __init__(self, session: Session) -> None:
        self._session = session
        # One request at a time: what the hub's last HTTP answer was tells its own error from
        # the client's account of an answer it could not read, so it must be this request's.
        self._one_at_a_time = anyio.Lock()

    async def _forwarded[T](self, ask: Callable[[], Awaitable[T]]) -> T:
        async with self._one_at_a_time:
            # Nothing from the last request may speak for this one, which may get no answer.
            self._session.statuses.reset()
            try:
                return await ask()
            except MCPError as error:
                if self._session.statuses.rpc_error:
                    raise MCPError.from_error_data(error.error) from None
                failed: BaseException = error
            except Exception as error:
                failed = error
        # The client's own errors quote what the server sent, which pan never passes on.
        raise MCPError(INTERNAL_ERROR, self._session.explained(failed).message) from None

    def _cursor(self, params: PaginatedRequestParams | None) -> str | None:
        return None if params is None else params.cursor

    async def list_tools(
        self, _: Context, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        client = self._session.client
        return await self._forwarded(lambda: client.list_tools(cursor=self._cursor(params)))

    async def call_tool(self, _: Context, params: CallToolRequestParams) -> CallToolResult:
        client = self._session.client
        return await self._forwarded(lambda: client.call_tool(params.name, params.arguments))

    async def list_resources(
        self, _: Context, params: PaginatedRequestParams | None
    ) -> ListResourcesResult:
        client = self._session.client
        return await self._forwarded(lambda: client.list_resources(cursor=self._cursor(params)))

    async def list_resource_templates(
        self, _: Context, params: PaginatedRequestParams | None
    ) -> ListResourceTemplatesResult:
        client = self._session.client
        return await self._forwarded(
            lambda: client.list_resource_templates(cursor=self._cursor(params))
        )

    async def read_resource(
        self, _: Context, params: ReadResourceRequestParams
    ) -> ReadResourceResult:
        client = self._session.client
        return await self._forwarded(lambda: client.read_resource(params.uri))

    async def list_prompts(
        self, _: Context, params: PaginatedRequestParams | None
    ) -> ListPromptsResult:
        client = self._session.client
        return await self._forwarded(lambda: client.list_prompts(cursor=self._cursor(params)))

    async def get_prompt(self, _: Context, params: GetPromptRequestParams) -> GetPromptResult:
        client = self._session.client
        return await self._forwarded(lambda: client.get_prompt(params.name, params.arguments))


def proxy(session: Session) -> Server[Any]:
    """A server that says it is the hub, offers what the hub offers and forwards to it. Only the
    kinds of request the hub serves are registered, so that the capabilities a local client is
    told of, derived from them, are the hub's, and anything else is an unknown method here as
    it is there."""
    client = session.client
    info = session.info
    offered = client.server_capabilities
    forward = _Forwarder(session)
    handlers: dict[str, Any] = {}
    if offered.tools is not None:
        handlers |= {"on_list_tools": forward.list_tools, "on_call_tool": forward.call_tool}
    if offered.resources is not None:
        handlers |= {
            "on_list_resources": forward.list_resources,
            "on_list_resource_templates": forward.list_resource_templates,
            "on_read_resource": forward.read_resource,
        }
    if offered.prompts is not None:
        handlers |= {"on_list_prompts": forward.list_prompts, "on_get_prompt": forward.get_prompt}
    server: Server[Any] = Server(
        info.name,
        version=info.version,
        title=info.title,
        description=info.description,
        website_url=info.website_url,
        icons=info.icons,
        instructions=client.instructions,
        **handlers,
    )
    return server


async def serve(session: Session, opened: Stdio) -> None:
    """Serve one local client on `opened` until it hangs up."""
    server = proxy(session)
    async with opened() as (read, write):
        await server.run(read, write, server.create_initialization_options())
