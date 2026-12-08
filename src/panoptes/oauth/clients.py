"""The clients the hub lets ask for a grant, and where each may be sent back.

An allowlist, looked up without a request to anywhere: the hub holds the Docker socket, so it never
fetches a document on a stranger's say-so. A client is one the hub ships knowing by the address of
its metadata document, sent back only to its loopback callback with the port alone varying; a
connector client the owner made, sent back only to its fixed callbacks; or, while the owner lets
clients register themselves, one that did, sent back only to the callbacks it registered, a
loopback one on any port. Any other client is refused before anything else is done for it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.pipeline.redact import Redactor
from panoptes.store.oauth_clients import (
    ClientKind,
    StoredClient,
    find_connector,
    find_registered,
    registration_open,
)

# Where claude.ai, Claude Desktop and Claude's other hosted apps send the browser back to, as
# Anthropic documents for a client registered by hand, and the address Anthropic says it may move
# to, asking servers that list callbacks to list both.
CLAUDE_CALLBACKS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)

# Beyond any client id or redirect a real client sends, and short enough to look at cheaply.
MAX_CLIENT_ID = 256
MAX_REDIRECT = 512


@dataclass(frozen=True)
class Client:
    client_id: str
    kind: ClientKind
    name: str
    # Callbacks compared whole.
    redirect_uris: tuple[str, ...] = ()
    # Loopback callbacks, each with any port.
    loopbacks: tuple[re.Pattern[str], ...] = ()

    def accepts(self, redirect_uri: str) -> bool:
        """Whether the browser may be sent back to this address with a code for this client."""
        if len(redirect_uri) > MAX_REDIRECT:
            return False
        if redirect_uri in self.redirect_uris:
            return True
        # Matched on the text as sent, never a parse of it, so that no parser's reading of an
        # odd address can differ from the browser's.
        for loopback in self.loopbacks:
            found = loopback.fullmatch(redirect_uri)
            if found is not None and _port(found["port"]):
                return True
        return False


def _loopback(hosts: tuple[str, ...], path: str) -> re.Pattern[str]:
    # Plain http, as RFC 8252 has a native client listen on the loopback interface; a port of one to
    # five digits without a leading zero, its range checked in accepts().
    either = "|".join(re.escape(host) for host in hosts)
    return re.compile(rf"http://(?:{either}):(?P<port>[1-9][0-9]{{0,4}}){re.escape(path)}")


def _document(client_id: str, name: str, hosts: tuple[str, ...]) -> tuple[str, Client]:
    client = Client(client_id, "document", name, loopbacks=(_loopback(hosts, "/callback"),))
    return client_id, client


# The iOS app's callback, in a private-use scheme (RFC 8252, 7.1) named for a domain its
# publisher holds, since one App Store build cannot claim an https callback on every hub's domain.
# The system hands it only to the sign-in session the app opened; it is compared whole.
IOS_CALLBACK = "io.github.grovolis.panoptes:/oauth"
IOS_CLIENT = "https://grovolis.github.io/panoptes/clients/ios.json"


def owner_allowed(client_id: str) -> bool:
    """Whether a client may hold the `owner` scope: only the owner's own app, known by its
    published document, whose callback no other program can be sent to."""
    return client_id == IOS_CLIENT


def _app(client_id: str, name: str, callback: str) -> tuple[str, Client]:
    return client_id, Client(client_id, "document", name, redirect_uris=(callback,))


# Each as its own document says, read when it was added here: the hosts and the path of its
# `redirect_uris`, which list no port, since each client listens on one it picks when it signs in.
KNOWN_DOCUMENT_CLIENTS: Mapping[str, Client] = MappingProxyType(
    dict(
        (
            _document(
                "https://claude.ai/oauth/claude-code-client-metadata",
                "Claude Code",
                ("localhost", "127.0.0.1"),
            ),
            # Codex uses this one only where the hub says it puts `iss` in its redirect (RFC 9207),
            # and otherwise one per server, at an address the hub cannot know beforehand.
            _document(
                "https://chatgpt.com/oauth/codex/client.json", "Codex", ("127.0.0.1", "localhost")
            ),
            _document(
                "https://grovolis.github.io/panoptes/clients/pan.json", "pan", ("127.0.0.1",)
            ),
            _app(IOS_CLIENT, "Panoptes for iOS", IOS_CALLBACK),
        )
    )
)


async def resolve_client(conn: AsyncConnection, client_id: str) -> Client | None:
    """The client known by this id, or None; nothing is fetched to find it."""
    if not 0 < len(client_id) <= MAX_CLIENT_ID:
        return None
    known = KNOWN_DOCUMENT_CLIENTS.get(client_id)
    if known is not None:
        return known
    stored = await find_connector(conn, client_id) or await find_registered(conn, client_id)
    return None if stored is None else _stored(stored)


def _stored(stored: StoredClient) -> Client:
    if stored.kind != "registered":
        return Client(stored.client_id, stored.kind, stored.name, stored.redirect_uris)
    # A registered loopback callback names the port its client listened on then, or none; as for a
    # native client known by its document, any port is accepted at that host and path (RFC 8252).
    loopbacks = tuple(
        _loopback((found["host"],), found["path"])
        for found in map(_LOOPBACK.fullmatch, stored.redirect_uris)
        if found is not None
    )
    exact = tuple(uri for uri in stored.redirect_uris if not uri.startswith("http://"))
    return Client(stored.client_id, stored.kind, stored.name, exact, loopbacks)


class Refused(StrEnum):
    # None is sent back to the client's redirect: OAuth tells the owner, not a redirect it cannot
    # trust, when the client or its redirect is wrong.
    UNKNOWN_CLIENT = "unknown_client"
    BAD_REDIRECT = "bad_redirect"
    # A registered client, while registration is off, or never allowed anything in its first day.
    REGISTRATION_OFF = "registration_off"
    RAN_OUT = "ran_out"


async def admit_client(
    conn: AsyncConnection, client_id: str | None, redirect_uri: str | None, *, now_ms: int
) -> Client | Refused:
    """The first thing done for a request that names a client: the client, if the hub knows it
    and may send the browser back where the request asks, or why not.

    A registered client is admitted only while registration is on and, if nothing was ever
    granted to it, within its first day: with registration off, no registered client is allowed
    anything new, though what the owner allowed it before goes on.
    """
    client = None if client_id is None else await resolve_client(conn, client_id)
    if client is not None and client.kind == "registered":
        if not await registration_open(conn):
            return Refused.REGISTRATION_OFF
        if await find_registered(conn, client.client_id, now_ms=now_ms) is None:
            return Refused.RAN_OUT
    if client is None:
        return Refused.UNKNOWN_CLIENT
    if redirect_uri is None or not client.accepts(redirect_uri):
        return Refused.BAD_REDIRECT
    return client


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Segments of RFC 3986 characters, none empty but the last, none `.` or `..`, and `%` only as an
# escape: a client sends its callback as written, so one a browser would rewrite is never sent.
_SEGMENT = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_PATH = re.compile(rf"(?:/(?!\.\.?(?:/|$)){_SEGMENT}+)*/?")
_PORT = re.compile(r"[1-9][0-9]{0,4}")


def _dns_name(host: str) -> bool:
    # Label by label rather than one pattern over the name, whose nested repetition a crafted
    # callback could make backtrack for as long as the address allows.
    labels = host.split(".")
    return (
        len(labels) > 1
        and all(_LABEL.fullmatch(label) for label in labels)
        and labels[-1][0].isalpha()
    )


def _escaped_dots(path: str) -> bool:
    # A `.` or `..` segment spelled with escapes, which a server may decode before it routes.
    return any(segment.lower().replace("%2e", ".") in {".", ".."} for segment in path.split("/"))


def _port(text: str) -> bool:
    return _PORT.fullmatch(text) is not None and int(text) <= 65_535


def connector_callback(given: str) -> str | None:
    """An owner-entered callback as its client will send it, or None for one that is refused:
    an `https` address of a host by name, with a path and no query, user or fragment.

    A loopback or other address by number is refused, since only a native client on this machine
    listens there, and those are known by their documents.
    """
    text = given.strip()
    if not 0 < len(text) <= MAX_REDIRECT or not text.isascii() or not text.isprintable():
        return None
    if any(c in text for c in " \\?#@"):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    netloc = parts.netloc.lower()
    if parts.scheme.lower() != "https" or not _dns_name(host):
        return None
    # Names under `localhost` are this machine's, as RFC 6761 reserves them.
    if host.endswith(".localhost"):
        return None
    if netloc != host and not _port(netloc.removeprefix(f"{host}:")):
        return None
    if not parts.path or not _PATH.fullmatch(parts.path) or _escaped_dots(parts.path):
        return None
    kept = f"https://{netloc}{parts.path}"
    # Shown on the Access page and the consent page; a token pasted into it is refused.
    if Redactor().redact(kept) != kept:
        return None
    return kept


# A loopback callback as a registered client may give it: plain http to this machine by the name
# or address native clients use, an explicit port and a path.
_LOOPBACK = re.compile(
    r"http://(?P<host>127\.0\.0\.1|localhost)(?::(?P<port>[1-9][0-9]{0,4}))?(?P<path>/.*)"
)
# An escaped slash or backslash, which a server may decode into another path than the one shown.
_ESCAPED_SEPARATOR = re.compile(r"%(?:2f|5c)", re.IGNORECASE)


def registered_callback(given: str) -> bool:
    """Whether a client registering itself may name this callback, exactly as it is written: an
    `https` address as an owner may enter for a connector, or a loopback one, with its port or
    without one, either way accepted on any port at authorisation as RFC 8252 asks.

    Nothing is normalised, since the client sends at authorisation what it registered, and a
    callback kept other than as given would never match.
    """
    if _ESCAPED_SEPARATOR.search(given):
        return False
    if given.startswith("https://"):
        return connector_callback(given) == given
    found = _LOOPBACK.fullmatch(given)
    if found is None or len(given) > MAX_REDIRECT:
        return False
    if found["port"] is not None and not _port(found["port"]):
        return False
    path = found["path"]
    if not given.isascii() or not given.isprintable() or any(c in path for c in " \\?#@"):
        return False
    if not _PATH.fullmatch(path) or _escaped_dots(path):
        return False
    return Redactor().redact(given) == given
