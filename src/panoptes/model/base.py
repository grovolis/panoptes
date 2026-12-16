"""The contract every model provider adapter keeps, whatever API is behind it."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

Stop = Literal["done", "truncated", "refused"]
Effort = Literal["low", "medium", "high"]
# Added to every request's limit on output tokens, above what its answer needs: current models
# think before they answer unless told not to, some refuse to be told, and what they think counts
# against the limit, so an answer sized to the limit alone is cut off whenever the model thinks.
THINKING_TOKENS = 2_048

ErrorKind = Literal[
    "unreachable", "timeout", "auth", "rate_limited", "refused_request", "bad_response"
]


Speaker = Literal["owner", "model"]
Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class Turn:
    """One message of a conversation that follows a request's data section."""

    role: Speaker
    text: str


@dataclass(frozen=True)
class ModelRequest:
    model: str
    # The same for every request of a job, so that a provider can cache it.
    fixed: str
    data: str
    schema: Mapping[str, Any]
    max_tokens: int
    timeout_s: float
    # How hard the model thinks before it answers, where the provider takes it: only the
    # Anthropic adapter sends it, since OpenAI-compatible servers refuse a reasoning effort for a
    # model that does not reason.
    effort: Effort = "low"
    # A conversation after the data section, oldest first; empty for a job that asks once.
    turns: Sequence[Turn] = ()

    def __post_init__(self) -> None:
        if any(not turn.text for turn in self.turns):
            raise ValueError("A turn cannot be empty.")
        # A reply begun for the model would be a prefill, which structured output refuses.
        if self.turns and self.turns[-1].role != "owner":
            raise ValueError("A conversation ends with the owner's turn.")

    @property
    def size_bytes(self) -> int:
        """What the request carries in words, as the spend gate and the caps count it."""
        return (
            len(self.fixed.encode())
            + len(self.data.encode())
            + len(json.dumps(self.schema).encode())
            + sum(len(turn.text.encode()) for turn in self.turns)
        )


def conversation(request: ModelRequest) -> list[tuple[Role, list[str]]]:
    """The data section and the turns as messages that alternate, starting with the user's, as
    the providers' APIs take them: turns of one speaker in a row share a message, each its own
    part, and the first owner turn shares the data's."""
    messages: list[tuple[Role, list[str]]] = [("user", [request.data])]
    for turn in request.turns:
        role: Role = "user" if turn.role == "owner" else "assistant"
        if messages[-1][0] == role:
            messages[-1][1].append(turn.text)
        else:
            messages.append((role, [turn.text]))
    return messages


@dataclass(frozen=True)
class Usage:
    # Input tokens not read from the cache, so that each kind is priced once.
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reported_cost_usd: Decimal | None = None


@dataclass(frozen=True)
class ModelReply:
    text: str
    # None when the provider reported none, and the reservation then stays as the call's cost.
    usage: Usage | None
    stop: Stop


# What a provider bills for a request it answered with an error status: nothing.
UNBILLED = Usage(input_tokens=0, output_tokens=0)


_SENTENCES: Mapping[ErrorKind, str] = {
    "unreachable": "The model provider could not be reached.",
    "timeout": "The model provider did not answer in time.",
    "auth": "The model provider refused the key.",
    "rate_limited": "The model provider is limiting requests.",
    "refused_request": "The model provider refused the request.",
    "bad_response": "The model provider's answer could not be read.",
}


def error_sentence(kind: ErrorKind) -> str:
    return _SENTENCES[kind]


class ProviderError(Exception):
    """A request that did not get a reply. Its text is a fixed sentence for its kind, never the
    provider's own message, which can quote the request, the address or the key."""

    def __init__(
        self, kind: ErrorKind, *, usage: Usage | None = None, status: int | None = None
    ) -> None:
        super().__init__(_SENTENCES[kind])
        self.kind: ErrorKind = kind
        # What the provider billed for a request that failed anyway.
        self.usage = usage
        # The HTTP status the provider answered with, when it answered with one: a number only,
        # so that it carries none of the provider's text. `doctor` tells a 404 apart by it.
        self.status = status

    def __repr__(self) -> str:
        return f"ProviderError(kind={self.kind!r})"


# A model list is small; anything slower than this is a provider the hub would time out on too.
CHECK_TIMEOUT_S = 20.0


class Provider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelReply: ...

    async def check(self, model: str | None = None) -> bool | None:
        """Ask for the provider's list of models, which costs nothing, so that the address and
        the key are known to work. Raises `ProviderError` as `complete` does. With a model, also
        whether the provider has it: True or False, and None when no model was named."""
        ...

    async def aclose(self) -> None: ...


def kind_for_status(code: int) -> ErrorKind:
    """What an HTTP error status from a provider means for whoever asked."""
    if code in (401, 403):
        return "auth"
    if code == 408:
        return "timeout"
    if code == 429:
        return "rate_limited"
    if code >= 500:
        return "unreachable"
    # A redirect is not followed, since it would take the key elsewhere, so the address set for
    # the job is the one to change, as for the other refusals below.
    # A bad model name, a schema the provider will not take, a body too large: asking again the
    # same way will not help, and the owner has to change something.
    return "refused_request"


def billed_for_status(code: int) -> Usage | None:
    """What a provider billed for an answer with this error status. A time-out, the provider's
    own or a gateway's, may have left a model working on the request, so it is not known."""
    if code in (408, 504):
        return None
    return UNBILLED


def token_count(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProviderError("bad_response")
    return value
