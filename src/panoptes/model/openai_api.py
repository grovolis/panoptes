"""Any OpenAI-compatible Chat Completions API through OpenAI's SDK, asking for structured output
as strictly as the job's capability allows."""

import asyncio
import math
from decimal import Decimal
from typing import Any

import openai
from openai import Omit
from openai.types.chat import ChatCompletion, ChatCompletionMessageParam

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
            # A redirect would take the key and the body to another address: the SDK's own
            # client follows one, and strips only `Authorization` when the origin changes.
            http_client=openai.DefaultAsyncHttpxClient(follow_redirects=False),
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
        kind: ErrorKind | None = None
        billed: Usage | None = None
        try:
            # The client's time-out applies to each read; the owner's is for the whole request.
            async with asyncio.timeout(request.timeout_s):
                completion = await self._client.chat.completions.create(
                    model=request.model,
                    messages=_messages(request),
                    max_completion_tokens=request.max_tokens,
                    timeout=request.timeout_s,
                    extra_headers=self._headers,
                    **extra,
                )
        except openai.APIStatusError as error:
            kind = kind_for_status(error.status_code)
            billed = billed_for_status(error.status_code)
        except openai.APITimeoutError, TimeoutError:
            kind = "timeout"
        except openai.APIConnectionError:
            kind = "unreachable"
        except openai.OpenAIError, ValueError, TypeError:
            kind = "bad_response"
        # Raised outside the handlers, so that the SDK's exception is not its context: its message
        # can quote the body, and the request it holds carries the key.
        if kind is not None:
            raise ProviderError(kind, usage=billed)
        return _reply(completion)

    async def check(self, model: str | None = None) -> bool | None:
        kind: ErrorKind | None = None
        status: int | None = None
        listed: list[str] = []
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                page = await self._client.models.list(
                    timeout=CHECK_TIMEOUT_S, extra_headers=self._headers
                )
                listed = [entry.id for entry in page.data]
        except openai.APIStatusError as error:
            status = error.status_code
            kind = kind_for_status(status)
        except openai.APITimeoutError, TimeoutError:
            kind = "timeout"
        except openai.APIConnectionError:
            kind = "unreachable"
        except openai.OpenAIError, ValueError, TypeError, AttributeError:
            kind = "bad_response"
        # Outside the handlers, as in `complete`.
        if kind is not None:
            raise ProviderError(kind, status=status)
        if model is None:
            return None
        # Not every server answers for one model, so it is looked for in the list.
        return _tagged(model) in {_tagged(entry) for entry in listed}

    async def aclose(self) -> None:
        await self._client.close()


def _messages(request: ModelRequest) -> list[ChatCompletionMessageParam]:
    messages: list[ChatCompletionMessageParam] = [{"role": "system", "content": request.fixed}]
    for role, parts in conversation(request):
        if role == "assistant":
            messages.append({"role": "assistant", "content": "\n\n".join(parts)})
        elif len(parts) == 1:
            messages.append({"role": "user", "content": parts[0]})
        else:
            # Parts rather than one joined text, so that a server which caches prefixes keeps
            # the data's part from one turn to the next.
            messages.append(
                {"role": "user", "content": [{"type": "text", "text": part} for part in parts]}
            )
    return messages


def _cost(value: object) -> Decimal | None:
    # OpenRouter reports what a request cost; anything else that is not plainly an amount is
    # left to the price table.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return Decimal(str(value))


def _usage(raw: Any) -> Usage | None:
    # A server that reports no usage leaves the reservation as the cost, so that a cap still
    # binds.
    if raw is None:
        return None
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
    # A content filter stopping the answer is the provider declining it too.
    if refusal or getattr(choice, "finish_reason", None) == "content_filter":
        return ModelReply(text="", usage=usage, stop="refused")
    if not isinstance(content, str | None):
        raise ProviderError("bad_response", usage=usage)
    stop: Stop = "truncated" if getattr(choice, "finish_reason", None) == "length" else "done"
    return ModelReply(text=content or "", usage=usage, stop=stop)


def _tagged(model: str) -> str:
    """A model's name with its tag, as Ollama and servers like it name models: one named without a
    tag is its `latest`."""
    return model if ":" in model else f"{model}:latest"
