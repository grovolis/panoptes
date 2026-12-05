"""The tools the MCP server offers, each with the scopes a grant needs to see and call it."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mcp.types import CallToolResult, ToolAnnotations
from starlette.datastructures import State

from panoptes.auth.grants import Scope
from panoptes.store.grants import Grant


@dataclass(frozen=True)
class ToolCall:
    """One call of a tool: whose it is, what it was given, and the hub it runs in."""

    grant: Grant
    arguments: Mapping[str, Any]
    state: State


Handler = Callable[[ToolCall], Awaitable[CallToolResult]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    # Every scope listed is needed, so that a tool can ask for two.
    scope: frozenset[Scope]
    description: str
    input_schema: Mapping[str, Any]
    annotations: ToolAnnotations
    handler: Handler


# Filled as the tools arrive; the server is built from whatever is here when the app is made.
TOOLS: tuple[ToolSpec, ...] = ()
