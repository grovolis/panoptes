"""The contract every model provider adapter keeps, whatever API is behind it."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

Stop = Literal["done", "truncated", "refused"]
ErrorKind = Literal[
    "unreachable", "timeout", "auth", "rate_limited", "refused_request", "bad_response"
]


@dataclass(frozen=True)
class ModelRequest:
    model: str
    # The same for every request of a job, so that a provider can cache it.
    fixed: str
    data: str
    schema: Mapping[str, Any]
    max_tokens: int
    timeout_s: float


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
    usage: Usage
    stop: Stop


_SENTENCES: Mapping[ErrorKind, str] = {
    "unreachable": "The provider could not be reached.",
    "timeout": "The provider did not answer in time.",
    "auth": "The provider refused the key.",
    "rate_limited": "The provider is limiting requests.",
    "refused_request": "The provider refused the request.",
    "bad_response": "The provider's answer could not be read.",
}


class ProviderError(Exception):
    """A request that did not get a reply. Its text is a fixed sentence for its kind, never the
    provider's own message, which can quote the request, the address or the key."""

    def __init__(self, kind: ErrorKind, *, usage: Usage | None = None) -> None:
        super().__init__(_SENTENCES[kind])
        self.kind: ErrorKind = kind
        # What the provider billed for a request that failed anyway.
        self.usage = usage

    def __repr__(self) -> str:
        return f"ProviderError(kind={self.kind!r})"


class Provider(Protocol):
    async def complete(self, request: ModelRequest) -> ModelReply: ...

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


def token_count(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProviderError("bad_response")
    return value
