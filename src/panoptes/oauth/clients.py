"""The clients the hub lets ask for a grant, and where each may be sent back.

An allowlist, looked up without a request to anywhere: the hub holds the Docker socket, so it never
fetches a document on a stranger's say-so. A client is either one the hub ships knowing by the
address of its metadata document, sent back only to its loopback callback with the port alone
varying, or a connector client the owner made, sent back only to its fixed callbacks. Any other
client is refused before anything else is done for it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.pipeline.redact import Redactor
from panoptes.store.oauth_clients import ClientKind, find_connector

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
    # A connector client's callbacks, compared whole.
    redirect_uris: tuple[str, ...] = ()
    # A known native client's callback, with any port.
    loopback: re.Pattern[str] | None = None

    def accepts(self, redirect_uri: str) -> bool:
        """Whether the browser may be sent back to this address with a code for this client."""
        if len(redirect_uri) > MAX_REDIRECT:
            return False
        if redirect_uri in self.redirect_uris:
            return True
        if self.loopback is None:
            return False
        # Matched on the text as sent, never a parse of it, so that no parser's reading of an
        # odd address can differ from the browser's.
        found = self.loopback.fullmatch(redirect_uri)
        return found is not None and 0 < int(found["port"]) <= 65_535


def _loopback(hosts: tuple[str, ...], path: str) -> re.Pattern[str]:
    # Plain http, as RFC 8252 has a native client listen on the loopback interface; a port of one to
    # five digits without a leading zero, its range checked in accepts().
    either = "|".join(re.escape(host) for host in hosts)
    return re.compile(rf"http://(?:{either}):(?P<port>[1-9][0-9]{{0,4}}){re.escape(path)}")


def _document(client_id: str, name: str, hosts: tuple[str, ...]) -> tuple[str, Client]:
    client = Client(client_id, "document", name, loopback=_loopback(hosts, "/callback"))
    return client_id, client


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
    stored = await find_connector(conn, client_id)
    if stored is None:
        return None
    return Client(stored.client_id, stored.kind, stored.name, redirect_uris=stored.redirect_uris)


class Refused(StrEnum):
    # Neither is sent back to the client's redirect: OAuth tells the owner, not a redirect it
    # cannot trust, when the client or its redirect is wrong.
    UNKNOWN_CLIENT = "unknown_client"
    BAD_REDIRECT = "bad_redirect"


async def admit_client(
    conn: AsyncConnection, client_id: str | None, redirect_uri: str | None
) -> Client | Refused:
    """The first thing done for a request that names a client: the client, if the hub knows it
    and may send the browser back where the request asks, or why not."""
    client = None if client_id is None else await resolve_client(conn, client_id)
    if client is None:
        return Refused.UNKNOWN_CLIENT
    if redirect_uri is None or not client.accepts(redirect_uri):
        return Refused.BAD_REDIRECT
    return client


_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Segments of RFC 3986 characters, none empty but the last, none `.` or `..`, and `%` only as an
# escape: a client sends its callback as written, so one a browser would rewrite is never sent.
_SEGMENT = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_PATH = re.compile(rf"(?:/(?!\.\.?(?:/|$)){_SEGMENT}+)*/?")
_PORT = re.compile(r"[1-9][0-9]{0,4}")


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
    if parts.scheme.lower() != "https" or not _HOST.fullmatch(host):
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
