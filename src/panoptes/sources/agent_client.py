"""The hub's side of an agent: a Docker host read through the agent's relay over pinned TLS.

The certificate pinned when the host was added is the only one trusted, and the handshake is
checked against it before any request, and so the token, is sent. A remote host is read by the
same `DockerSource` as the local one, with its failures worded for an agent.
"""

import asyncio
import contextlib
import json
import ssl
from dataclasses import dataclass

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from panoptes.agent.protocol import PROTOCOL
from panoptes.sources.base import ConnectionLost, SourceUnreachable
from panoptes.sources.docker import (
    AGENT_CERT_CHANGED,
    AGENT_PROTOCOL,
    AGENT_REVOKED,
    AGENT_TOKEN_REFUSED,
    AGENT_UNREACHABLE,
    CONNECT_TIMEOUT,
    READ_TIMEOUT,
    DockerSource,
    agent_connect_failure,
    agent_refusal,
    read_start,
)

__all__ = [
    "AGENT_CERT_CHANGED",
    "AGENT_PROTOCOL",
    "AGENT_REVOKED",
    "AGENT_TOKEN_REFUSED",
    "AGENT_UNREACHABLE",
    "Hello",
    "connect_agent",
    "hello",
    "pinned_context",
    "read_certificate",
    "revoke",
]

HELLO_PATH = "/panoptes/hello"
REVOKE_PATH = "/panoptes/revoke"
LISTING_PATH = "/containers/json"
# The agent's hello is a few dozen bytes; anything longer is not one.
_HELLO_BYTES = 4096
_MAX_VERSION = 64
_MAX_DOCKER_API = 16


@dataclass(frozen=True)
class Hello:
    protocol: int
    version: str
    docker_api: str | None


def pinned_context(cert_pem: str) -> ssl.SSLContext:
    """A TLS context that trusts exactly this certificate, and nothing else."""
    # Given `cadata`, the default context loads no system roots.
    context = ssl.create_default_context(cadata=cert_pem)
    # The agent's certificate names no host: it is trusted for being the one pinned.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    # The pinned certificate is self-signed and not a CA; this lets it be its own trust anchor.
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


async def read_certificate(address: str, port: int, *, timeout: float = 10.0) -> str:  # noqa: ASYNC109
    """The agent's certificate as PEM, for its fingerprint to be shown and checked.

    The handshake is not verified, since this is how the certificate becomes known, and that is
    safe because nothing is sent over the connection after it: no request and no token.
    """
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        async with asyncio.timeout(timeout):
            _, writer = await asyncio.open_connection(_host(address), port, ssl=context)
            try:
                ssl_object = writer.get_extra_info("ssl_object")
                der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
    except OSError, TimeoutError:
        raise SourceUnreachable(AGENT_UNREACHABLE) from None
    if not der:
        raise SourceUnreachable(AGENT_UNREACHABLE)
    try:
        cert = x509.load_der_x509_certificate(der)
    except ValueError:
        raise SourceUnreachable(AGENT_UNREACHABLE) from None
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


async def hello(address: str, port: int, cert_pem: str, token: str) -> Hello:
    async with _client(address, port, cert_pem, token) as client:
        try:
            async with client.stream("GET", HELLO_PATH) as response:
                return _hello_from(response.status_code, await read_start(response, _HELLO_BYTES))
        except httpx.HTTPError as exc:
            raise SourceUnreachable(_failure(exc)) from None


async def revoke(address: str, port: int, cert_pem: str, token: str) -> bool:
    """Tell the agent to refuse the token from now on, and say whether it confirmed it."""
    async with _client(address, port, cert_pem, token) as client:
        try:
            response = await client.post(REVOKE_PATH)
        except httpx.HTTPError:
            return False
    return response.status_code == httpx.codes.NO_CONTENT


def connect_agent(address: str, port: int, cert_pem: str, token: str) -> DockerSource:
    client = _client(address, port, cert_pem, token, hello_first=True)
    return DockerSource(client, remote=True)


class _HelloFirst(httpx.AsyncBaseTransport):
    """Asks the agent's hello before the source's first request and before each listing, which
    starts every pass, and refuses to go on with an agent of another protocol, whose replies the
    source could misread.

    Once is not enough: an agent restarted for an upgrade closes its connections, and httpcore
    opens new ones without the source seeing an error.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner
        self._checked = False
        self._lock = asyncio.Lock()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        listing = request.url.path == LISTING_PATH
        if listing or not self._checked:
            async with self._lock:
                if listing or not self._checked:
                    self._checked = False
                    await self._hello(request)
                    self._checked = True
        return await self._inner.handle_async_request(request)

    async def _hello(self, request: httpx.Request) -> None:
        asked = httpx.Request(
            "GET",
            request.url.copy_with(path=HELLO_PATH, query=None),
            headers={"Authorization": request.headers["Authorization"]},
            # The client's time-outs travel with each request, not with the transport.
            extensions={"timeout": request.extensions.get("timeout", {})},
        )
        response = await self._inner.handle_async_request(asked)
        try:
            body = bytearray()
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) >= _HELLO_BYTES:
                    break
        finally:
            await response.aclose()
        try:
            _hello_from(response.status_code, bytes(body[:_HELLO_BYTES]))
        except SourceUnreachable as exc:
            raise ConnectionLost(str(exc)) from None

    async def aclose(self) -> None:
        await self._inner.aclose()


def _hello_from(status: int, body: bytes) -> Hello:
    if status != httpx.codes.OK:
        raise SourceUnreachable(agent_refusal(status, body) or AGENT_PROTOCOL)
    try:
        parsed = json.loads(body)
    except ValueError, RecursionError:
        raise SourceUnreachable(AGENT_PROTOCOL) from None
    if not isinstance(parsed, dict):
        raise SourceUnreachable(AGENT_PROTOCOL)
    protocol, version, docker_api = (parsed.get(k) for k in ("protocol", "version", "docker_api"))
    if (
        type(protocol) is not int
        or protocol != PROTOCOL
        or not isinstance(version, str)
        or len(version) > _MAX_VERSION
        or not (docker_api is None or isinstance(docker_api, str))
        or len(docker_api or "") > _MAX_DOCKER_API
    ):
        raise SourceUnreachable(AGENT_PROTOCOL)
    return Hello(protocol, version, docker_api)


def _failure(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return agent_connect_failure(exc)
    return AGENT_UNREACHABLE


def _client(
    address: str, port: int, cert_pem: str, token: str, *, hello_first: bool = False
) -> httpx.AsyncClient:
    transport: httpx.AsyncBaseTransport = httpx.AsyncHTTPTransport(
        verify=pinned_context(cert_pem), trust_env=False
    )
    if hello_first:
        transport = _HelloFirst(transport)
    host = _host(address)
    return httpx.AsyncClient(
        transport=transport,
        base_url=f"https://[{host}]:{port}" if ":" in host else f"https://{host}:{port}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT),
        # A redirect would take the token to wherever it pointed.
        follow_redirects=False,
        trust_env=False,
    )


def _host(address: str) -> str:
    """The address as a socket takes it: an IPv6 address without its brackets."""
    return address.removeprefix("[").removesuffix("]")
