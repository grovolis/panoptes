"""A fake Anthropic API: `POST /v1/messages`, `GET /v1/models` and `GET /v1/models/{id}`, in the
shapes the SDK reads."""

import json
from typing import Any

from fakes.server import Answer, FakeProvider

_STOPS = {
    "done": "end_turn",
    "truncated": "max_tokens",
    "refused": "refusal",
    "filtered": "refusal",
}
_ERRORS = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    429: "rate_limit_error",
    529: "overloaded_error",
}


def _parts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    return [block.get("text", "") for block in content]


class FakeAnthropic(FakeProvider):
    default_models = ("claude-synthetic-1",)

    def data_of(self, body: Any) -> str:
        return _parts(body["messages"][0]["content"])[0]

    def turns_of(self, body: Any) -> list[tuple[str, str]]:
        """The conversation after the data section, as (owner or model, text)."""
        turns = [
            ("owner" if message["role"] == "user" else "model", part)
            for message in body["messages"]
            for part in _parts(message["content"])
        ]
        return turns[1:]

    def render(self, answer: Answer, body: Any) -> bytes:
        usage = {
            "input_tokens": 120,
            "output_tokens": 40,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
        usage.update(answer.usage)
        content = [{"type": "text", "text": answer.text}] if answer.text else []
        return json.dumps(
            {
                "id": "msg_synthetic",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": _STOPS[answer.stop],
                "stop_sequence": None,
                "usage": usage,
            }
        ).encode()

    def error_body(self, code: int) -> bytes:
        kind = _ERRORS.get(code, "api_error")
        return json.dumps(
            {"type": "error", "error": {"type": kind, "message": "A synthetic error."}}
        ).encode()

    def _model(self, model: str) -> dict[str, Any]:
        return {
            "type": "model",
            "id": model,
            "display_name": "Synthetic",
            "created_at": "2026-01-01T00:00:00Z",
        }

    def models_body(self) -> bytes:
        data = [self._model(model) for model in self.models]
        first = data[0]["id"] if data else None
        last = data[-1]["id"] if data else None
        return json.dumps(
            {"data": data, "has_more": False, "first_id": first, "last_id": last}
        ).encode()

    def model_body(self, model: str) -> bytes:
        return json.dumps(self._model(model)).encode()
