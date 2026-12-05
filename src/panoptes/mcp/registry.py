"""The tools the MCP server offers, each with the scopes a grant needs to see and call it.

A tool answers with a result model of the contract (`panoptes.mcp.models`), never with a reply of
its own: the server presents what it returns under the calling grant, so no tool can send text
that was not labelled, hidden and bounded. A tool reads its arguments through a model of its own,
since the SDK leaves them unchecked for clients of the initialize handshake.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import State

from panoptes.auth.grants import Scope
from panoptes.mcp import models
from panoptes.mcp.models import Refusal, Result
from panoptes.store.grants import Grant


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class ToolCall:
    """One call of a tool: whose it is, what it was given once its model read it, the hub it runs
    in and the hub's time when it was made. A tool adds to `names` the hosts' and streams' names
    it read that its result does not mark, so that Strict hides them in its text too."""

    grant: Grant
    arguments: Any
    state: State
    now_ms: int
    names: list[str] = field(default_factory=list)


Handler = Callable[[ToolCall], Awaitable[Result]]


def _no_target(_arguments: Any) -> str | None:
    return None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    # Every scope listed is needed, so that a tool can ask for two.
    scope: frozenset[Scope]
    description: str
    input_schema: Mapping[str, Any]
    annotations: ToolAnnotations
    # The result models the tool answers with, besides a refusal; each from the contract.
    results: tuple[type[Result], ...]
    # In bytes, the structured result and its summary together.
    budget: int
    handler: Handler
    arguments: type[BaseModel] = NoArguments
    # What a call is about, for the audit, from its arguments once read: ids only, never text.
    target: Callable[[Any], str | None] = _no_target

    def __post_init__(self) -> None:
        if not self.results:
            raise ValueError(f"The tool {self.name} names no result.")
        for result in self.results:
            if (
                not issubclass(result, Result)
                or result in (Result, Refusal)
                or result.__module__ != models.__name__
            ):
                raise ValueError(
                    f"The tool {self.name} answers with {result.__name__}, which is not a result "
                    "of the contract."
                )
        if self.budget <= 0:
            raise ValueError(f"The tool {self.name} has no budget.")


# In place of the hub's own tools when set, as the tests of the server set it.
TOOLS: tuple[ToolSpec, ...] | None = None


def tools() -> tuple[ToolSpec, ...]:
    """The tools the server is built from when the app is made."""
    if TOOLS is not None:
        return TOOLS
    # Imported only here, since each tool's module builds its specs from this one.
    from panoptes.mcp.tools.read import READ_TOOLS

    return READ_TOOLS
