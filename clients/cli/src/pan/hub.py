"""pan's side of a conversation with a hub: the connection, the version check that comes before
any call, the results read by the contract's models, and what each failure ends pan with."""

import contextlib
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    Implementation,
    JSONRPCError,
    TextContent,
    Tool,
    jsonrpc_message_adapter,
)
from pydantic import BaseModel, ValidationError

from pan.errors import (
    AUTHENTICATION,
    REFUSED,
    UNEXPECTED,
    UNREACHABLE,
    USAGE,
    PanError,
    exit_for,
)
from pan.models import Refusal
from pan.render import clean

# Reading waits longer than the hub's slowest call, an assessment preview that may take the
# model's whole time-out (300 s at most); connecting, writing and waiting for a connection do not.
TIMEOUT = httpx2.Timeout(30.0, read=320.0)
_VERSION = re.compile(r"(\d+)\.(\d+)")
# A hub's version is printed in a sentence, cleaned and cut to this, since it is the server's text.
_VERSION_SHOWN = 32
# A resource's refusal is the hub's own presented sentence, which it keeps within 512 bytes.
_REFUSAL_SHOWN = 512
UNREADABLE = (
    "The server at {url} answered in a way pan cannot read: check the address, or upgrade pan "
    "to the hub's version."
)
HUB_FAILED = "The hub at {url} could not answer that; the hub's log says why."
NO_SUCH_NAME = (
    "The hub has no such tool or resource, or could not read the arguments: pan tools lists "
    "what this token may call."
)
FAILED = "pan failed unexpectedly ({kind}). Run it again; if it fails the same way, report it."
SIGN_IN_AGAIN = (
    "The hub refused the token: it is not valid, or has expired or been revoked. Sign in again "
    "with pan login."
)
ELSEWHERE = "pan sends a token only to the address it was issued by."
MOVED = "The profile was signed in to another hub; start pan again."
# A token, or what gives the token to present now with the origin it was issued by: it may be
# renewed first, or replaced by another pan signing the profile in elsewhere meanwhile.
type Token = str | Callable[[], Awaitable[tuple[str, str]]]


def origin_of(url: str) -> str:
    """`url` as an issuer is written: the scheme and host in lower case, no default port."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}.get(parts.scheme)
    port = "" if parts.port in (None, default) else f":{parts.port}"
    return f"{parts.scheme.lower()}://{host}{port}"


def pan_version() -> str:
    return version("panoptes-cli")


def checked_url(url: str) -> str:
    """A hub's address as pan keeps it: scheme, host and port, and a path if the hub is served
    under one, without `/mcp` or a trailing slash."""
    try:
        parts = urlsplit(url.strip())
        # Read here, since urlsplit leaves a port that is not a number for this to refuse.
        parts.port  # noqa: B018
    except ValueError:
        parts = urlsplit("")
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise PanError(
            "A hub's address is a URL such as http://hub.example.test:7266, with no user name, "
            "password, query or fragment.",
            USAGE,
        )
    path = parts.path.rstrip("/").removesuffix("/mcp").rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


def compatible(hub: str, mine: str) -> str | None:
    """None when pan can talk to a hub of version `hub`, else the sentence saying which side to
    upgrade. They are released together, so their major and minor versions must be the same; a
    patch release on one side alone is allowed."""
    hub = clean(hub)[:_VERSION_SHOWN]
    theirs, ours = _VERSION.match(hub), _VERSION.match(mine)
    if theirs is None or ours is None:
        return f"pan {mine} cannot tell whether it can talk to a hub that says it is {hub!r}."
    hub_release = (int(theirs[1]), int(theirs[2]))
    pan_release = (int(ours[1]), int(ours[2]))
    if hub_release == pan_release:
        return None
    said = f"This hub runs Panoptes {hub} and pan is {mine}"
    if hub_release > pan_release:
        return f"{said}: upgrade pan to {theirs[1]}.{theirs[2]}."
    return f"{said}: upgrade the hub to {ours[1]}.{ours[2]}, or use pan {theirs[1]}.{theirs[2]}."


def parsed[M: BaseModel](model: type[M], structured: Any) -> M:
    """`structured` read by the contract's `model`. Fields pan does not know are passed over: a
    patch release of the hub may add one, which a pan of the same minor version must take. The
    hub's own models forbid them, so that the hub never sends a field it did not mean to."""
    try:
        return model.model_validate(structured, extra="ignore")
    except ValidationError as error:
        raise PanError(
            "The hub's answer does not match what this pan knows: upgrade pan to the hub's "
            "version.",
            REFUSED,
        ) from error


@dataclass(frozen=True)
class Answer:
    """A tool's answer: the structured result, the hub's short summary of it and, when the hub
    refused, the refusal."""

    structured: dict[str, Any]
    summary: str
    refusal: Refusal | None = None


# What the client raises for an answer it could not read: of a shape it does not take, or not
# JSON at all. Its message quotes the answer, so only that the answer was unreadable is said.
_UNREADABLE = (ValidationError, ValueError, TypeError, KeyError, AttributeError)


@contextlib.contextmanager
def _readable(url: str) -> Iterator[None]:
    try:
        yield
    except _UNREADABLE as error:
        raise PanError(UNREADABLE.format(url=url), REFUSED) from error


class Session:
    def __init__(self, client: Client, url: str, info: Implementation, statuses: _Statuses) -> None:
        self._client = client
        self._url = url
        # Who the hub said it is, once the version check has passed it.
        self.info = info
        self.statuses = statuses

    @property
    def client(self) -> Client:
        """The connected client, for `pan mcp`, which forwards requests to the hub as they came."""
        return self._client

    def explained(self, error: BaseException) -> PanError:
        """What pan says, in its own words, of a request to the hub that failed other than by the
        hub's own JSON-RPC error."""
        leaves = list(_leaves(error))
        for leaf in leaves:
            if isinstance(leaf, PanError):
                return leaf
        answered = self.statuses.last is not None and self.statuses.last < 400
        if answered and any(isinstance(leaf, MCPError) for leaf in leaves):
            # A protocol error after an answer that carried none is the client's account of an
            # answer it could not read.
            return PanError(UNREADABLE.format(url=self._url), REFUSED)
        meant = _meaning(self._url, leaves, self.statuses, connected=True)
        if meant is not None:
            return meant
        if any(isinstance(leaf, _UNREADABLE) for leaf in leaves):
            return PanError(UNREADABLE.format(url=self._url), REFUSED)
        return PanError(FAILED.format(kind=error.__class__.__name__), UNEXPECTED)

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> Answer:
        with _readable(self._url):
            result = await self._client.call_tool(tool, dict(arguments))
            structured = result.structured_content or {}
            summary = "".join(part.text for part in result.content if isinstance(part, TextContent))
        refusal = parsed(Refusal, structured) if result.is_error else None
        return Answer(structured, summary, refusal)

    async def read(self, uri: str) -> Answer:
        """A resource's structured result, which the hub sends as one JSON text, or its refusal,
        which the hub sends as a protocol error carrying the refusal's code."""
        try:
            with _readable(self._url):
                result = await self._client.read_resource(uri)
                texts = [part.text for part in result.contents if hasattr(part, "text")]
                structured = json.loads("".join(texts))
        except MCPError as error:
            refusal = _refusal_of(error)
            if refusal is None:
                raise
            return Answer(refusal.model_dump(exclude_defaults=True), "", refusal)
        if not isinstance(structured, dict):
            raise PanError(UNREADABLE.format(url=self._url), REFUSED)
        return Answer(structured, "")

    async def tools(self) -> list[Tool]:
        listed: list[Tool] = []
        cursor: str | None = None
        with _readable(self._url):
            while True:
                page = await self._client.list_tools(cursor=cursor)
                listed.extend(page.tools)
                cursor = page.next_cursor
                if cursor is None:
                    return listed


def _refusal_of(error: MCPError) -> Refusal | None:
    """A refusal the hub sent as a protocol error, with a code pan knows, or None."""
    data = error.error.data
    code = data.get("code") if isinstance(data, dict) else None
    if error.error.code != INVALID_PARAMS or code is None:
        return None
    detail = clean(error.error.message)[:_REFUSAL_SHOWN]
    try:
        return Refusal.model_validate({"code": code, "detail": detail}, extra="ignore")
    except ValidationError:
        return None


class _Statuses:
    """The status of the hub's last HTTP answer, and whether it carried a JSON-RPC error, since
    the client reports any other refusal, and an answer it could not read, as a protocol error
    of its own making."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.last: int | None = None
        self.rpc_error = False

    async def __call__(self, response: httpx2.Response) -> None:
        self.reset()
        self.last = response.status_code
        # Read here only for a JSON answer, which the client reads whole anyway; never a stream.
        # A hub's error in a successful answer is its own too, which `pan mcp` passes on as given.
        # It is judged as the client judges it, so that an error the client made up in its place
        # is never taken for the hub's.
        if response.headers.get("content-type", "").lower().startswith("application/json"):
            try:
                body = jsonrpc_message_adapter.validate_json(await response.aread(), by_name=False)
            except ValidationError, httpx2.StreamError:
                return
            self.rpc_error = isinstance(body, JSONRPCError)


class _Bearer(httpx2.Auth):
    """The token on every request, asked for each time, so that a long `pan mcp` session
    presents a renewed access token once the one it started with is due; and only to the origin
    it belongs to, whatever the request was addressed to."""

    def __init__(self, token: Token, origin: str) -> None:
        self._token = token
        self._origin = origin

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        going = origin_of(str(request.url))
        if going != self._origin:
            raise PanError(ELSEWHERE, AUTHENTICATION)
        if isinstance(self._token, str):
            token = self._token
        else:
            # Judged by the credential about to be presented, as it is attached.
            token, issued_by = await self._token()
            if issued_by != going:
                raise PanError(MOVED, AUTHENTICATION)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


@contextlib.asynccontextmanager
async def connect(
    url: str,
    token: Token,
    *,
    origin: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> AsyncIterator[Session]:
    """A session with the hub at `url`, once it has said it is a Panoptes hub of a version pan
    can talk to: nothing is called before that. `token` is sent only to `origin`, the one it
    was issued by."""
    statuses = _Statuses()
    with _translated(url, statuses) as connected:
        async with httpx2.AsyncClient(
            transport=transport,
            auth=_Bearer(token, origin),
            timeout=TIMEOUT,
            event_hooks={"response": [statuses]},
        ) as http:
            stream = streamable_http_client(f"{url}/mcp", http_client=http)
            me = Implementation(name="pan", version=pan_version())
            async with Client(stream, mode="auto", cache=None, client_info=me) as client:
                info = client.server_info
                if info is None or info.name != "panoptes":
                    raise PanError(f"The server at {url} is not a Panoptes hub.", REFUSED)
                refused = compatible(str(info.version), pan_version())
                if refused is not None:
                    raise PanError(refused, REFUSED)
                connected.append(True)
                yield Session(client, url, info, statuses)


def _leaves(error: BaseException) -> Iterator[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            yield from _leaves(inner)
    else:
        yield error


@contextlib.contextmanager
def _translated(url: str, statuses: _Statuses) -> Iterator[list[bool]]:
    """Whatever went wrong reaching the hub, as a PanError with its exit code and a sentence of
    pan's own: the client's messages quote what the server sent, so none is printed. The client's
    task groups wrap what they raise in groups, so the first error that says something is used.
    Before the handshake ends, anything else means the server answered what pan cannot read;
    after it, anything else is pan's own failure, which `run` reports."""
    connected: list[bool] = []
    try:
        yield connected
    except PanError:
        raise
    except Exception as error:
        leaves = list(_leaves(error))
        for leaf in leaves:
            if isinstance(leaf, PanError):
                raise leaf from None
        meant = _meaning(url, leaves, statuses, connected=bool(connected))
        if meant is None:
            raise
        raise meant from None


def _meaning(
    url: str, leaves: list[BaseException], statuses: _Statuses, *, connected: bool
) -> PanError | None:
    for leaf in leaves:
        if isinstance(leaf, httpx2.TransportError):
            return PanError(f"pan could not reach the hub at {url}.", UNREACHABLE)
    # A refusal in the hub's JSON-RPC words says more than its HTTP status.
    status = None if statuses.rpc_error else statuses.last
    if status == 401:
        return PanError(SIGN_IN_AGAIN, AUTHENTICATION)
    if status is not None and status >= 500:
        return PanError(f"The hub at {url} could not answer (HTTP {status}).", UNREACHABLE)
    if status is not None and status >= 400:
        return PanError(f"The hub at {url} refused the request (HTTP {status}).", REFUSED)
    for leaf in leaves:
        if isinstance(leaf, MCPError):
            refusal = _refusal_of(leaf)
            if refusal is not None:
                return PanError(refusal.detail, exit_for(refusal.code))
            if connected and leaf.error.code == INVALID_PARAMS:
                return PanError(NO_SUCH_NAME, USAGE)
            return PanError((HUB_FAILED if connected else UNREADABLE).format(url=url), REFUSED)
    if not connected:
        return PanError(UNREADABLE.format(url=url), REFUSED)
    return None


async def revoke(
    url: str, token: str, *, transport: httpx2.AsyncBaseTransport | None = None
) -> Literal["revoked", "ended", "failed"]:
    """Ask the hub to end the grant `token` belongs to: `ended` if it had ended already."""
    try:
        async with httpx2.AsyncClient(transport=transport, timeout=TIMEOUT) as http:
            response = await http.post(
                f"{url}/mcp/revoke", headers={"Authorization": f"Bearer {token}"}
            )
    except httpx2.HTTPError:
        return "failed"
    if response.status_code == 204:
        return "revoked"
    # Only a token the hub looked up and refused has ended; a 401 for a request it could not
    # read, or from something in front of it, says nothing of the token.
    if response.status_code == 401 and "invalid_token" in response.headers.get(
        "www-authenticate", ""
    ):
        return "ended"
    return "failed"
