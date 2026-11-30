"""The hub's side of an agent, against the real relay served over TLS with the fake Docker behind
it: reads equal the local source's, the certificate is pinned before the token goes anywhere,
and every failure is one of the hub's fixed sentences."""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

import panoptes
from conftest import AGENT_TOKEN
from fakes.agent import ADDRESS, ServedAgent
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.agent import relay
from panoptes.sources.agent_client import (
    AGENT_CERT_CHANGED,
    AGENT_PROTOCOL,
    AGENT_REVOKED,
    AGENT_TOKEN_REFUSED,
    AGENT_UNREACHABLE,
    Hello,
    _hello_from,
    connect_agent,
    hello,
    read_certificate,
    revoke,
)
from panoptes.sources.base import ConnectionLost, LogRead, SourceUnreachable
from panoptes.sources.docker import DockerSource

type Agent = tuple[FakeDocker, str, int, str, str]

WRONG_TOKEN = "wrong-agent-token-not-real"  # noqa: S105  (made up for the tests)
BASE_NS = 1_700_000_000_000_000_000
SECOND = 1_000_000_000
PLAIN = "0123456789ab" * 4 + "0" * 16
TERMINAL = "fedcba987654" * 4 + "f" * 16


@pytest.fixture(autouse=True)
def token_in_no_log(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    for name in ("httpx", "httpcore", "panoptes", "uvicorn", "asyncio"):
        caplog.set_level(logging.DEBUG, logger=name)
    yield
    # At teardown, caplog.records holds only the teardown's own.
    records = caplog.get_records("setup") + caplog.get_records("call") + caplog.records
    for record in records:
        text = record.getMessage() + repr(record.args) + repr(record.exc_info)
        assert AGENT_TOKEN not in text and WRONG_TOKEN not in text


@pytest.fixture
async def sources(agent_server: Agent) -> AsyncIterator[tuple[DockerSource, DockerSource]]:
    fake, address, port, cert, token = agent_server
    local = DockerSource(client_for(fake))
    remote = connect_agent(address, port, cert, token)
    yield local, remote
    await local.aclose()
    await remote.aclose()


def lines(start: int, count: int) -> list[tuple[int, bool, bytes]]:
    return [
        (BASE_NS + i * SECOND, i % 3 == 0, f"line {i} of the log".encode())
        for i in range(start, start + count)
    ]


async def read_window(source: DockerSource, container: str, until_ns: int | None) -> LogRead:
    return await source.read_logs(
        container, since_ns=BASE_NS + 2 * SECOND, until_ns=until_ns, tail=8, max_line_bytes=4096
    )


async def test_remote_reads_equal_local(
    agent_server: Agent,
    sources: tuple[DockerSource, DockerSource],
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = agent_server[0]
    fake.add(FakeContainer(id=PLAIN, name="web", lines=lines(0, 30)))
    fake.add(FakeContainer(id=TERMINAL, name="shell", tty=True, lines=lines(0, 12)))
    local, remote = sources

    streams = await local.list_streams()
    assert await remote.list_streams() == streams
    for stream in streams:
        read = {"start_ns": 0, "limit": 10, "max_line_bytes": 4096, "max_bytes": 1 << 20}
        first = await local.fetch_logs(stream, checkpoint=None, **read)
        assert await remote.fetch_logs(stream, checkpoint=None, **read) == first
        fake.containers[stream.container_id].lines.extend(lines(40, 5))
        second = await local.fetch_logs(stream, checkpoint=first.checkpoint, **read)
        assert second.lines
        assert await remote.fetch_logs(stream, checkpoint=first.checkpoint, **read) == second

    for container in (PLAIN, TERMINAL):
        for until_ns in (None, BASE_NS + 20 * SECOND):
            expected = await read_window(local, container, until_ns)
            assert expected.lines
            assert await read_window(remote, container, until_ns) == expected
    assert await remote.host_name() == await local.host_name()
    # So that the check of every record for the token is not of none.
    assert {"httpx", "httpcore.http11"} <= {record.name for record in caplog.records}


async def test_hello_reports_the_agent(agent_server: Agent) -> None:
    _, address, port, cert, token = agent_server
    assert await hello(address, port, cert, token) == Hello(1, panoptes.__version__, None)
    source = connect_agent(address, port, cert, token)
    try:
        await source.list_streams()
    finally:
        await source.aclose()
    # Docker's API version as its last reply through the agent named it.
    assert await hello(address, port, cert, token) == Hello(1, panoptes.__version__, "1.47")


async def test_certificate_read_sends_no_token(
    agent_server: Agent, served_agent: ServedAgent
) -> None:
    _, address, port, cert, _ = agent_server
    assert await read_certificate(address, port) == cert
    assert served_agent.requests == []


async def test_changed_certificate_is_refused_before_the_token(
    agent_server: Agent, served_agent: ServedAgent, tmp_path: Path
) -> None:
    fake, address, port, cert, token = agent_server
    fake.add(FakeContainer(id=PLAIN, name="web", lines=lines(0, 3)))
    source = connect_agent(address, port, cert, token)
    try:
        assert [s.name for s in await source.list_streams()] == ["web"]
        await served_agent.restart_as(tmp_path / "reinstalled")
        assert served_agent.port == port and served_agent.cert_pem != cert
        with pytest.raises(ConnectionLost) as raised:
            await source.list_streams()
        assert str(raised.value) == AGENT_CERT_CHANGED
    finally:
        await source.aclose()
    with pytest.raises(SourceUnreachable) as said:
        await hello(address, port, cert, token)
    assert str(said.value) == AGENT_CERT_CHANGED
    assert await revoke(address, port, cert, token) is False
    assert not any("authorization" in headers for _, headers in served_agent.requests)
    assert served_agent.requests == []
    # The new certificate can still be read to be checked again.
    assert await read_certificate(address, port) == served_agent.cert_pem


async def test_protocol_mismatch(agent_server: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
    fake, address, port, cert, token = agent_server
    monkeypatch.setattr(relay, "PROTOCOL", 2)
    with pytest.raises(SourceUnreachable) as said:
        await hello(address, port, cert, token)
    assert str(said.value) == AGENT_PROTOCOL
    source = connect_agent(address, port, cert, token)
    try:
        with pytest.raises(ConnectionLost) as raised:
            await source.list_streams()
        assert str(raised.value) == AGENT_PROTOCOL
    finally:
        await source.aclose()
    assert fake.requests == []


async def test_hello_is_asked_before_each_listing(
    agent_server: Agent, served_agent: ServedAgent
) -> None:
    fake, address, port, cert, token = agent_server
    fake.add(FakeContainer(id=PLAIN, name="web", lines=lines(0, 3)))
    source = connect_agent(address, port, cert, token)
    try:
        [stream] = await source.list_streams()
        read = {"start_ns": 0, "limit": 10, "max_line_bytes": 4096, "max_bytes": 1 << 20}
        await source.fetch_logs(stream, checkpoint=None, **read)
        await source.list_streams()
    finally:
        await source.aclose()
    paths = [path for path, _ in served_agent.requests]
    # A hello before each listing and before nothing else: the reads in between ask none.
    assert f"/containers/{PLAIN}/logs" in paths
    hellos = [i for i, path in enumerate(paths) if path == "/panoptes/hello"]
    listings = [i for i, path in enumerate(paths) if path == "/containers/json"]
    assert len(listings) == 2
    assert hellos == [i - 1 for i in listings]


async def test_protocol_changed_between_passes_of_one_source(
    agent_server: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, address, port, cert, token = agent_server
    fake.add(FakeContainer(id=PLAIN, name="web", lines=lines(0, 3)))
    source = connect_agent(address, port, cert, token)
    try:
        assert [s.name for s in await source.list_streams()] == ["web"]
        read_before = len(fake.requests)
        # The agent is upgraded while the source stays open, its connection kept alive.
        monkeypatch.setattr(relay, "PROTOCOL", 2)
        with pytest.raises(ConnectionLost) as raised:
            await source.list_streams()
        assert str(raised.value) == AGENT_PROTOCOL
        assert len(fake.requests) == read_before
        monkeypatch.setattr(relay, "PROTOCOL", 1)
        assert [s.name for s in await source.list_streams()] == ["web"]
    finally:
        await source.aclose()


async def test_wrong_and_revoked_token(agent_server: Agent) -> None:
    fake, address, port, cert, token = agent_server
    fake.add(FakeContainer(id=PLAIN, name="web", lines=lines(0, 3)))
    wrong = connect_agent(address, port, cert, WRONG_TOKEN)
    try:
        with pytest.raises(ConnectionLost) as raised:
            await wrong.list_streams()
        assert str(raised.value) == AGENT_TOKEN_REFUSED
    finally:
        await wrong.aclose()
    with pytest.raises(SourceUnreachable) as said:
        await hello(address, port, cert, WRONG_TOKEN)
    assert str(said.value) == AGENT_TOKEN_REFUSED
    assert await revoke(address, port, cert, WRONG_TOKEN) is False

    source = connect_agent(address, port, cert, token)
    try:
        [stream] = await source.list_streams()
        assert await revoke(address, port, cert, token) is True
        # Revoked while the source was open, after its hello: the read itself is refused.
        with pytest.raises(ConnectionLost) as raised:
            await source.fetch_logs(
                stream, checkpoint=None, start_ns=0, limit=10, max_line_bytes=4096, max_bytes=4096
            )
        assert str(raised.value) == AGENT_REVOKED
    finally:
        await source.aclose()
    fresh = connect_agent(address, port, cert, token)
    try:
        with pytest.raises(ConnectionLost) as raised:
            await fresh.list_streams()
        assert str(raised.value) == AGENT_REVOKED
    finally:
        await fresh.aclose()
    with pytest.raises(SourceUnreachable) as said:
        await hello(address, port, cert, token)
    assert str(said.value) == AGENT_REVOKED
    assert await revoke(address, port, cert, token) is False


async def test_an_address_locked_out_by_others_still_reads_with_the_token(
    agent_server: Agent,
) -> None:
    # Ten bad requests from the hub's own address, as anything sharing it could send.
    _, address, port, cert, token = agent_server
    for _ in range(relay.MAX_FAILURES):
        with pytest.raises(SourceUnreachable):
            await hello(address, port, cert, WRONG_TOKEN)
    source = connect_agent(address, port, cert, token)
    try:
        assert await source.list_streams() is not None
    finally:
        await source.aclose()


async def test_docker_unreachable_behind_the_agent(
    agent_server: Agent, sources: tuple[DockerSource, DockerSource]
) -> None:
    fake, _, port, _, _ = agent_server
    fake.transport_failure = "refuse"
    with pytest.raises(ConnectionLost) as raised:
        await sources[1].list_streams()
    assert str(raised.value) == (
        f"The agent at {ADDRESS}:{port} could not reach Docker on its host; check that Docker "
        "is running there and that the agent's PANOPTES_DOCKER_HOST points at it."
    )


async def test_docker_refusing_behind_the_agent_is_not_a_token_refusal(
    agent_server: Agent, sources: tuple[DockerSource, DockerSource]
) -> None:
    fake, _, port, _, _ = agent_server
    fake.fail_status = 403
    with pytest.raises(SourceUnreachable) as raised:
        await sources[1].list_streams()
    assert not isinstance(raised.value, ConnectionLost)
    assert str(raised.value) == (
        f"Docker through the agent at {ADDRESS}:{port} refused to answer /containers/json "
        "(HTTP 403); if the agent reads Docker through a socket proxy, allow that request in "
        "its settings."
    )
    fake.fail_status = 500
    with pytest.raises(SourceUnreachable) as raised:
        await sources[1].list_streams()
    assert str(raised.value) == (
        f"Docker through the agent at {ADDRESS}:{port} answered /containers/json with HTTP 500."
    )


async def test_agent_down(agent_server: Agent, served_agent: ServedAgent) -> None:
    _, address, port, cert, token = agent_server
    source = connect_agent(address, port, cert, token)
    try:
        await source.list_streams()
        await served_agent.stop()
        with pytest.raises(ConnectionLost) as raised:
            await source.list_streams()
        assert str(raised.value) == AGENT_UNREACHABLE
    finally:
        await source.aclose()
    for attempt in (read_certificate(address, port), hello(address, port, cert, token)):
        with pytest.raises(SourceUnreachable) as said:
            await attempt
        assert str(said.value) == AGENT_UNREACHABLE
    assert await revoke(address, port, cert, token) is False


async def test_a_listener_without_tls_is_unreachable(unused_tcp_port: int) -> None:
    async def plain(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(plain, ADDRESS, unused_tcp_port)
    try:
        with pytest.raises(SourceUnreachable) as said:
            await read_certificate(ADDRESS, unused_tcp_port)
        assert str(said.value) == AGENT_UNREACHABLE
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, b"not json"),
        (200, b"[1]"),
        (200, b'{"protocol": true, "version": "1.0.0", "docker_api": null}'),
        (200, b'{"protocol": 1, "version": 1, "docker_api": null}'),
        (200, b'{"protocol": 1, "version": "' + b"9" * 65 + b'", "docker_api": null}'),
        (200, b'{"protocol": 1, "version": "1.0.0", "docker_api": 147}'),
        (200, b'{"protocol": 1, "version": "1.0.0", "docker_api": "' + b"1" * 17 + b'"}'),
        (404, b'{"message": "The agent does not relay this path."}'),
        (401, b'{"message": "Something else."}'),
    ],
)
def test_a_reply_that_is_not_this_protocols_hello(status: int, body: bytes) -> None:
    with pytest.raises(SourceUnreachable) as said:
        _hello_from(status, body)
    assert str(said.value) == AGENT_PROTOCOL
