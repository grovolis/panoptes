"""The agent's HTTP app: the four Docker reads the hub makes, relayed behind the hub's token.

Everything else is answered here and never reaches Docker. A request is parsed strictly, from
the path as it arrived, and the request sent on is rebuilt from what was checked, so that nothing
a caller writes (a dot segment, an escaped slash, a doubled or unknown parameter, a header) can
widen what Docker is asked.
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote_to_bytes

import httpx

from panoptes.agent.protocol import PROTOCOL

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

logger = logging.getLogger(__name__)

DOCKER_UNREACHABLE = "The agent could not reach Docker on its host."
NO_TOKEN = "This agent answers only requests that carry its token."  # noqa: S105  (a sentence)
WRONG_TOKEN = "This agent does not accept that token."  # noqa: S105  (a sentence)
REVOKED = "This agent's token has been revoked."
UNKNOWN_PATH = "The agent does not relay this path."
OTHER_METHOD = "The agent does not relay this method for this path."
REFUSED_REQUEST = "The agent does not relay a request with these parameters or this container."
LOCKED_OUT = "Too many requests from this address failed; try again in ten minutes."
NOT_RECORDED = "The agent could not record the revocation; it refuses the token until it restarts."

MAX_FAILURES = 10
WINDOW_SECONDS = 600.0
LOCKOUT_SECONDS = 600.0
# Bounds the memory an address-hopping caller can make the agent spend on its failures.
MAX_ADDRESSES = 4096
# An address that presented the right token this lately is never locked out by failures from it:
# the hub's own egress address is shared by anything NATed with it, which could otherwise lock
# the hub out with ten bad requests.
VOUCHED_SECONDS = 3600.0
# A container's inspection, read whole so that its environment can be taken out.
MAX_INSPECT_BYTES = 4 * 1024 * 1024

_CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}|[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_BINARY = re.compile(r"[01]")
_TIME = re.compile(r"\d{1,10}(\.\d{1,9})?")
_TAIL = re.compile(r"\d{1,7}|all")
_API_VERSION = re.compile(r"\d{1,3}\.\d{1,3}")
_LIST_PARAMETERS = {"all": _BINARY}
_LOG_PARAMETERS = {
    "stdout": _BINARY,
    "stderr": _BINARY,
    "timestamps": _BINARY,
    "since": _TIME,
    "until": _TIME,
    "tail": _TAIL,
}
_DIGEST = re.compile(r"[0-9a-f]{64}")


class _Refused(Exception):
    def __init__(self, status: int, sentence: str, headers: tuple[tuple[bytes, bytes], ...] = ()):
        self.status = status
        self.sentence = sentence
        self.headers = headers


@dataclass(frozen=True)
class _Route:
    name: str
    method: str
    upstream: str | None = None
    parameters: dict[str, re.Pattern[str]] | None = None


class _Lockout:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._vouched: dict[str, float] = {}

    def vouched(self, address: str) -> None:
        """Remember that the address presented the right token, and lift any lock on it."""
        self._vouched.pop(address, None)
        self._vouched[address] = self._clock()
        self._locked_until.pop(address, None)
        self._failures.pop(address, None)
        if len(self._vouched) > MAX_ADDRESSES:
            del self._vouched[next(iter(self._vouched))]

    def _spared(self, address: str) -> bool:
        at = self._vouched.get(address)
        return at is not None and self._clock() - at < VOUCHED_SECONDS

    def locked(self, address: str) -> bool:
        until = self._locked_until.get(address)
        if until is None:
            return False
        if self._clock() < until:
            return True
        del self._locked_until[address]
        return False

    def failed(self, address: str) -> bool:
        """Count a failure, and say whether it locked the address out."""
        if self._spared(address):
            return False
        now = self._clock()
        failures = self._failures.pop(address, None) or deque()
        while failures and failures[0] <= now - WINDOW_SECONDS:
            failures.popleft()
        failures.append(now)
        if len(failures) >= MAX_FAILURES:
            self._locked_until[address] = now + LOCKOUT_SECONDS
            return True
        # Reinserted, so that the oldest entries are those touched least lately.
        self._failures[address] = failures
        if len(self._failures) > MAX_ADDRESSES:
            del self._failures[next(iter(self._failures))]
        if len(self._locked_until) > MAX_ADDRESSES:
            del self._locked_until[next(iter(self._locked_until))]
        return False


def create_relay(
    upstream: httpx.AsyncClient,
    token: str,
    revoked: Path,
    *,
    clock: Callable[[], float] = time.monotonic,
    version: str,
) -> ASGIApp:
    expected = f"Bearer {token}".encode()
    revoked_digests = _read_revoked(revoked)
    lockout = _Lockout(clock)
    docker_api: list[str | None] = [None]

    def authenticate(scope: Scope) -> bytes:
        address = _address(scope)
        presented = _header(scope, b"authorization")
        right = (
            presented is not None
            and presented.startswith(b"Bearer ")
            and _digest(presented.removeprefix(b"Bearer ")) not in revoked_digests
            and hmac.compare_digest(presented, expected)
        )
        # The right token passes even from a locked address: it has 256 bits, so the lock adds
        # nothing against guessing, and others sharing the hub's address must not lock it out.
        if right and presented is not None:
            lockout.vouched(address)
            return presented.removeprefix(b"Bearer ")
        if lockout.locked(address):
            raise _Refused(429, LOCKED_OUT)
        if (
            presented is not None
            and presented.startswith(b"Bearer ")
            and _digest(presented.removeprefix(b"Bearer ")) in revoked_digests
        ):
            logger.warning("Refused a request from %s: its token has been revoked.", address)
            raise _Refused(403, REVOKED)
        kind = "no token" if presented is None else "wrong token"
        logger.warning("Refused a request from %s: %s.", address, kind)
        if lockout.failed(address):
            logger.warning(
                "Refusing every request from %s for ten minutes after %d failures.",
                address,
                MAX_FAILURES,
            )
        raise _Refused(
            401, NO_TOKEN if presented is None else WRONG_TOKEN, ((b"www-authenticate", b"Bearer"),)
        )

    async def hello(send: Send) -> None:
        body = {"protocol": PROTOCOL, "version": version, "docker_api": docker_api[0]}
        await _json(send, 200, body)

    async def revoke(send: Send, presented: bytes) -> None:
        digest = _digest(presented)
        revoked_digests.add(digest)
        try:
            await asyncio.to_thread(_append_revoked, revoked, digest)
        except OSError as error:
            logger.error(
                "Could not record a revoked token in %s (%s).",
                revoked,
                error.strerror or type(error).__name__,
            )
            await _json(send, 500, {"message": NOT_RECORDED})
            return
        logger.warning("The hub revoked this agent's token; it is refused from now on.")
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def inspect(path: str, send: Send) -> None:
        """A container's inspection without its environment, which the hub never reads and which
        holds the container's own secrets."""
        try:
            response = await upstream.get(path)
        except httpx.HTTPError as error:
            logger.warning("Docker did not answer the agent (%s).", type(error).__name__)
            await _json(send, 502, {"message": DOCKER_UNREACHABLE})
            return
        version_header = response.headers.get("api-version", "")
        if _API_VERSION.fullmatch(version_header):
            docker_api[0] = version_header
        body = response.content
        if len(body) > MAX_INSPECT_BYTES:
            await _json(send, 502, {"message": DOCKER_UNREACHABLE})
            return
        if response.status_code == 200:
            try:
                parsed = json.loads(body)
            except ValueError:
                await _json(send, 502, {"message": DOCKER_UNREACHABLE})
                return
            config = parsed.get("Config") if isinstance(parsed, dict) else None
            if isinstance(config, dict):
                config.pop("Env", None)
            body = json.dumps(parsed).encode()
        headers = []
        if content_type := response.headers.get("content-type"):
            headers.append((b"content-type", content_type.encode("latin-1")))
        await send(
            {"type": "http.response.start", "status": response.status_code, "headers": headers}
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def relay(path: str, query: list[tuple[str, str]], receive: Receive, send: Send) -> None:
        # Every name and value checked is plain ASCII with nothing to escape.
        target = path + ("?" + "&".join(f"{n}={v}" for n, v in query) if query else "")
        request = upstream.build_request("GET", target)
        try:
            response = await upstream.send(request, stream=True)
        except httpx.HTTPError as error:
            # Docker's own words and httpx's can name the socket or the host; the hub gets one
            # fixed sentence.
            logger.warning("Docker did not answer the agent (%s).", type(error).__name__)
            await _json(send, 502, {"message": DOCKER_UNREACHABLE})
            return
        try:
            version_header = response.headers.get("api-version", "")
            if _API_VERSION.fullmatch(version_header):
                docker_api[0] = version_header
            headers = []
            if content_type := response.headers.get("content-type"):
                headers.append((b"content-type", content_type.encode("latin-1")))
            start = {"type": "http.response.start", "status": response.status_code}
            await send({**start, "headers": headers})
            left = asyncio.create_task(_until_disconnected(receive))
            try:
                async for chunk in response.aiter_raw():
                    if left.done():
                        return
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
            except httpx.HTTPError as error:
                logger.warning("Docker stopped answering part-way (%s).", type(error).__name__)
                # Returning with the body still open makes the server close the connection, so
                # the hub sees a reply cut short rather than one that looks whole; raising would
                # put a traceback in the agent's log.
                return
            finally:
                left.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await left
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            await response.aclose()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        try:
            presented = authenticate(scope)
            route, path, query = _route(scope)
            if scope["method"] != route.method:
                raise _Refused(405, OTHER_METHOD, ((b"allow", route.method.encode()),))
        except _Refused as refusal:
            if refusal.status in (400, 404, 405):
                logger.info(
                    "Refused a request from %s: %s.", _address(scope), _KINDS[refusal.status]
                )
            await _json(send, refusal.status, {"message": refusal.sentence}, refusal.headers)
            return
        if route.name == "hello":
            await hello(send)
        elif route.name == "revoke":
            await revoke(send, presented)
        elif route is _INSPECT:
            await inspect(path, send)
        else:
            await relay(path, query, receive, send)

    return app


_KINDS = {400: "refused parameters or container", 404: "unknown path", 405: "other method"}
_HELLO = _Route("hello", "GET")
_REVOKE = _Route("revoke", "POST")
_INFO = _Route("docker", "GET", parameters={})
_LIST = _Route("docker", "GET", parameters=_LIST_PARAMETERS)
_INSPECT = _Route("docker", "GET", parameters={})
_LOGS = _Route("docker", "GET", parameters=_LOG_PARAMETERS)


def _route(scope: Scope) -> tuple[_Route, str, list[tuple[str, str]]]:
    raw_path: bytes = scope.get("raw_path") or scope["path"].encode("utf-8")
    # Some servers leave the query on the raw path; the scope's query string is the one read.
    segments = raw_path.split(b"?", 1)[0].split(b"/")
    if segments[0] != b"":
        raise _Refused(404, UNKNOWN_PATH)
    segments = segments[1:]
    if segments == [b"panoptes", b"hello"]:
        route, path = _HELLO, ""
    elif segments == [b"panoptes", b"revoke"]:
        route, path = _REVOKE, ""
    elif segments == [b"info"]:
        route, path = _INFO, "/info"
    elif segments == [b"containers", b"json"]:
        route, path = _LIST, "/containers/json"
    elif len(segments) == 3 and segments[0] == b"containers" and segments[2] in (b"json", b"logs"):
        route = _INSPECT if segments[2] == b"json" else _LOGS
        container = _container(segments[1])
        path = f"/containers/{quote(container, safe='')}/{segments[2].decode()}"
    else:
        raise _Refused(404, UNKNOWN_PATH)
    query = _query(scope.get("query_string", b""), route.parameters or {})
    return route, path, query


def _container(segment: bytes) -> str:
    try:
        decoded = unquote_to_bytes(segment).decode("ascii")
    except UnicodeDecodeError:
        raise _Refused(400, REFUSED_REQUEST) from None
    # A % left after decoding, as in an escape that was not one, cannot match either shape.
    if not _CONTAINER_ID.fullmatch(decoded):
        raise _Refused(400, REFUSED_REQUEST)
    return decoded


def _query(raw: bytes, allowed: dict[str, re.Pattern[str]]) -> list[tuple[str, str]]:
    if not raw:
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for part in raw.split(b"&"):
        name_bytes, equals, value_bytes = part.partition(b"=")
        try:
            name = name_bytes.decode("ascii")
            value = unquote_to_bytes(value_bytes).decode("ascii")
        except UnicodeDecodeError:
            raise _Refused(400, REFUSED_REQUEST) from None
        rule = allowed.get(name)
        if not equals or rule is None or name in seen or not rule.fullmatch(value):
            raise _Refused(400, REFUSED_REQUEST)
        seen.add(name)
        pairs.append((name, value))
    return pairs


async def _until_disconnected(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


def _address(scope: Scope) -> str:
    # The connection's own peer: a forwarded header is the caller's to write, and believing it
    # would let any caller step around the lockout.
    client = scope.get("client")
    return str(client[0]) if client else "an unknown address"


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return bytes(value)
    return None


def _digest(token: bytes) -> str:
    return hashlib.sha256(token).hexdigest()


def _read_revoked(path: Path) -> set[str]:
    try:
        lines = path.read_text("ascii", errors="replace").splitlines()
    except FileNotFoundError:
        return set()
    return {line.strip() for line in lines if _DIGEST.fullmatch(line.strip())}


def _append_revoked(path: Path, digest: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "a", encoding="ascii") as file:
        file.write(digest + "\n")
        file.flush()
        os.fsync(file.fileno())


async def _json(
    send: Send, status: int, body: object, headers: tuple[tuple[bytes, bytes], ...] = ()
) -> None:
    data = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), *headers],
        }
    )
    await send({"type": "http.response.body", "body": data, "more_body": False})
