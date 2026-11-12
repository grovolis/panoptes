"""Anthropic's Messages API through its SDK, with structured output and the fixed part cached."""

from typing import Any, Literal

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
    ModelReply,
    ModelRequest,
    ProviderError,
    Stop,
    Usage,
    kind_for_status,
    token_count,
)

# Only triage calls a provider so far, and it needs a short verdict rather than deliberation.
_EFFORT: Literal["low"] = "low"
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
        user: MessageParam = {"role": "user", "content": request.data}
        output: OutputConfigParam = {
            "format": {"type": "json_schema", "schema": dict(request.schema)},
            "effort": _EFFORT,
        }
        try:
            message = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_tokens,
                system=[system],
                messages=[user],
                output_config=output,
                timeout=request.timeout_s,
                extra_headers=self._headers,
            )
        # From None throughout: the SDK's messages can quote the response body.
        except anthropic.APIStatusError as error:
            raise ProviderError(kind_for_status(error.status_code)) from None
        except anthropic.APITimeoutError:
            raise ProviderError("timeout") from None
        except anthropic.APIConnectionError:
            raise ProviderError("unreachable") from None
        except anthropic.AnthropicError, ValueError, TypeError:
            raise ProviderError("bad_response") from None
        return _reply(message)

    async def aclose(self) -> None:
        await self._client.close()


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
