"""What the fake model providers share: a script of replies, a record of requests, and a local
Uvicorn server, so that the SDKs reach them over real HTTP through nothing but their base URL.

Every reply here is synthetic.
"""

import asyncio
import contextlib
import json
import re
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

import uvicorn

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


@dataclass(frozen=True)
class Verdicts:
    """The model's answer, as the JSON object `{"verdicts": [...]}`."""

    verdicts: list[dict[str, Any]]


@dataclass(frozen=True)
class RawText:
    """The model's answer, exactly this text."""

    text: str


@dataclass(frozen=True)
class Status:
    """An HTTP status with this body in place of a model reply; a JSON error when no body."""

    code: int
    body: str | None = None


@dataclass(frozen=True)
class Delay:
    """Wait this long, or until the client leaves, then send the reply."""

    seconds: float
    reply: Reply | None = None


@dataclass(frozen=True)
class WithUsage:
    """A reply whose usage has these fields, in the provider's own names, merged in."""

    reply: Reply | None
    usage: Mapping[str, Any]


@dataclass(frozen=True)
class Refusal:
    pass


@dataclass(frozen=True)
class Truncated:
    pass


@dataclass(frozen=True)
class Filtered:
    """An answer the provider's content filter stopped."""


@dataclass(frozen=True)
class Redirect:
    """A 307 to this address."""

    location: str


@dataclass(frozen=True)
class Trickle:
    """The reply's body a byte at a time, this long apart, so that no single read waits long."""

    interval: float
    reply: Reply | None = None


type Reply = (
    Verdicts
    | RawText
    | Status
    | Delay
    | WithUsage
    | Refusal
    | Truncated
    | Filtered
    | Redirect
    | Trickle
)


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    # Lower-case names, as HTTP has them.
    headers: dict[str, str]
    json: Any


@dataclass
class Answer:
    """A provider's answer to one request: a model reply, or a status and a body."""

    text: str | None = None
    stop: str = "done"
    usage: dict[str, Any] = field(default_factory=dict)
    status: int = 200
    body: bytes | None = None
    content_type: str = "application/json"
    headers: list[tuple[bytes, bytes]] = field(default_factory=list)
    trickle: float = 0


# A group is labelled `g<N>`. The labels are read from the data section's groups when it is a
# triage request's JSON, since other strings in it (a topic such as "Topic g2") can look like
# one; any other text is searched for them.
_GROUP = re.compile(r"\bg\d+\b")


def group_ids(data: str) -> list[str]:
    try:
        document = json.loads(data)
    except ValueError:
        document = None
    if isinstance(document, dict) and isinstance(document.get("groups"), list):
        return [
            group["id"]
            for group in document["groups"]
            if isinstance(group, dict) and isinstance(group.get("id"), str)
        ]
    return list(dict.fromkeys(_GROUP.findall(data)))


# How a tidy-up's request is told from triage's: the first words of its instructions.
_TIDY = b"You are the tidy-up step of Panoptes"
NO_MERGES = json.dumps({"merges": []})
# And a story's, which by default the model words as related.
_STORY = b"You are the storyteller of Panoptes"
STORY_WORDS = json.dumps(
    {"title": "A synthetic story", "cause": "A synthetic shared cause.", "related": True}
)


def default_verdicts(data: str) -> str:
    return json.dumps(
        {
            "verdicts": [
                {
                    "group": group,
                    "severity": "digest",
                    "summary": "A synthetic problem.",
                    "cause": "A synthetic cause.",
                    "next_step": "A synthetic next step.",
                    "action": "none",
                    "action_reason": "A synthetic reason.",
                    # One of its own for each group, so that nothing is related unless a test
                    # says so.
                    "topic": f"Synthetic topic {group}",
                }
                for group in group_ids(data)
            ]
        }
    )


class FakeProvider:
    """A provider's HTTP API in memory. A subclass reads the user's text from a request and
    renders an `Answer` in the provider's own shape."""

    path: str
    # The models `GET /models` lists and `GET /models/{id}` finds; a test may change them.
    default_models: tuple[str, ...] = ()

    def __init__(self) -> None:
        self.models: list[str] = list(self.default_models)
        self.requests: list[RecordedRequest] = []
        self._script: deque[Reply] = deque()
        # The topic tidy-up's requests and replies are kept apart from triage's, so that a pass
        # that tidies its topics leaves a test's script and its count of requests as they were.
        self.tidy_requests: list[RecordedRequest] = []
        self._tidy_script: deque[Reply] = deque()
        # And so are a story's.
        self.story_requests: list[RecordedRequest] = []
        self._story_script: deque[Reply] = deque()
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None
        self.base_url = ""

    def script(self, *replies: Reply) -> None:
        self._script.extend(replies)

    def script_tidy(self, *replies: Reply) -> None:
        self._tidy_script.extend(replies)

    def script_story(self, *replies: Reply) -> None:
        self._story_script.extend(replies)

    def data_of(self, body: Any) -> str:
        raise NotImplementedError

    def turns_of(self, body: Any) -> list[tuple[str, str]]:
        raise NotImplementedError

    def render(self, answer: Answer, body: Any) -> bytes:
        raise NotImplementedError

    def error_body(self, code: int) -> bytes:
        raise NotImplementedError

    def models_body(self) -> bytes:
        raise NotImplementedError

    def model_body(self, model: str) -> bytes:
        raise NotImplementedError

    def url_for(self, port: int) -> str:
        return f"http://127.0.0.1:{port}"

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
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.base_url = self.url_for(port)

    async def stop(self) -> None:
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
        body = json.loads(raw) if raw else None
        tidying = _TIDY in raw
        telling = _STORY in raw
        (
            self.tidy_requests if tidying else self.story_requests if telling else self.requests
        ).append(
            RecordedRequest(
                method=scope["method"],
                path=scope["path"],
                headers={k.decode().lower(): v.decode() for k, v in scope["headers"]},
                json=body,
            )
        )
        script = self._tidy_script if tidying else self._story_script if telling else self._script
        reply = script.popleft() if script else None
        if tidying and reply is None:
            answer: Answer | None = Answer(text=NO_MERGES)
        elif telling and reply is None:
            answer = Answer(text=STORY_WORDS)
        elif scope["method"] == "GET" and scope["path"].endswith("/models"):
            answer = (
                await self._answer(reply, body, receive)
                if reply is not None
                else Answer(body=self.models_body())
            )
        elif scope["method"] == "GET" and "/models/" in scope["path"]:
            model = scope["path"].rsplit("/", 1)[1]
            if reply is not None:
                answer = await self._answer(reply, body, receive)
            elif model in self.models:
                answer = Answer(body=self.model_body(model))
            else:
                answer = Answer(status=404, body=self.error_body(404))
        else:
            answer = await self._answer(reply, body, receive)
        if answer is None:
            return
        payload = answer.body if answer.body is not None else self.render(answer, body)
        await send(
            {
                "type": "http.response.start",
                "status": answer.status,
                "headers": [(b"content-type", answer.content_type.encode()), *answer.headers],
            }
        )
        if not answer.trickle:
            await send({"type": "http.response.body", "body": payload})
            return
        gone = asyncio.create_task(_disconnected(receive))
        try:
            for index in range(len(payload)):
                if gone.done():
                    return
                piece = payload[index : index + 1]
                await send({"type": "http.response.body", "body": piece, "more_body": True})
                await asyncio.sleep(answer.trickle)
            await send({"type": "http.response.body", "body": b""})
        finally:
            gone.cancel()

    async def _answer(self, reply: Reply | None, body: Any, receive: Receive) -> Answer | None:
        match reply:
            case None:
                return Answer(text=default_verdicts(self.data_of(body)))
            case Verdicts(verdicts):
                return Answer(text=json.dumps({"verdicts": verdicts}))
            case RawText(text):
                return Answer(text=text)
            case Status(code, None):
                return Answer(status=code, body=self.error_body(code))
            case Status(code, str() as text):
                return Answer(status=code, body=text.encode(), content_type="text/html")
            case Delay(seconds, inner):
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(_disconnected(receive), seconds)
                    return None
                return await self._answer(inner, body, receive)
            case WithUsage(inner, usage):
                answer = await self._answer(inner, body, receive)
                assert answer is not None
                answer.usage.update(usage)
                return answer
            case Refusal():
                return Answer(text="", stop="refused")
            case Truncated():
                return Answer(text='{"verdicts": [{"group": "g', stop="truncated")
            case Filtered():
                return Answer(text="", stop="filtered")
            case Redirect(location):
                return Answer(status=307, body=b"", headers=[(b"location", location.encode())])
            case Trickle(interval, inner):
                answer = await self._answer(inner, body, receive)
                assert answer is not None
                answer.trickle = interval
                return answer
        raise AssertionError(reply)


async def _disconnected(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass
