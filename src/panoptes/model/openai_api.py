"""Any OpenAI-compatible Chat Completions API through OpenAI's SDK, asking for structured output
as strictly as the job's capability allows."""

import math
from decimal import Decimal
from typing import Any

import openai
from openai import Omit
from openai.types.chat import ChatCompletion

from panoptes.model.base import (
    ModelReply,
    ModelRequest,
    ProviderError,
    Stop,
    Usage,
    kind_for_status,
    token_count,
)
from panoptes.model.presets import AuthStyle, Capability

# The SDK insists on a key; this one is never sent, since every request omits the header it
# would go in.
_UNSENT = "unsent"


class OpenAIProvider:
    def __init__(
        self, *, base_url: str, key: str | None, auth: AuthStyle, capability: Capability
    ) -> None:
        self.base_url = base_url
        self.capability: Capability = capability
        if not key:
            auth = "none"
        self.auth: AuthStyle = auth
        default_headers = {"api-key": key} if auth == "api_key_header" and key else None
        self._client = openai.AsyncOpenAI(
            api_key=key if auth == "bearer" and key else _UNSENT,
            base_url=base_url,
            max_retries=0,
            # Set apart from the per-request headers, which the SDK logs at debug level.
            default_headers=default_headers,
        )
        # Nothing the SDK reads from the environment (an organisation, a project) is meant for
        # whichever server this is.
        self._headers: dict[str, Any] = {"OpenAI-Organization": Omit(), "OpenAI-Project": Omit()}
        if auth != "bearer":
            self._headers["Authorization"] = Omit()

    async def complete(self, request: ModelRequest) -> ModelReply:
        extra: dict[str, Any] = {}
        if self.capability == "json_schema":
            extra["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "triage", "strict": True, "schema": dict(request.schema)},
            }
        elif self.capability == "json_object":
            extra["response_format"] = {"type": "json_object"}
        try:
            completion = await self._client.chat.completions.create(
                model=request.model,
                messages=[
                    {"role": "system", "content": request.fixed},
                    {"role": "user", "content": request.data},
                ],
                max_completion_tokens=request.max_tokens,
                timeout=request.timeout_s,
                extra_headers=self._headers,
                **extra,
            )
        # From None throughout: the SDK's messages can quote the response body.
        except openai.APIStatusError as error:
            raise ProviderError(kind_for_status(error.status_code)) from None
        except openai.APITimeoutError:
            raise ProviderError("timeout") from None
        except openai.APIConnectionError:
            raise ProviderError("unreachable") from None
        except openai.OpenAIError, ValueError, TypeError:
            raise ProviderError("bad_response") from None
        return _reply(completion)

    async def aclose(self) -> None:
        await self._client.close()


def _cost(value: object) -> Decimal | None:
    # OpenRouter reports what a request cost; anything else that is not plainly an amount is
    # left to the price table.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return Decimal(str(value))


def _usage(raw: Any) -> Usage:
    if raw is None:
        return Usage(input_tokens=0, output_tokens=0)
    details = getattr(raw, "prompt_tokens_details", None)
    cached = token_count(getattr(details, "cached_tokens", None))
    prompt = token_count(getattr(raw, "prompt_tokens", None))
    return Usage(
        # OpenAI counts cached tokens within the prompt's.
        input_tokens=max(prompt - cached, 0),
        output_tokens=token_count(getattr(raw, "completion_tokens", None)),
        cache_read_tokens=cached,
        reported_cost_usd=_cost(getattr(raw, "cost", None)),
    )


def _reply(completion: object) -> ModelReply:
    if not isinstance(completion, ChatCompletion):
        raise ProviderError("bad_response")
    usage = _usage(getattr(completion, "usage", None))
    choices = getattr(completion, "choices", None)
    if not isinstance(choices, list) or not choices:
        raise ProviderError("bad_response", usage=usage)
    choice = choices[0]
    message = getattr(choice, "message", None)
    refusal = getattr(message, "refusal", None)
    content = getattr(message, "content", None)
    if refusal:
        return ModelReply(text="", usage=usage, stop="refused")
    if not isinstance(content, str | None):
        raise ProviderError("bad_response", usage=usage)
    stop: Stop = "truncated" if getattr(choice, "finish_reason", None) == "length" else "done"
    return ModelReply(text=content or "", usage=usage, stop=stop)
