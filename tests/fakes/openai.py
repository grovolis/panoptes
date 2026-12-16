"""A fake OpenAI-compatible API: `POST /v1/chat/completions` and `GET /v1/models`."""

import json
from typing import Any

from fakes.server import Answer, FakeProvider

_FINISH = {"done": "stop", "truncated": "length", "refused": "stop", "filtered": "content_filter"}


class FakeOpenAI(FakeProvider):
    default_models = ("gpt-synthetic-1",)

    def url_for(self, port: int) -> str:
        return f"http://127.0.0.1:{port}/v1"

    def data_of(self, body: Any) -> str:
        return self._said(body)[0][1]

    def turns_of(self, body: Any) -> list[tuple[str, str]]:
        """The conversation after the data section, as (owner or model, text)."""
        return self._said(body)[1:]

    def _said(self, body: Any) -> list[tuple[str, str]]:
        said: list[tuple[str, str]] = []
        for message in body["messages"]:
            if message["role"] == "system":
                continue
            content = message["content"]
            parts = [content] if isinstance(content, str) else [p["text"] for p in content]
            said += [("owner" if message["role"] == "user" else "model", p) for p in parts]
        return said

    def render(self, answer: Answer, body: Any) -> bytes:
        usage: dict[str, Any] = {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160}
        usage.update(answer.usage)
        refused = answer.stop == "refused"
        message = {
            "role": "assistant",
            "content": None if refused else answer.text,
            "refusal": "I cannot help with that." if refused else None,
        }
        return json.dumps(
            {
                "id": "chatcmpl-synthetic",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {"index": 0, "message": message, "finish_reason": _FINISH[answer.stop]}
                ],
                "usage": usage,
            }
        ).encode()

    def error_body(self, code: int) -> bytes:
        return json.dumps(
            {"error": {"message": "A synthetic error.", "type": "error", "code": None}}
        ).encode()

    def _model(self, model: str) -> dict[str, Any]:
        return {"id": model, "object": "model", "created": 0, "owned_by": "synthetic"}

    def models_body(self) -> bytes:
        return json.dumps(
            {"object": "list", "data": [self._model(m) for m in self.models]}
        ).encode()

    def model_body(self, model: str) -> bytes:
        return json.dumps(self._model(model)).encode()
