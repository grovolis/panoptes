"""The consent transaction: what a client asked for, held by the hub while the owner decides.

`/oauth/authorize` opens one and hands the browser its handle in a cookie, never in an address, so
that the consent page can be reached only from the browser the request came to, and a link to it
grants nothing. Each is used once and lasts ten minutes. They are kept in memory: a restart ends
them, and the owner asks again from the assistant.
"""

import secrets
from collections import OrderedDict
from dataclasses import dataclass

from panoptes.auth.grants import Audience, Scope
from panoptes.auth.sessions import token_hash

CONSENT_COOKIE = "__Host-panoptes_consent"
LIFETIME_MS = 600_000
MOST_OPEN = 20


def new_request_id() -> str:
    return secrets.token_urlsafe(16)


@dataclass(frozen=True)
class Asking:
    """A client's request, exactly as admitted at `/oauth/authorize`."""

    # Public, unlike the handle: the page reads it with the request and sends it back with the
    # owner's answer, so that an answer is only ever for the request the owner was shown, even if
    # another request has replaced the cookie meanwhile.
    id: str
    client_id: str
    redirect_uri: str
    challenge: str
    resource: str
    audience: Audience
    # The listener's address, sent back as `iss` with the answer (RFC 9207).
    issuer: str
    scopes: frozenset[Scope]
    state: str | None
    opened_ms: int

    @property
    def expires_ms(self) -> int:
        return self.opened_ms + LIFETIME_MS


class Consents:
    """The open transactions, by the hash of each handle, oldest first."""

    def __init__(self) -> None:
        self._open: OrderedDict[str, Asking] = OrderedDict()

    def __len__(self) -> int:
        return len(self._open)

    def open(self, asking: Asking) -> str:
        """Hold the request, and return the handle the browser's cookie carries."""
        self._forget_ended(asking.opened_ms)
        # The oldest gives way rather than the newest being refused, so that requests from
        # elsewhere can delay an owner's consent but never stop the owner asking again.
        while len(self._open) >= MOST_OPEN:
            self._open.popitem(last=False)
        handle = secrets.token_urlsafe(32)
        self._open[token_hash(handle)] = asking
        return handle

    def peek(self, handle: str | None, now_ms: int) -> Asking | None:
        if not handle:
            return None
        self._forget_ended(now_ms)
        return self._open.get(token_hash(handle))

    def take(self, handle: str | None, now_ms: int) -> Asking | None:
        """The request, which no later call finds: each is decided once."""
        if not handle:
            return None
        self._forget_ended(now_ms)
        return self._open.pop(token_hash(handle), None)

    def _forget_ended(self, now_ms: int) -> None:
        ended = [key for key, asking in self._open.items() if asking.expires_ms <= now_ms]
        for key in ended:
            del self._open[key]
