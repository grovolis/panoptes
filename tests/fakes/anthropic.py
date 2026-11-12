"""A fake Anthropic Messages API: `POST /v1/messages`, in the shape the SDK reads."""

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


class FakeAnthropic(FakeProvider):
    def data_of(self, body: Any) -> str:
        content = body["messages"][0]["content"]
        if isinstance(content, str):
            return content
        return "".join(block.get("text", "") for block in content)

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
