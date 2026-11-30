from collections.abc import Iterable
from typing import Any

import pytest
from starlette.requests import Request
from starlette.types import Receive, Scope, Send

from panoptes.api.forwarded import PEER_KEY, PROXIED_KEY, Forwarded, trusts
from panoptes.api.guard import client_address, peer_address
from panoptes.commands import server_options
from panoptes.config import Settings

Seen = dict[str, Any]


async def _noop_receive() -> dict[str, Any]:
    return {"type": "http.disconnect"}


def _recording() -> tuple[Forwarded, Seen]:
    seen: Seen = {}

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.update(scope)

    return app, seen  # type: ignore[return-value]


async def _call(
    trusted: str,
    *,
    peer: str | None,
    headers: Iterable[tuple[str, str]] = (),
    kind: str = "http",
    scheme: str | None = None,
    secret: bytes | None = None,
) -> Seen:
    app, seen = _recording()

    async def send(message: dict[str, Any]) -> None:
        raise AssertionError(message)

    scope: Scope = {
        "type": kind,
        "scheme": scheme or ("ws" if kind == "websocket" else "http"),
        "client": None if peer is None else (peer, 50000),
        "headers": [(name.lower().encode(), value.encode("latin1")) for name, value in headers],
    }
    await Forwarded(app, trusted, secret)(scope, _noop_receive, send)  # type: ignore[arg-type]
    return seen


async def test_untrusted_peer_ignores_forwarded_headers() -> None:
    seen = await _call(
        "",
        peer="198.51.100.7",
        headers=[("X-Forwarded-For", "192.0.2.1"), ("X-Forwarded-Proto", "https")],
    )
    assert seen["client"] == ("198.51.100.7", 50000)
    assert seen["scheme"] == "http"
    assert seen[PEER_KEY] == "198.51.100.7"


async def test_a_trusted_address_that_is_not_the_peer_changes_nothing() -> None:
    seen = await _call(
        "172.18.0.0/16",
        peer="198.51.100.7",
        headers=[("X-Forwarded-For", "192.0.2.1")],
    )
    assert seen["client"] == ("198.51.100.7", 50000)


async def test_trusted_peer_takes_rightmost_untrusted_address() -> None:
    seen = await _call(
        "172.18.0.0/16",
        peer="172.18.0.2",
        headers=[("X-Forwarded-For", "192.0.2.9, 192.0.2.1, 172.18.0.3")],
    )
    assert seen["client"][0] == "192.0.2.1"
    assert seen[PEER_KEY] == "172.18.0.2"


async def test_repeated_forwarded_for_headers_are_read_as_one_list() -> None:
    seen = await _call(
        "172.18.0.0/16",
        peer="172.18.0.2",
        headers=[("X-Forwarded-For", "192.0.2.9"), ("X-Forwarded-For", "192.0.2.1, 172.18.0.3")],
    )
    assert seen["client"][0] == "192.0.2.1"


async def test_trusted_peer_takes_forwarded_scheme() -> None:
    headers = [("X-Forwarded-Proto", "https")]
    assert (await _call("172.18.0.2", peer="172.18.0.2", headers=headers))["scheme"] == "https"
    seen = await _call("172.18.0.2", peer="172.18.0.2", headers=headers, kind="websocket")
    assert seen["scheme"] == "wss"
    seen = await _call(
        "172.18.0.2", peer="172.18.0.2", headers=[("X-Forwarded-Proto", "http")], kind="websocket"
    )
    assert seen["scheme"] == "ws"


@pytest.mark.parametrize("proto", ["ftp", "", "HTTPS "])
async def test_an_unknown_scheme_is_ignored(proto: str) -> None:
    seen = await _call(
        "172.18.0.2", peer="172.18.0.2", headers=[("X-Forwarded-Proto", proto)], scheme="http"
    )
    assert seen["scheme"] == "http"


async def test_ipv4_mapped_peer_is_matched() -> None:
    seen = await _call(
        "172.18.0.2",
        peer="::ffff:172.18.0.2",
        headers=[("X-Forwarded-For", "192.0.2.1")],
    )
    assert seen["client"][0] == "192.0.2.1"
    assert seen[PEER_KEY] == "::ffff:172.18.0.2"


async def test_every_hop_trusted_keeps_leftmost() -> None:
    seen = await _call(
        "172.18.0.0/16",
        peer="172.18.0.2",
        headers=[("X-Forwarded-For", "172.18.0.9, 172.18.0.3")],
    )
    assert seen["client"][0] == "172.18.0.9"


async def test_an_empty_forwarded_for_keeps_the_peer() -> None:
    seen = await _call("172.18.0.2", peer="172.18.0.2", headers=[("X-Forwarded-For", "")])
    assert seen["client"] == ("172.18.0.2", 50000)


async def test_a_name_in_forwarded_for_is_an_untrusted_client() -> None:
    seen = await _call(
        "172.18.0.2", peer="172.18.0.2", headers=[("X-Forwarded-For", "not-an-address")]
    )
    assert seen["client"][0] == "not-an-address"


async def test_a_peer_with_no_address_trusts_nothing() -> None:
    seen = await _call("172.18.0.2", peer=None, headers=[("X-Forwarded-For", "192.0.2.1")])
    assert seen["client"] is None
    assert seen[PEER_KEY] == "unknown"


async def test_non_http_scope_passes_through() -> None:
    app, seen = _recording()
    scope: Scope = {"type": "lifespan"}

    async def send(message: dict[str, Any]) -> None:
        raise AssertionError(message)

    await Forwarded(app, "172.18.0.2")(scope, _noop_receive, send)  # type: ignore[arg-type]
    assert seen == {"type": "lifespan"}


SECRET = b"s" * 40
TRUSTED = "172.18.0.0/16"
FORWARDED = [("X-Forwarded-For", "192.0.2.1"), ("X-Forwarded-Proto", "https")]


def _header_names(seen: Seen) -> list[bytes]:
    return [name for name, _value in seen["headers"]]


@pytest.mark.parametrize(
    "given",
    [[], [("X-Panoptes-Proxy-Secret", "w" * 40)], [("X-Panoptes-Proxy-Secret", "s" * 39)]],
)
async def test_with_a_secret_a_trusted_peer_without_it_keeps_its_address_and_scheme(
    given: list[tuple[str, str]],
) -> None:
    seen = await _call(TRUSTED, peer="172.18.0.2", headers=[*FORWARDED, *given], secret=SECRET)
    assert seen["client"] == ("172.18.0.2", 50000)
    assert seen["scheme"] == "http"
    assert PROXIED_KEY not in seen
    assert b"x-panoptes-proxy-secret" not in _header_names(seen)


async def test_with_a_secret_a_trusted_peer_that_sends_it_is_believed() -> None:
    headers = [*FORWARDED, ("X-Panoptes-Proxy-Secret", SECRET.decode())]
    seen = await _call(TRUSTED, peer="172.18.0.2", headers=headers, secret=SECRET)
    assert seen["client"][0] == "192.0.2.1"
    assert seen["scheme"] == "https"
    assert seen[PEER_KEY] == "172.18.0.2"
    assert seen[PROXIED_KEY] is True
    # Gone from the scope, so that nothing after this can read or log it.
    assert b"x-panoptes-proxy-secret" not in _header_names(seen)
    assert b"x-forwarded-for" in _header_names(seen)


async def test_with_a_secret_an_untrusted_peer_that_sends_it_is_not_believed() -> None:
    headers = [*FORWARDED, ("X-Panoptes-Proxy-Secret", SECRET.decode())]
    seen = await _call(TRUSTED, peer="198.51.100.7", headers=headers, secret=SECRET)
    assert seen["client"] == ("198.51.100.7", 50000)
    assert PROXIED_KEY not in seen
    assert b"x-panoptes-proxy-secret" not in _header_names(seen)


async def test_two_secret_headers_are_not_believed_even_when_one_is_right() -> None:
    headers = [
        *FORWARDED,
        ("X-Panoptes-Proxy-Secret", SECRET.decode()),
        ("X-Panoptes-Proxy-Secret", SECRET.decode()),
    ]
    seen = await _call(TRUSTED, peer="172.18.0.2", headers=headers, secret=SECRET)
    assert seen["client"] == ("172.18.0.2", 50000)
    assert PROXIED_KEY not in seen
    assert b"x-panoptes-proxy-secret" not in _header_names(seen)


async def test_a_websocket_with_the_secret_is_believed_too() -> None:
    headers = [*FORWARDED, ("X-Panoptes-Proxy-Secret", SECRET.decode())]
    seen = await _call(TRUSTED, peer="172.18.0.2", headers=headers, secret=SECRET, kind="websocket")
    assert seen["scheme"] == "wss"
    assert seen[PROXIED_KEY] is True


async def test_without_a_secret_no_request_is_proxied() -> None:
    headers = [*FORWARDED, ("X-Panoptes-Proxy-Secret", SECRET.decode())]
    seen = await _call(TRUSTED, peer="172.18.0.2", headers=headers)
    # Today's rule: a trusted peer is believed on its address alone.
    assert seen["client"][0] == "192.0.2.1"
    assert PROXIED_KEY not in seen
    assert b"x-panoptes-proxy-secret" not in _header_names(seen)


@pytest.mark.parametrize(
    ("trusted", "address", "expected"),
    [
        ("", "172.18.0.2", False),
        ("172.18.0.0/16", "172.18.255.1", True),
        ("172.18.0.0/16", "172.19.0.1", False),
        ("192.0.2.1, 198.51.100.0/24", "198.51.100.77", True),
        ("2001:db8::/32", "2001:db8::5", True),
        ("172.18.0.2", "::ffff:172.18.0.2", True),
        # An entry written the way a dual-stack listener reports the peer still names it.
        ("::ffff:172.18.0.2", "172.18.0.2", True),
        ("::ffff:172.18.0.2", "::ffff:172.18.0.2", True),
        ("::ffff:172.18.0.0/112", "172.18.255.1", True),
        ("::ffff:172.18.0.0/112", "::ffff:172.18.0.9", True),
        ("::ffff:172.18.0.0/112", "172.19.0.1", False),
        # Mapped, this would be every IPv4 address, which is never trusted.
        ("::ffff:0.0.0.0/96", "198.51.100.7", False),
        # Start-up refuses halves that together cover everything; were one given, each half
        # trusts only its own addresses and no more.
        ("0.0.0.0/1", "198.51.100.7", False),
        ("0.0.0.0/1", "10.0.0.1", True),
        ("172.18.0.2", "not-an-address", False),
        ("172.18.0.2", "", False),
    ],
)
def test_trusts(trusted: str, address: str, expected: bool) -> None:
    assert trusts(trusted, address) is expected


def test_the_hub_leaves_forwarded_headers_to_its_own_middleware(settings: Settings) -> None:
    options = server_options(settings)
    assert options["proxy_headers"] is False
    assert "forwarded_allow_ips" not in options


def _request(scope_extra: dict[str, Any]) -> Request:
    scope: Scope = {"type": "http", "headers": [], "client": ("192.0.2.1", 50000), **scope_extra}
    return Request(scope)


def test_peer_address_is_the_connections_own() -> None:
    request = _request({"client": ("192.0.2.1", 0), PEER_KEY: "172.18.0.2"})
    assert peer_address(request) == "172.18.0.2"
    assert client_address(request) == "192.0.2.1"


def test_peer_address_falls_back_to_the_client_when_nothing_set_it() -> None:
    assert peer_address(_request({})) == "192.0.2.1"
    assert peer_address(_request({"client": None})) == "unknown"
