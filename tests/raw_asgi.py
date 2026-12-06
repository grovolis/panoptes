"""Requests sent to an ASGI app with the path exactly as written, which HTTP clients tidy."""

import asyncio
from urllib.parse import unquote

from starlette.types import ASGIApp, Message


async def raw_get(
    app: ASGIApp, raw: str, *, host: str = "test", headers: list[tuple[bytes, bytes]] | None = None
) -> tuple[int, bytes]:
    """The status and body of a GET for `raw`, decoded into `path` as Uvicorn decodes it."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": unquote(raw),
        "raw_path": raw.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", host.encode()), *(headers or [])],
        "client": ("192.0.2.10", 4000),
        "server": ("127.0.0.1", 7268),
    }
    sent: list[Message] = []
    asked = False
    answered = asyncio.Event()

    async def receive() -> Message:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        # The client stays until the answer is whole, as one does.
        await answered.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            answered.set()

    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body
