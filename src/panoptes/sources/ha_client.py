"""Home Assistant's REST and WebSocket APIs, read-only, with the access token kept out of every
error and log line.

Only GET requests and the read-only WebSocket commands in `COMMANDS` are ever sent. No redirect is
followed: one would take the token to another address. Every failure is one of four fixed
sentences, raised outside the handler that caught it, so that nothing the library or the server
said, which can quote the request and so the token, travels with it.
"""

import asyncio
import contextlib
import json
import logging
import re
from typing import Any, NamedTuple

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import (
    ConnectionClosed,
    InvalidHandshake,
    InvalidStatus,
    WebSocketException,
)

from panoptes.sources.base import ConnectionLost, SourceUnreachable

AUTH = (
    "Home Assistant refused the access token; make a new long-lived access token in its user "
    "profile and save it in Panoptes."
)
UNREACHABLE = (
    "Panoptes could not reach Home Assistant; check that it is running and that its address is "
    "right."
)
TIMEOUT = "Home Assistant did not answer in time, which usually means it is busy or restarting."
BAD_RESPONSE = "Home Assistant sent an answer Panoptes could not read."

REQUEST_TIMEOUT = 10.0
COMMAND_TIMEOUT = 15.0
# A registry or the states of a large instance run to several megabytes.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024

# The read-only commands; anything else is refused before it is sent.
COMMANDS = frozenset(
    {
        "get_config",
        "supervisor/api",
        "repairs/list_issues",
        "config_entries/get",
        "config/device_registry/list",
        "config/entity_registry/list",
        "config/label_registry/list",
        "get_states",
        "trace/list",
    }
)

# A journald cursor is fields of hex digits and letters joined by `;`. A value of any other shape
# is not put in a Range header, where a colon would change what is asked for.
_CURSOR = re.compile(r"[0-9A-Za-z=;]{1,512}", flags=re.ASCII)


def _silent_logger() -> logging.Logger:
    # Not registered with logging: at DEBUG, the websockets library logs every frame, and the
    # first one sent holds the token.
    silent = logging.Logger("panoptes.sources.ha_client.websocket", logging.CRITICAL + 1)
    silent.propagate = False
    silent.disabled = True
    return silent


class ReadTimedOut(ConnectionLost):
    """A log read that Home Assistant did not answer in time: a shorter one may still be."""


class _NoRedirects(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


class TextReply(NamedTuple):
    status: int
    text: str
    first_cursor: str | None
    # Whether the body ran past the cap given, so that only its first lines are here.
    cut: bool = False


class HaClient:
    def __init__(
        self, url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        base = url.rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=base,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(REQUEST_TIMEOUT),
            follow_redirects=False,
            # Neither a proxy from the environment nor a netrc file has any say in where the
            # token goes.
            trust_env=False,
            transport=transport,
        )
        scheme, _, rest = base.partition("://")
        # In any case, so that an address stored in capitals never sends the token unencrypted.
        secure = scheme.lower() == "https"
        self._ws_url = f"{'wss' if secure else 'ws'}://{rest}/api/websocket"
        self._token = token
        self._ws: ClientConnection | None = None
        self._next_id = 1

    async def aclose(self) -> None:
        await self.close_ws()
        await self._http.aclose()

    async def get_text(
        self, path: str, range_header: str, *, max_bytes: int = MAX_MESSAGE_BYTES
    ) -> TextReply:
        """GET a log as text. A body longer than `max_bytes` is kept up to its last whole line
        within them."""
        if self._http.is_closed:
            # A source given a new token or address is closed once the pass ends, while the logs
            # view may still hold it.
            raise SourceUnreachable(UNREACHABLE)
        headers = {"Accept": "text/plain", "Range": range_header}
        # A refused token, a lost connection or a failing server ends the source's pass, as the
        # other streams would fail the same way; an odd answer is that read's error alone.
        failure, lost = BAD_RESPONSE, False
        timed_out = False
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._http.stream("GET", path, headers=headers) as response:
                    status = response.status_code
                    cursor = response.headers.get("x-first-cursor")
                    if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
                        failure, lost = AUTH, True
                    elif status >= httpx.codes.INTERNAL_SERVER_ERROR:
                        lost = True
                    elif status in (httpx.codes.BAD_REQUEST, httpx.codes.NOT_FOUND):
                        # A cursor the journal does not hold, or a target that has gone: the
                        # caller decides what that means.
                        return TextReply(status, "", None)
                    elif status in (httpx.codes.OK, httpx.codes.PARTIAL_CONTENT) and (
                        cursor is None or _CURSOR.fullmatch(cursor)
                    ):
                        body, cut = await _read_capped(response, max_bytes)
                        text = body.decode("utf-8", errors="replace")
                        return TextReply(status, text, cursor, cut)
        except httpx.TimeoutException, TimeoutError:
            timed_out = True
        except httpx.TransportError:
            failure, lost = UNREACHABLE, True
        except httpx.HTTPError:
            pass
        if timed_out:
            raise ReadTimedOut(TIMEOUT)
        raise (ConnectionLost if lost else SourceUnreachable)(failure)

    async def ws(self, command: dict[str, Any]) -> Any:
        """Send one read-only command and return its result, opening the connection first if
        there is none."""
        kind = command.get("type")
        if kind not in COMMANDS or (kind == "supervisor/api" and command.get("method") != "get"):
            raise ValueError("not a read-only Home Assistant command")
        socket = self._ws
        if socket is None:
            socket = self._ws = await self._open()
        message_id = self._next_id
        self._next_id += 1
        failure: str | None = None
        lost = True
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                await socket.send(json.dumps({**command, "id": message_id}))
                while True:
                    reply = json.loads(await socket.recv())
                    if isinstance(reply, dict) and reply.get("id") == message_id:
                        break
        except TimeoutError:
            failure = TIMEOUT
        except ConnectionClosed, OSError:
            failure = UNREACHABLE
        except ValueError, RecursionError, TypeError:
            failure = BAD_RESPONSE
        except WebSocketException:
            # The library's own message is not repeated.
            failure = UNREACHABLE
        if failure is None and (reply.get("type") != "result" or reply.get("success") is not True):
            failure, lost = BAD_RESPONSE, False
        if failure is not None:
            if lost:
                await self.close_ws()
            raise (ConnectionLost if lost else SourceUnreachable)(failure)
        return reply.get("result")

    async def close_ws(self) -> None:
        socket, self._ws = self._ws, None
        if socket is not None:
            with contextlib.suppress(WebSocketException, OSError):
                await socket.close()

    async def _open(self) -> ClientConnection:
        failure = UNREACHABLE
        socket: ClientConnection | None = None
        try:
            socket = await _NoRedirects(
                self._ws_url,
                open_timeout=COMMAND_TIMEOUT,
                proxy=None,
                max_size=MAX_MESSAGE_BYTES,
                ping_interval=None,
                logger=_silent_logger(),
            )
            async with asyncio.timeout(COMMAND_TIMEOUT):
                hello = json.loads(await socket.recv())
                if not isinstance(hello, dict) or hello.get("type") != "auth_required":
                    raise ValueError
                await socket.send(json.dumps({"type": "auth", "access_token": self._token}))
                answer = json.loads(await socket.recv())
            kind = answer.get("type") if isinstance(answer, dict) else None
            if kind == "auth_ok":
                return socket
            failure = AUTH if kind == "auth_invalid" else BAD_RESPONSE
        except InvalidStatus as exc:
            status = exc.response.status_code
            failure = AUTH if status in (401, 403) else BAD_RESPONSE
        except TimeoutError:
            failure = TIMEOUT
        except ValueError, RecursionError, InvalidHandshake:
            failure = BAD_RESPONSE
        except ConnectionClosed, OSError, WebSocketException:
            failure = UNREACHABLE
        if socket is not None:
            with contextlib.suppress(WebSocketException, OSError):
                await socket.close()
        # Every failure to open ends the pass: a refused token is not tried again until the next.
        raise ConnectionLost(failure)


CONFIG_PART = "Panoptes could not read Home Assistant's configuration over its WebSocket API."
LOGS_PART = (
    "Panoptes could not read Home Assistant's core log through the Supervisor, which needs Home "
    "Assistant OS and a token of an administrator."
)
# Inside the time-outs of each step together, so that the page that waits on it is not left
# waiting for a minute.
CHECK_TIMEOUT = 30.0
# The newest entry of the core log, with a positive count: a range without one can be the whole
# journal.
CHECK_RANGE = "entries=:-1:1"
_CHECK_BYTES = 64 * 1024


class ConnectionFailure(NamedTuple):
    # `config` or `logs`.
    part: str
    # The part's sentence and then the client's.
    sentence: str


async def check_connection(
    url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> ConnectionFailure | None:
    """Read Home Assistant's configuration over the WebSocket API and the newest entry of the
    core log over REST, as the source would; None when both answer."""
    client = HaClient(url, token, transport=transport)
    part, sentence = "config", BAD_RESPONSE
    try:
        async with asyncio.timeout(CHECK_TIMEOUT):
            config = await client.ws({"type": "get_config"})
            await client.close_ws()
            if isinstance(config, dict):
                part = "logs"
                reply = await client.get_text(
                    "/api/hassio/core/logs", CHECK_RANGE, max_bytes=_CHECK_BYTES
                )
                if reply.status in (httpx.codes.OK, httpx.codes.PARTIAL_CONTENT):
                    return None
    except TimeoutError:
        sentence = TIMEOUT
    except SourceUnreachable as exc:
        sentence = str(exc)
    finally:
        await client.aclose()
    return ConnectionFailure(part, f"{LOGS_PART if part == 'logs' else CONFIG_PART} {sentence}")


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > max_bytes:
            end = body.rfind(b"\n", 0, max_bytes + 1)
            return bytes(body[: end + 1]), True
    return bytes(body), False
