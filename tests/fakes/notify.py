"""Fake notification channels on localhost: a webhook for Apprise's `json://` and `form://`, and
an SMTP server for `mailto://`. Each records what it was sent and can be made to refuse."""

import asyncio
import contextlib
import json
import logging
import socket
from collections import deque
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from typing import Any
from urllib.parse import parse_qsl

import uvicorn
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, AuthResult, Envelope, LoginPassword, Session

# The server's own log of each conversation, which would bury what a test reads at DEBUG.
logging.getLogger("mail.log").setLevel(logging.WARNING)

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class Posted:
    path: str
    headers: dict[str, str]
    # The JSON object or the form's fields.
    body: dict[str, Any]


@dataclass(frozen=True)
class Pinged:
    path: str
    query: str
    headers: dict[str, str]
    body: bytes


class FakeWebhook:
    """Records each post as an Apprise channel would make it, and each `GET` as a heartbeat's
    ping, answering both with the statuses it is given."""

    def __init__(self) -> None:
        self.posts: list[Posted] = []
        self.pings: list[Pinged] = []
        # How long each answer is held back, for a monitor that does not answer in time.
        self.delay = 0.0
        self._stopping = asyncio.Event()
        self._statuses: deque[int] = deque()
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self.port = 0

    def answer(self, *statuses: int) -> None:
        """Answer the next requests with these statuses, then 200 again."""
        self._statuses.extend(statuses)

    def url(self, scheme: str = "json", login: str = "") -> str:
        return f"{scheme}://{login}127.0.0.1:{self.port}/hook"

    async def start(self) -> None:
        config = uvicorn.Config(
            self._app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="off",
            interface="asgi3",
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._stopping.set()
        if self._server is not None and self._task is not None:
            self._server.should_exit = True
            self._server.force_exit = True
            await self._task

    async def _app(self, scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["type"] == "http"
        chunks = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        raw = b"".join(chunks)
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if scope["method"] == "GET":
            # On arrival, so that a ping the caller gave up on is still seen.
            self.pings.append(Pinged(scope["path"], scope["query_string"].decode(), headers, raw))
        if self.delay:
            # Cut short by stop, so that no answer is left waiting when the test ends.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self.delay)
        if scope["method"] == "GET":
            await self._answer(send)
            return
        if headers.get("content-type", "").startswith("application/json"):
            body = json.loads(raw)
        else:
            body = dict(parse_qsl(raw.decode()))
        self.posts.append(Posted(scope["path"], headers, body))
        await self._answer(send)

    async def _answer(self, send: Send) -> None:
        status = self._statuses.popleft() if self._statuses else 200
        answer = [(b"content-type", b"text/plain")]
        if 300 <= status < 400:
            answer.append((b"location", b"/elsewhere"))
        await send({"type": "http.response.start", "status": status, "headers": answer})
        await send({"type": "http.response.body", "body": b"synthetic answer"})


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


class FakeSmtp:
    """An SMTP server that takes mail without signing in, unless told to refuse it. Given a
    login, it takes mail only after that user signs in with that password, over plain text."""

    def __init__(self, login: tuple[str, str] | None = None) -> None:
        self.messages: list[EmailMessage] = []
        self.refuse = False
        self.port = free_port()
        self._login = login
        auth: dict[str, Any] = {}
        if login is not None:
            # Not `auth_required`, which warns on every connection without TLS; a message from
            # a client that has not signed in is refused in `handle_DATA` instead.
            auth = {"authenticator": self._authenticate, "auth_require_tls": False}
        self._controller = Controller(self, hostname="127.0.0.1", port=self.port, **auth)

    def _authenticate(
        self, server: SMTP, session: Session, envelope: Envelope, mechanism: str, data: Any
    ) -> AuthResult:
        given = None
        if isinstance(data, LoginPassword):
            given = (data.login.decode(), data.password.decode())
        return AuthResult(success=given is not None and given == self._login)

    def url(self, login: str = "") -> str:
        return (
            f"mailto://{login}127.0.0.1:{self.port}/?smtp=127.0.0.1&mode=insecure"
            "&from=hub@example.org&to=owner@example.org"
        )

    def start(self) -> None:
        self._controller.start()

    def stop(self) -> None:
        self._controller.stop()

    async def handle_DATA(self, server: SMTP, session: Session, envelope: Envelope) -> str:
        if self.refuse:
            return "554 Synthetic refusal"
        if self._login is not None and not session.authenticated:
            return "530 Synthetic refusal: sign in first"
        content = envelope.content
        assert isinstance(content, bytes)
        parsed = message_from_bytes(content, policy=policy.default)
        assert isinstance(parsed, EmailMessage)
        self.messages.append(parsed)
        return "250 OK"
