"""A fake Docker Engine API for tests: containers in memory, served with Docker's own framing.

Every name, image and id here is synthetic.
"""

import asyncio
import contextlib
import errno
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, MutableMapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import parse_qs

import httpx

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

NEVER = "0001-01-01T00:00:00Z"
# Real daemons send a chunk of the body at a time; so does the fake, so that a reader which
# holds a whole response shows up in memory measurements.
CHUNK = 64 * 1024
# Docker's own size for one partial message of a long line.
PARTIAL = 16 * 1024
TransportFailure = Literal["refuse", "permission_denied", "connect_timeout", "reset"]


def docker_ts(ts_ns: int) -> str:
    """Docker's own rendering of a time: RFC 3339 in UTC with all nine digits of nanoseconds."""
    seconds, nanos = divmod(ts_ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{nanos:09d}Z"


@dataclass
class FakeContainer:
    id: str
    name: str
    image: str = "example/app:1.0"
    image_id: str = "sha256:" + "ab" * 32
    labels: dict[str, str] = field(default_factory=dict)
    created: str = "2026-01-02T03:04:05.123456789Z"
    status: str = "running"
    health: str | None = None
    restart_count: int = 0
    oom_killed: bool = False
    exit_code: int = 0
    finished_at: str = NEVER
    # Docker's own start time for the container, which a restart of the daemon or a reboot of the
    # host moves for every container at once.
    started_at: str = "2026-01-02T03:04:06.000000000Z"
    log_driver: str = "json-file"
    tty: bool = False
    # As Docker gives it in an inspection, which the agent leaves out.
    env: list[str] = field(default_factory=lambda: ["PATH=/usr/bin", "TZ=UTC"])
    lines: list[tuple[int, bool, bytes]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "Names": [f"/{self.name}"],
            "Image": self.image,
            "ImageID": self.image_id,
            "Labels": self.labels,
            "State": self.status,
        }

    def inspect(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "Status": self.status,
            "Running": self.status == "running",
            "OOMKilled": self.oom_killed,
            "ExitCode": self.exit_code,
            "StartedAt": self.started_at,
            "FinishedAt": self.finished_at,
        }
        if self.health is not None:
            state["Health"] = {"Status": self.health, "FailingStreak": 0, "Log": []}
        return {
            "Id": self.id,
            "Name": f"/{self.name}",
            "Created": self.created,
            "Image": self.image_id,
            "RestartCount": self.restart_count,
            "State": state,
            "Config": {
                "Image": self.image,
                "Labels": self.labels,
                "Tty": self.tty,
                "Env": self.env,
            },
            "HostConfig": {"LogConfig": {"Type": self.log_driver, "Config": {}}},
        }


def _parse_since(value: str) -> int:
    seconds, _, fraction = value.partition(".")
    return int(seconds) * 1_000_000_000 + int(fraction.ljust(9, "0")[:9] or 0)


@dataclass
class FakeDocker:
    containers: dict[str, FakeContainer] = field(default_factory=dict)
    host_name: str = "fakehost"
    requests: list[tuple[str, str]] = field(default_factory=list)
    transport_failure: TransportFailure | None = None
    # Answer every request with this status instead.
    fail_status: int | None = None
    # Seconds to wait before each chunk of a log body.
    slow: float = 0.0
    # Remove a container when its logs are asked for, as if it went between inspection and read.
    remove_before_logs: bool = False
    # Docker names its API version in an Api-Version header on every reply.
    api_version: str | None = None
    # What `/info` says of the daemon and the host's kernel; None leaves the key out.
    server_version: str | None = "1.0.0"
    kernel_version: str | None = "6.0.0-test"
    # Answer `/info` alone with this status, as a socket proxy that does not allow it.
    info_status: int | None = None

    def add(self, container: FakeContainer) -> FakeContainer:
        self.containers[container.id] = container
        return container

    async def app(self, scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["type"] == "http"
        method: str = scope["method"]
        path: str = scope["path"]
        query = scope["query_string"].decode()
        self.requests.append((method, f"{path}?{query}" if query else path))
        if self.api_version is not None:
            send = _with_header(send, b"api-version", self.api_version.encode())
        if method != "GET":
            await _json(send, 405, {"message": "method not allowed"})
        elif self.fail_status is not None:
            await _json(send, self.fail_status, {"message": "synthetic failure"})
        elif path == "/info" and self.info_status is not None:
            await _json(send, self.info_status, {"message": "synthetic failure"})
        elif path == "/info":
            info: dict[str, Any] = {"Name": self.host_name, "Containers": len(self.containers)}
            if self.server_version is not None:
                info["ServerVersion"] = self.server_version
            if self.kernel_version is not None:
                info["KernelVersion"] = self.kernel_version
            await _json(send, 200, info)
        elif path == "/containers/json":
            await _json(send, 200, [c.summary() for c in self.containers.values()])
        elif match := re.fullmatch(r"/containers/([^/]+)/(json|logs)", path):
            if match[2] == "logs" and self.remove_before_logs:
                self.containers.pop(match[1], None)
            container = self.containers.get(match[1])
            if container is None:
                await _json(send, 404, {"message": f"No such container: {match[1]}"})
            elif match[2] == "json":
                await _json(send, 200, container.inspect())
            else:
                await self._logs(send, container, parse_qs(query))
        else:
            await _json(send, 404, {"message": "page not found"})

    async def _logs(
        self, send: Send, container: FakeContainer, query: dict[str, list[str]]
    ) -> None:
        assert query.get("timestamps") == ["1"]
        # Docker keeps a line stamped exactly at `since`, and at `until`; the reader has to drop
        # the one at `since` itself.
        since_ns = _parse_since(query.get("since", ["0"])[0])
        until = query.get("until")
        until_ns = _parse_since(until[0]) if until else None
        tail = query.get("tail", ["all"])[0]
        content_type = "raw-stream" if container.tty else "multiplexed-stream"
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", f"application/vnd.docker.{content_type}".encode())],
            }
        )
        wanted = {False: query.get("stdout") == ["1"], True: query.get("stderr") == ["1"]}
        assert wanted[False] or wanted[True]
        # In the order they were stored, which is not timestamp order across the two streams.
        entries = [(*e, 0) for e in container.lines if container.tty or wanted[e[1]]]
        if tail != "all":
            # As Docker's json-file driver does: the tail of the whole log first, then the range,
            # with each part of a long line counted as an entry, so the tail can start inside one.
            room = int(tail)
            start = len(entries)
            while start > 0 and room > 0:
                parts = _parts(entries[start - 1][2])
                start -= 1
                if parts > room:
                    entries[start] = (*entries[start][:3], parts - room)
                room -= parts
            entries = entries[start:]
        for ts_ns, stderr, payload, skip in entries:
            if ts_ns < since_ns or (until_ns is not None and ts_ns > until_ns):
                continue
            prefix = docker_ts(ts_ns).encode() + b" "
            for piece in _framed(prefix, payload, stderr, container.tty, skip):
                if self.slow:
                    await asyncio.sleep(self.slow)
                await send({"type": "http.response.body", "body": piece, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})


def _parts(payload: bytes) -> int:
    return max(-(-len(payload) // PARTIAL), 1)


def _framed(
    prefix: bytes, payload: bytes, stderr: bool, tty: bool, skip: int = 0
) -> Iterator[bytes]:
    """One log entry as Docker sends it, a chunk at a time, never copying the payload whole.

    Docker stores a line longer than 16 KiB as several partial messages and sends each behind the
    same timestamp, in a frame of its own unless there is a terminal; only the last ends the line.
    The first `skip` parts are left out, as when a tail starts inside the line.
    """
    if tty:
        # No frames, so the repeated timestamps sit inside the line.
        for start in range(skip * PARTIAL, max(len(payload), 1), PARTIAL):
            yield prefix
            yield payload[start : start + PARTIAL]
        yield b"\n"
        return
    starts = range(skip * PARTIAL, len(payload), PARTIAL) if payload else range(1)
    for start in starts:
        piece = payload[start : start + PARTIAL]
        last = start + PARTIAL >= len(payload)
        size = len(prefix) + len(piece) + last
        yield bytes([2 if stderr else 1, 0, 0, 0]) + size.to_bytes(4, "big") + prefix
        yield piece
        if last:
            yield b"\n"


def _with_header(send: Send, name: bytes, value: bytes) -> Send:
    async def sending(message: Message) -> None:
        if message["type"] == "http.response.start":
            message = {**message, "headers": [*message.get("headers", []), (name, value)]}
        await send(message)

    return sending


async def _json(send: Send, status: int, body: object) -> None:
    data = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": data, "more_body": False})


class StreamingASGITransport(httpx.AsyncBaseTransport):
    """Run an ASGI app and hand its body over a chunk at a time, as a socket would.

    httpx's own ASGITransport collects the whole body before returning, which would hide a reader
    that holds a whole response. This one also honours the client's read time-out, and fails at
    the transport the way an unreachable daemon does.
    """

    def __init__(self, fake: FakeDocker) -> None:
        self.fake = fake

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._fail_if_told(request)
        timeout = request.extensions.get("timeout", {}).get("read")
        queue: asyncio.Queue[Message | BaseException] = asyncio.Queue(maxsize=1)
        scope = {
            "type": "http",
            "method": request.method,
            "path": request.url.path,
            "query_string": request.url.query,
            "headers": [(k.lower(), v) for k, v in request.headers.raw],
        }

        async def receive() -> Message:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: Message) -> None:
            await queue.put(message)

        async def run() -> None:
            try:
                await self.fake.app(scope, receive, send)
            except Exception as exc:  # handed to the reader, which raises it
                await queue.put(exc)

        task = asyncio.create_task(run())
        start = await _next(queue, timeout, request)
        assert start["type"] == "http.response.start"
        return httpx.Response(
            start["status"],
            headers=start.get("headers", []),
            stream=_Body(queue, task, timeout, request),
            request=request,
        )

    def _fail_if_told(self, request: httpx.Request) -> None:
        failure = self.fake.transport_failure
        if failure is None:
            return
        self.fake.requests.append((request.method, request.url.path))
        if failure == "connect_timeout":
            raise httpx.ConnectTimeout("timed out", request=request)
        if failure == "reset":
            raise httpx.ReadError("connection reset", request=request)
        cause = (
            ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
            if failure == "refuse"
            else PermissionError(errno.EACCES, "Permission denied")
        )
        raise httpx.ConnectError(str(cause), request=request) from cause


async def _next(
    queue: asyncio.Queue[Message | BaseException],
    read_timeout: float | None,
    request: httpx.Request,
) -> Message:
    try:
        async with asyncio.timeout(read_timeout):
            item = await queue.get()
    except TimeoutError:
        raise httpx.ReadTimeout("timed out", request=request) from None
    if isinstance(item, BaseException):
        raise item
    return item


class _Body(httpx.AsyncByteStream):
    def __init__(
        self,
        queue: asyncio.Queue[Message | BaseException],
        task: asyncio.Task[None],
        timeout: float | None,
        request: httpx.Request,
    ) -> None:
        self._queue = queue
        self._task = task
        self._timeout = timeout
        self._request = request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            message = await _next(self._queue, self._timeout, self._request)
            if body := message.get("body", b""):
                yield body
            if not message.get("more_body", False):
                return

    async def aclose(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


def client_for(fake: FakeDocker, *, read_timeout: float = 30.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=StreamingASGITransport(fake),
        base_url="http://docker",
        timeout=httpx.Timeout(read_timeout, connect=5.0),
    )
