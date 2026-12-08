"""The tools, resources and prompts the MCP server offers, each with the scopes a grant needs to
see and use it.

A tool, a resource and a prompt each answer with a result model of the contract
(`panoptes.mcp.models`), never with a reply of its own: the server presents what it returns under
the calling grant, so none can send text that was not labelled, hidden and bounded. A tool reads
its arguments through a model of its own, since the SDK leaves them unchecked for clients of the
initialize handshake.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import State

from panoptes.auth.grants import Scope
from panoptes.mcp import models
from panoptes.mcp.models import Refusal, Result
from panoptes.mcp.present import Presentation
from panoptes.store.grants import Grant


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class ToolCall:
    """One call of a tool, a resource or a prompt: whose it is, what it was given once its model
    read it, the hub it runs in, the hub's time when it was made and what its answer will be
    presented under, read when the call began. A handler adds to `names` the hosts' names, and to
    `stream_names` the streams' names, that it read and its result does not mark, so that Strict
    hides them in its text too: a host's wherever it runs into other words, a stream's only as a
    word of its own, as a stream is often called `app` or `db`."""

    grant: Grant
    arguments: Any
    state: State
    now_ms: int
    presentation: Presentation
    names: list[str] = field(default_factory=list)
    stream_names: list[str] = field(default_factory=list)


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
        _check(f"The tool {self.name}", self.results, self.budget)


def _check(what: str, results: tuple[type[Result], ...], budget: int) -> None:
    if not results:
        raise ValueError(f"{what} names no result.")
    for result in results:
        if (
            not issubclass(result, Result)
            or result in (Result, Refusal)
            or result.__module__ != models.__name__
        ):
            raise ValueError(
                f"{what} answers with {result.__name__}, which is not a result of the contract."
            )
    if budget <= 0:
        raise ValueError(f"{what} has no budget.")


@dataclass(frozen=True)
class ResourceSpec:
    """A resource at one URI (`uri`), or at each URI of a template (`template`), which `pattern`
    matches whole; its handler is given the pattern's named groups as its arguments."""

    name: str
    scope: frozenset[Scope]
    description: str
    pattern: re.Pattern[str]
    results: tuple[type[Result], ...]
    budget: int
    handler: Handler
    uri: str | None = None
    template: str | None = None
    # Not offered where the grant's effective privacy is strict: what it holds is the owner's own
    # words about their systems, which Strict cannot hide by name.
    standard_only: bool = False
    # What a read is about, for the audit, from the pattern's groups: ids only, never text.
    target: Callable[[Mapping[str, str]], str | None] = _no_target

    def __post_init__(self) -> None:
        _check(f"The resource {self.name}", self.results, self.budget)
        if (self.uri is None) == (self.template is None):
            raise ValueError(f"The resource {self.name} needs a URI or a template, not both.")
        if self.uri is not None and not self.pattern.fullmatch(self.uri):
            raise ValueError(f"The resource {self.name} does not match its own URI.")


@dataclass(frozen=True)
class PromptSpec:
    name: str
    scope: frozenset[Scope]
    description: str
    results: tuple[type[Result], ...]
    budget: int
    handler: Handler

    def __post_init__(self) -> None:
        _check(f"The prompt {self.name}", self.results, self.budget)
        # A prompt is sent as the words of its result, so each result must have them.
        for result in self.results:
            if result is not Refusal and "text" not in result.model_fields:
                raise ValueError(f"The prompt {self.name} answers with {result.__name__}, no text.")


# In place of the hub's own tools, resources and prompts when set, as the tests of the server set
# them.
TOOLS: tuple[ToolSpec, ...] | None = None
RESOURCES: tuple[ResourceSpec, ...] | None = None
PROMPTS: tuple[PromptSpec, ...] | None = None


def tools() -> tuple[ToolSpec, ...]:
    """The tools the server is built from when the app is made."""
    if TOOLS is not None:
        return TOOLS
    # Imported only here, since each tool's module builds its specs from this one.
    from panoptes.mcp.tools.act import ACT_TOOLS
    from panoptes.mcp.tools.logs import LOG_TOOLS
    from panoptes.mcp.tools.owner import OWNER_TOOLS
    from panoptes.mcp.tools.read import READ_TOOLS

    return (*READ_TOOLS, *LOG_TOOLS, *ACT_TOOLS, *OWNER_TOOLS)


def resources() -> tuple[ResourceSpec, ...]:
    if RESOURCES is not None:
        return RESOURCES
    from panoptes.mcp.resources import HUB_RESOURCES

    return HUB_RESOURCES


def prompts() -> tuple[PromptSpec, ...]:
    if PROMPTS is not None:
        return PROMPTS
    from panoptes.mcp.resources import HUB_PROMPTS

    return HUB_PROMPTS
