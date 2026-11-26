"""Who the client is, and over which scheme, behind a reverse proxy.

Uvicorn's own handling of the forwarded headers replaces the connection's address with the
client's, so that the proxy's address is gone by the time a route runs. Sign-in by header needs
both: the lockout follows the client, while trusting a proxy's say-so follows the connection. This
reads the headers by the same rules and keeps the connection's address in the scope as well.
"""

import ipaddress
from collections.abc import Sequence
from functools import lru_cache

from starlette.types import ASGIApp, Receive, Scope, Send

# The address of the connection itself, which is the proxy's when there is one. `scope["client"]`
# is the client's, once a trusted proxy has named it.
PEER_KEY = "panoptes.peer"

_SCHEMES = frozenset({"http", "https", "ws", "wss"})

_Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _address(value: str) -> _Address | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    # A dual-stack listener reports an IPv4 peer as ::ffff:a.b.c.d, which would otherwise miss the
    # IPv4 entry that trusts it.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


@lru_cache(maxsize=64)
def _networks(trusted: str) -> tuple[_Network, ...]:
    # The settings have checked these; an entry that does not parse is left out and trusts no one.
    found: list[_Network] = []
    for entry in trusted.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            found.append(ipaddress.ip_network(entry))
        except ValueError:
            continue
    return tuple(found)


def _in(networks: Sequence[_Network], address: str) -> bool:
    parsed = _address(address)
    if parsed is None:
        return False
    return any(parsed.version == network.version and parsed in network for network in networks)


def trusts(trusted: str, address: str) -> bool:
    """Whether `address` is one of the comma-separated addresses and networks in `trusted`."""
    return _in(_networks(trusted), address)


def _host(entry: str) -> str:
    """The address in one X-Forwarded-For entry, which a proxy may write with a port."""
    entry = entry.strip()
    if entry.startswith("["):
        end = entry.find("]")
        return entry[1:end] if end != -1 else entry
    if entry.count(":") == 1:
        return entry.rsplit(":", 1)[0]
    return entry


def _client(networks: Sequence[_Network], forwarded: str) -> str:
    hosts = [_host(entry) for entry in forwarded.split(",")]
    # Each proxy appends the address it saw, so the right-hand end is the most trustworthy; what a
    # client wrote itself sits to the left of it.
    for host in reversed(hosts):
        if not _in(networks, host):
            return host
    # Every hop is a proxy of ours, so the client is the first of them.
    return hosts[0]


class Forwarded:
    """Takes the client address and scheme from a trusted proxy's headers, as Uvicorn does."""

    def __init__(self, app: ASGIApp, trusted: str) -> None:
        self.app = app
        self._networks = _networks(trusted)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        peer = client[0] if client else None
        scope[PEER_KEY] = peer or "unknown"
        if peer is not None and _in(self._networks, peer):
            self._believe(scope)
        await self.app(scope, receive, send)

    def _believe(self, scope: Scope) -> None:
        proto: str | None = None
        forwarded: list[str] = []
        for name, value in scope["headers"]:
            if name == b"x-forwarded-proto":
                proto = value.decode("latin1").strip()
            elif name == b"x-forwarded-for":
                forwarded.append(value.decode("latin1"))
        if proto in _SCHEMES:
            scope["scheme"] = proto.replace("http", "ws") if scope["type"] == "websocket" else proto
        if forwarded:
            address = _client(self._networks, ", ".join(forwarded))
            # An empty header names no one; the connection's own address stays.
            if address:
                scope["client"] = (address, 0)
