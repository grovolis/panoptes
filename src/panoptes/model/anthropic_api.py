"""Anthropic's Messages API through its SDK, with structured output and the fixed part cached."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import anthropic
from anthropic import Omit
from anthropic.types import (
    Message,
    MessageParam,
    OutputConfigParam,
    TextBlock,
    TextBlockParam,
)

from panoptes.model.base import (
    CHECK_TIMEOUT_S,
    ErrorKind,
    ModelReply,
    ModelRequest,
    ProviderError,
    Stop,
    Usage,
    billed_for_status,
    conversation,
    kind_for_status,
    token_count,
)

_STOPS: dict[str | None, Stop] = {"max_tokens": "truncated", "refusal": "refused"}


class AnthropicProvider:
    def __init__(self, *, base_url: str, key: str | None) -> None:
        self.base_url = base_url
        self._has_key = bool(key)
        # An explicit key, even an empty one, keeps the SDK from looking for credentials in the
        # environment or in configuration files of its own. The SDK would send it as a bearer
        # token; the key goes in `x-api-key`, the header the preset and its documentation name,
        # among the client's own headers, which the SDK does not log as it does a request's.
        self._client = anthropic.AsyncAnthropic(
            api_key=key or "",
            base_url=base_url,
            max_retries=0,
            default_headers={"x-api-key": key} if key else None,
            # A redirect would take the key and the body to another address: the SDK's own
            # client follows one, and strips only `Authorization` when the origin changes.
            http_client=anthropic.DefaultAsyncHttpxClient(follow_redirects=False),
        )
        self._headers: dict[str, Any] = {"Authorization": Omit()}

    async def complete(self, request: ModelRequest) -> ModelReply:
        if not self._has_key:
            raise ProviderError("auth")
        system: TextBlockParam = {
            "type": "text",
            "text": request.fixed,
            "cache_control": {"type": "ephemeral"},
        }
        output: OutputConfigParam = {
            "format": {"type": "json_schema", "schema": dict(request.schema)},
            "effort": request.effort,
        }
        kind: ErrorKind | None = None
        billed: Usage | None = None
        try:
            # The client's time-out applies to each read; the owner's is for the whole request.
            async with asyncio.timeout(request.timeout_s):
                message = await self._client.messages.create(
                    model=request.model,
                    max_tokens=request.max_tokens,
                    system=[system],
                    messages=_messages(request),
                    output_config=output,
                    timeout=request.timeout_s,
                    extra_headers=self._headers,
                )
        except anthropic.APIStatusError as error:
            kind = kind_for_status(error.status_code)
            billed = billed_for_status(error.status_code)
        except anthropic.APITimeoutError, TimeoutError:
            kind = "timeout"
        except anthropic.APIConnectionError:
            kind = "unreachable"
        except anthropic.AnthropicError, ValueError, TypeError:
            kind = "bad_response"
        # Raised outside the handlers, so that the SDK's exception is not its context: its message
        # can quote the body, and the request it holds carries the key.
        if kind is not None:
            raise ProviderError(kind, usage=billed)
        return _reply(message)

    async def check(self, model: str | None = None) -> bool | None:
        if not self._has_key:
            raise ProviderError("auth")
        await self._checked(
            lambda: self._client.models.list(
                limit=1, timeout=CHECK_TIMEOUT_S, extra_headers=self._headers
            )
        )
        if model is None:
            return None
        try:
            await self._checked(
                lambda: self._client.models.retrieve(
                    model, timeout=CHECK_TIMEOUT_S, extra_headers=self._headers
                )
            )
        except ProviderError as error:
            # The list answered, so the address and the key are right: a 404 here is the model.
            if error.status == 404:
                return False
            raise
        return True

    async def _checked(self, call: Callable[[], Awaitable[object]]) -> None:
        kind: ErrorKind | None = None
        status: int | None = None
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                await call()
        except anthropic.APIStatusError as error:
            status = error.status_code
            kind = kind_for_status(status)
        except anthropic.APITimeoutError, TimeoutError:
            kind = "timeout"
        except anthropic.APIConnectionError:
            kind = "unreachable"
        except anthropic.AnthropicError, ValueError, TypeError:
            kind = "bad_response"
        # Outside the handlers, as in `complete`.
        if kind is not None:
            raise ProviderError(kind, status=status)

    async def aclose(self) -> None:
        await self._client.close()


def _messages(request: ModelRequest) -> list[MessageParam]:
    if not request.turns:
        return [{"role": "user", "content": request.data}]
    talk = conversation(request)
    # The data stays the same for the whole conversation and each turn adds to the end, so
    # with a breakpoint after the data and one after the newest question, each turn after the
    # first reads all before it from the cache: with the system block's, three of the four the
    # API allows.
    marked = {(0, 0), (len(talk) - 1, len(talk[-1][1]) - 1)}
    messages: list[MessageParam] = []
    for at, (role, parts) in enumerate(talk):
        blocks: list[TextBlockParam] = []
        for place, part in enumerate(parts):
            block: TextBlockParam = {"type": "text", "text": part}
            if (at, place) in marked:
                block["cache_control"] = {"type": "ephemeral"}
            blocks.append(block)
        if role == "user":
            messages.append({"role": "user", "content": blocks})
        else:
            messages.append({"role": "assistant", "content": blocks})
    return messages


def _reply(message: object) -> ModelReply:
    if not isinstance(message, Message):
        raise ProviderError("bad_response")
    try:
        raw_usage = message.usage
        usage = Usage(
            input_tokens=token_count(raw_usage.input_tokens),
            output_tokens=token_count(raw_usage.output_tokens),
            cache_read_tokens=token_count(raw_usage.cache_read_input_tokens),
            cache_write_tokens=token_count(raw_usage.cache_creation_input_tokens),
        )
        blocks = message.content
        if not isinstance(blocks, list):
            raise ProviderError("bad_response", usage=usage)
        text = "".join(
            block.text
            for block in blocks
            if isinstance(block, TextBlock) and isinstance(block.text, str)
        )
    except AttributeError:
        raise ProviderError("bad_response") from None
    return ModelReply(text=text, usage=usage, stop=_STOPS.get(message.stop_reason, "done"))
