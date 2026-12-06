"""Signing pan in by OAuth, as a native client does (RFC 8252): pan listens on the loopback
interface, sends the owner's browser to the hub to allow it, takes the code the browser brings
back, and exchanges it for an access token and the refresh token that renews it.

pan trusts nothing it is sent before it has checked it: the hub's documents must name the very
address pan was given, so that a server elsewhere cannot pass pan on to another's sign-in; the
answer at the callback must carry this sign-in's `state` and the hub's `iss` (RFC 9207), so that
a page or another program reaching the port cannot hand pan a code of its choosing; and the code
is worth nothing without the verifier only pan holds (PKCE). No code or token is ever printed.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from pan.errors import AUTHENTICATION, REFUSED, UNREACHABLE, USAGE, PanError
from pan.hub import origin_of
from pan.profiles import Credentials
from pan.render import clean

# pan's Client ID Metadata Document, which the hub recognises by this address without fetching it.
CLIENT_ID = "https://grovolis.github.io/panoptes/clients/pan.json"
# Every scope, so that the owner decides on the consent page what pan may do: logs and act start
# unticked there.
SCOPES = "read logs act"
CALLBACK_PATH = "/callback"
# As long as the hub keeps the consent page's request.
WAIT_S = 600.0
# Renewed this long before it ends, so that an access token never ends half-way through a command.
EARLY_MS = 60_000
TIMEOUT = httpx2.Timeout(30.0)
# A renewal runs under the profile's lock, which other pans wait on for `LOCK_WAIT_S`.
RENEWAL_TIMEOUT = httpx2.Timeout(10.0)
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
# Far above any token's length; a token is visible ASCII, as a header value must be.
_TOKEN_TEXT = re.compile(r"[!-~]{1,512}")
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")
# How long one request to the callback may take, from connecting to the last header.
_REQUEST_S = 10.0
# A browser's request line and headers are far below this; anything longer is not a browser's.
_MOST_LINE = 8_192
_MOST_HEADERS = 100
# The hub's own words, printed only cleaned and cut to this.
_SHOWN = 120

NOT_OFFERED = (
    "The hub at {url} offers no sign-in through a browser at this address. Give the address set "
    "as PANOPTES_LAN_URL or PANOPTES_PUBLIC_URL, or sign in with an owner-made token: pan login "
    "URL --token."
)
OTHER_ISSUER = (
    "The hub at {url} says it signs in as {issuer}, not as the address pan was given, so pan did "
    "not sign in: give pan the address the hub is set to."
)
UNFIT = (
    "The hub at {url} does not sign in as pan expects: upgrade pan to the hub's version, or sign "
    "in with an owner-made token."
)
NOT_YOURS = (
    "The answer that reached pan's callback was not for this sign-in, so pan did not use it. Run "
    "pan login again."
)
NOT_THE_HUB = (
    "The answer that reached pan's callback did not come from the hub pan asked, so pan did not "
    "use it. Run pan login again."
)
DENIED = "The owner did not allow pan on the hub's consent page."
REFUSED_BY_HUB = "The hub refused to sign pan in ({error}). Run pan login again."
NO_ANSWER = "No answer reached pan's callback within ten minutes. Run pan login again."
CODE_REFUSED = "The hub did not take the sign-in code. Run pan login again."
LOST = (
    "The hub's answer to the sign-in did not reach pan, so pan has asked the hub to end what it "
    "made. Run pan login again."
)
UNBOUND = (
    "pan holds credentials that name no hub, so it will not send them anywhere. Sign in again "
    "with pan login."
)
ENDED = (
    "The hub has ended this sign-in: it was revoked, it expired, or its refresh token was used "
    "twice. Sign in again with pan login."
)
OPEN_THIS = "Open this address in a browser to let pan reach the hub:\n{address}\n"
PAGE_DONE = "pan has the hub's answer. You can close this page and go back to the terminal."
PAGE_REFUSED = "pan did not take this answer. The terminal says why."
PAGE_NOT_THIS = "This answer is not for the sign-in pan is waiting for."


@dataclass(frozen=True)
class Server:
    """Where the hub signs pan in, once its documents have been checked against its address."""

    issuer: str

    @property
    def resource(self) -> str:
        return f"{self.issuer}/mcp"

    @property
    def authorization_endpoint(self) -> str:
        return f"{self.issuer}/oauth/authorize"

    @property
    def token_endpoint(self) -> str:
        return f"{self.issuer}/oauth/token"

    @property
    def revocation_endpoint(self) -> str:
        return f"{self.issuer}/oauth/revoke"


def _shown(text: object) -> str:
    return clean(str(text))[:_SHOWN]


async def _document(http: httpx2.AsyncClient, address: str, url: str) -> dict[str, Any]:
    try:
        response = await http.get(address)
    except httpx2.HTTPError as error:
        raise PanError(f"pan could not reach the hub at {url}.", UNREACHABLE) from error
    if response.status_code == 404:
        raise PanError(NOT_OFFERED.format(url=url), REFUSED)
    if response.status_code >= 500:
        raise PanError(
            f"The hub at {url} could not answer (HTTP {response.status_code}).", UNREACHABLE
        )
    try:
        found = response.json()
    except ValueError:
        found = None
    if response.status_code != 200 or not isinstance(found, dict):
        raise PanError(UNFIT.format(url=url), REFUSED)
    return found


async def discover(http: httpx2.AsyncClient, url: str) -> Server:
    """The hub at `url`'s authorisation server, which must be the hub itself at that very
    address, offering what pan needs: S256, and `iss` on every answer."""
    parts = urlsplit(url)
    if parts.path:
        raise PanError(
            "The hub signs in at its own address, without a path: give pan that address.", USAGE
        )
    if parts.scheme != "https" and parts.hostname not in _LOOPBACK:
        # The hub offers OAuth only there too: over plain http elsewhere the code and tokens
        # would cross the network in clear.
        raise PanError(
            "pan signs in through a browser only at an https:// address, or at one of this "
            "machine's; use pan login URL --token for this one.",
            USAGE,
        )
    expected = origin_of(url)
    server = await _document(http, f"{url}/.well-known/oauth-authorization-server", url)
    issuer = server.get("issuer")
    if issuer != expected:
        raise PanError(OTHER_ISSUER.format(url=url, issuer=_shown(issuer)), AUTHENTICATION)
    found = Server(expected)
    fits = (
        server.get("authorization_endpoint") == found.authorization_endpoint
        and server.get("token_endpoint") == found.token_endpoint
        and "S256" in (server.get("code_challenge_methods_supported") or [])
        and server.get("authorization_response_iss_parameter_supported") is True
    )
    resource = await _document(http, f"{url}/.well-known/oauth-protected-resource/mcp", url)
    fits = (
        fits
        and resource.get("resource") == found.resource
        and expected in (resource.get("authorization_servers") or [])
    )
    if not fits:
        raise PanError(UNFIT.format(url=url), REFUSED)
    return found


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class _Asked:
    server: Server
    redirect_uri: str
    # Never in a representation, so that no traceback can show them.
    state: str = field(repr=False)
    verifier: str = field(repr=False)

    def address(self) -> str:
        query = {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": self.redirect_uri,
            "scope": SCOPES,
            "state": self.state,
            "code_challenge": _challenge(self.verifier),
            "code_challenge_method": "S256",
            "resource": self.server.resource,
        }
        return f"{self.server.authorization_endpoint}?{urlencode(query)}"

    def code_from(self, given: dict[str, list[str]]) -> str:
        """The code in the answer the browser brought, or the reason pan will not use it: the
        `state` first, since an answer for another sign-in says nothing pan should read, and is
        passed over while pan waits for its own; then `iss`, whether or not the answer is an
        error (RFC 9207)."""
        states = given.get("state", [])
        if len(states) != 1 or not hmac.compare_digest(states[0].encode(), self.state.encode()):
            raise _NotThisSignIn
        if any(len(values) != 1 for values in given.values()):
            raise PanError(NOT_YOURS, AUTHENTICATION)
        values = {key: found[0] for key, found in given.items()}
        if values.get("iss") != self.server.issuer:
            raise PanError(NOT_THE_HUB, AUTHENTICATION)
        error = values.get("error")
        if error == "access_denied":
            raise PanError(DENIED, AUTHENTICATION)
        if error is not None:
            shown = error if _ERROR_CODE.fullmatch(error) else "an error pan does not know"
            raise PanError(REFUSED_BY_HUB.format(error=shown), AUTHENTICATION)
        code = values.get("code")
        if code is None or not _TOKEN_TEXT.fullmatch(code):
            raise PanError(NOT_YOURS, AUTHENTICATION)
        return code


class _NotThisSignIn(Exception):
    """An answer without this sign-in's `state`: any page or local program could send one."""


class _Callback:
    """pan's side of the loopback redirect: the one answer it waits for, judged as it arrives
    so that the browser's page can say whether pan took it."""

    def __init__(self) -> None:
        # Set once the sign-in it is for is known, which needs the port this listens on.
        self.judge: Callable[[dict[str, list[str]]], str] | None = None
        self.answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def __call__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        outcome: str | PanError | None = None
        try:
            # One deadline for the whole request, so that a connection left idle, or trickling a
            # header at a time, cannot hold pan.
            async with asyncio.timeout(_REQUEST_S):
                status, page, outcome = await self._handle(reader)
                body = page.encode()
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                    "Connection: close\r\n\r\n".encode()
                    + body
                )
                await writer.drain()
        except OSError, TimeoutError, asyncio.IncompleteReadError, ValueError:
            pass
        finally:
            writer.close()
            # Only now, so that the page is written before pan stops listening; a browser that
            # went away first does not make the answer it brought worth less.
            if outcome is not None and not self.answer.done():
                if isinstance(outcome, PanError):
                    self.answer.set_exception(outcome)
                else:
                    self.answer.set_result(outcome)

    async def _handle(self, reader: asyncio.StreamReader) -> tuple[str, str, str | PanError | None]:
        line = await reader.readline()
        for _ in range(_MOST_HEADERS):
            header = await reader.readline()
            if header in (b"\r\n", b"\n", b""):
                break
        words = line.decode("ascii", errors="replace").split()
        target = urlsplit(words[1]) if len(words) == 3 else None
        # A browser's other requests, such as for an icon, are not the answer.
        if target is None or words[0] != "GET" or target.path != CALLBACK_PATH:
            return "404 Not Found", "Not found.", None
        if self.answer.done() or self.judge is None:
            return "404 Not Found", "pan is not waiting for an answer.", None
        try:
            code = self.judge(parse_qs(target.query, keep_blank_values=True))
        except _NotThisSignIn:
            return "404 Not Found", PAGE_NOT_THIS, None
        except PanError as refused:
            return "400 Bad Request", PAGE_REFUSED, refused
        return "200 OK", PAGE_DONE, code


@contextlib.asynccontextmanager
async def _listening() -> AsyncIterator[tuple[_Callback, int]]:
    """The callback, listening on a port the system picks, which the hub accepts for pan."""
    callback = _Callback()
    # The loopback address by number, as pan's document lists it: a name could be looked up
    # elsewhere, and the hub accepts no other host for pan.
    server = await asyncio.start_server(callback, "127.0.0.1", 0, limit=_MOST_LINE)
    try:
        yield callback, server.sockets[0].getsockname()[1]
    finally:
        server.close()
        # Connections still open, idle or not, are dropped rather than waited for.
        server.abort_clients()
        await server.wait_closed()


def _issued(response: httpx2.Response, now_ms: int, origin: str) -> Credentials | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if response.status_code != 200 or not isinstance(body, dict):
        return None
    access, refresh, lifetime = (
        body.get("access_token"),
        body.get("refresh_token"),
        body.get("expires_in"),
    )
    if (
        not isinstance(access, str)
        or not isinstance(refresh, str)
        or not _TOKEN_TEXT.fullmatch(access)
        or not _TOKEN_TEXT.fullmatch(refresh)
        or str(body.get("token_type", "")).lower() != "bearer"
        or not isinstance(lifetime, int)
        or not 0 < lifetime <= 86_400
    ):
        return None
    return Credentials(access, refresh, expires_ms=now_ms + lifetime * 1000, origin=origin)


def _error_of(response: httpx2.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, str) else None


def now_ms() -> int:
    return time.time_ns() // 1_000_000


async def sign_in(
    url: str,
    *,
    browse: Callable[[str], Awaitable[None]],
    say: Callable[[str], object],
    transport: httpx2.AsyncBaseTransport | None = None,
    wait_s: float = WAIT_S,
) -> tuple[str, Credentials]:
    """The hub's issuer and the credentials the owner allowed pan, through their browser."""
    async with httpx2.AsyncClient(transport=transport, timeout=TIMEOUT) as http:
        server = await discover(http, url)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        async with _listening() as (callback, port):
            redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
            asked = _Asked(server, redirect_uri, state, verifier)
            callback.judge = asked.code_from
            address = asked.address()
            say(OPEN_THIS.format(address=address))
            # A machine with no browser to open still has the address printed above.
            with contextlib.suppress(Exception):
                await browse(address)
            try:
                code = await asyncio.wait_for(callback.answer, wait_s)
            except TimeoutError as error:
                raise PanError(NO_ANSWER, AUTHENTICATION) from error
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
            "resource": server.resource,
        }
        try:
            response = await http.post(server.token_endpoint, data=form)
        except httpx2.HTTPError as error:
            # The hub may have made a grant whose tokens never arrived. The same code presented
            # once more is a replay, which ends that grant rather than leaving it unseen.
            with contextlib.suppress(httpx2.HTTPError):
                await http.post(server.token_endpoint, data=form)
            raise PanError(LOST, AUTHENTICATION) from error
        if response.status_code >= 500:
            raise PanError(CODE_REFUSED, AUTHENTICATION)
        issued = _issued(response, now_ms(), server.issuer)
        if issued is None:
            raise PanError(CODE_REFUSED, AUTHENTICATION)
        return server.issuer, issued


async def _post(
    http: httpx2.AsyncClient, endpoint: str, form: dict[str, str], url: str
) -> httpx2.Response:
    try:
        response = await http.post(endpoint, data=form)
    except httpx2.HTTPError as error:
        raise PanError(f"pan could not reach the hub at {url}.", UNREACHABLE) from error
    if response.status_code >= 500:
        raise PanError(
            f"The hub at {url} could not answer (HTTP {response.status_code}).", UNREACHABLE
        )
    return response


def due(credentials: Credentials) -> bool:
    """Whether credentials pan signed in for by OAuth should be renewed before they are used."""
    return (
        credentials.refresh_token is not None
        and credentials.expires_ms is not None
        and credentials.expires_ms - EARLY_MS <= now_ms()
    )


def _origin(credentials: Credentials) -> str:
    if credentials.origin is None:
        raise PanError(UNBOUND, AUTHENTICATION)
    return credentials.origin


async def refresh(
    credentials: Credentials, *, transport: httpx2.AsyncBaseTransport | None = None
) -> Credentials:
    """The next access and refresh token for `credentials`, which the hub rotates on each use,
    asked of the origin they were issued by and of no other. Called under the profile's lock, so
    that two pans never present the same refresh token: the hub takes a second use for a stolen
    copy and ends the grant."""
    url = _origin(credentials)
    form = {
        "grant_type": "refresh_token",
        "refresh_token": str(credentials.refresh_token),
        "client_id": CLIENT_ID,
        "resource": f"{url}/mcp",
    }
    async with httpx2.AsyncClient(transport=transport, timeout=RENEWAL_TIMEOUT) as http:
        response = await _post(http, f"{url}/oauth/token", form, url)
    issued = _issued(response, now_ms(), url)
    if issued is not None:
        return issued
    if response.status_code in (400, 401) and _error_of(response) in (
        "invalid_grant",
        "invalid_client",
    ):
        raise PanError(ENDED, AUTHENTICATION)
    raise PanError(f"The hub at {url} refused to renew pan's access.", REFUSED)


async def revoke(
    credentials: Credentials, *, transport: httpx2.AsyncBaseTransport | None = None
) -> Literal["revoked", "failed"]:
    """End the grant `credentials` belong to, at the origin they were issued by, by its refresh
    token, which lasts as long as the grant does: the access token may have expired. The hub
    answers the same whether or not the token was in force (RFC 7009), so a grant already ended
    counts as revoked."""
    if credentials.origin is None:
        return "failed"
    url = credentials.origin
    form = {"token": str(credentials.refresh_token), "client_id": CLIENT_ID}
    try:
        async with httpx2.AsyncClient(transport=transport, timeout=TIMEOUT) as http:
            response = await http.post(f"{url}/oauth/revoke", data=form)
    except httpx2.HTTPError:
        return "failed"
    return "revoked" if response.status_code == 200 else "failed"
