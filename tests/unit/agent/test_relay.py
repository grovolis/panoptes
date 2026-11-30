import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, MutableMapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.agent import relay as relay_module
from panoptes.agent.relay import DOCKER_UNREACHABLE, ASGIApp, create_relay

TOKEN = "test-agent-token-not-real"  # noqa: S105  (made up for the tests)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CONTAINER = "0123456789ab" * 2


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def every_record(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    caplog.set_level(logging.DEBUG)
    yield caplog
    # Formatted as a handler would write them, a traceback included.
    formatter = logging.Formatter()
    assert all(TOKEN not in formatter.format(record) for record in caplog.records)
    assert all(TOKEN not in str(record.args) for record in caplog.records)


@pytest.fixture
def fake() -> FakeDocker:
    docker = FakeDocker(api_version="1.47")
    docker.add(
        FakeContainer(
            id=CONTAINER,
            name="web",
            lines=[(1_700_000_000_000_000_000 + i, i % 2 == 1, b"line %d" % i) for i in range(50)],
        )
    )
    return docker


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def relay(fake: FakeDocker, tmp_path: Path, clock: Clock) -> ASGIApp:
    return create_relay(client_for(fake), TOKEN, tmp_path / "revoked", clock=clock, version="0.1.0")


def client(app: ASGIApp, address: str = "192.0.2.10") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(address, 50_000)),
        base_url="https://agent.example.org",
    )


def _receiver() -> Callable[[], Awaitable[dict[str, Any]]]:
    """A server's receive: the request's empty body, then nothing until the client leaves."""
    calls = 0

    async def receive() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls > 1:
            await asyncio.Event().wait()
        return {"type": "http.request", "body": b"", "more_body": False}

    return receive


async def raw_get(app: ASGIApp, raw_path: bytes, query: bytes = b"") -> int:
    """Drive the app with a path exactly as given, which httpx would otherwise normalise."""
    sent: list[MutableMapping[str, Any]] = []

    receive = _receiver()

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": raw_path.decode(),
        "raw_path": raw_path,
        "query_string": query,
        "headers": [(b"authorization", f"Bearer {TOKEN}".encode())],
        "client": ("192.0.2.10", 50_000),
        "server": ("192.0.2.1", 7267),
    }
    await app(scope, receive, send)
    status: int = sent[0]["status"]
    return status


async def test_allowed_reads_reach_docker(
    relay: ASGIApp, fake: FakeDocker, every_record: pytest.LogCaptureFixture
) -> None:
    direct = client_for(fake)
    reads = [
        "/info",
        "/containers/json",
        "/containers/json?all=1",
        "/containers/json?all=0",
        f"/containers/{CONTAINER}/json",
        "/containers/web/json",
        "/containers/missing/json",
        f"/containers/{CONTAINER}/logs?stdout=1&stderr=1&timestamps=1&since=1700000000.000000010",
        f"/containers/{CONTAINER}/logs?stdout=1&stderr=0&timestamps=1&since=0&until=1700000000.5",
        f"/containers/{CONTAINER}/logs?stdout=0&stderr=1&timestamps=1&tail=7",
        f"/containers/{CONTAINER}/logs?stdout=1&stderr=1&timestamps=1&tail=all&since=1",
    ]
    async with client(relay) as agent:
        for path in reads:
            expected = await direct.get(path)
            fake.requests.clear()
            answer = await agent.get(path, headers=AUTH)
            assert answer.status_code == expected.status_code, path
            inspection = path.endswith("/json") and not path.startswith("/containers/json")
            if inspection and answer.is_success:
                # An inspection comes back without the container's environment.
                wanted = expected.json()
                wanted["Config"].pop("Env", None)
                assert answer.json() == wanted, path
            else:
                assert answer.content == expected.content, path
            assert answer.headers.get("content-type") == expected.headers.get("content-type")
            assert fake.requests == [("GET", path)]
    await direct.aclose()


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("HEAD", "/info", 405),
        ("POST", "/info", 405),
        ("DELETE", f"/containers/{CONTAINER}/json", 405),
        ("PUT", "/containers/json", 405),
        ("GET", "/panoptes/revoke", 405),
        ("POST", "/panoptes/hello", 405),
        ("POST", "/containers/x/start", 404),
        ("GET", "/containers/json?all=1&all=0", 400),
        ("GET", "/containers/json?all=1&all=1", 400),
        ("GET", "/containers/json?filters=x", 400),
        ("GET", "/containers/json?all=true", 400),
        ("GET", "/containers/json?all", 400),
        ("GET", "/containers/json?all=1&", 400),
        ("GET", "/info?x=1", 400),
        ("GET", f"/containers/{CONTAINER}/json?size=1", 400),
        ("GET", "/containers/abc/logs?follow=1", 400),
        ("GET", "/containers/abc/logs?stdout=1&follow=0", 400),
        ("GET", "/containers/abc/logs?since=-1", 400),
        ("GET", "/containers/abc/logs?since=12345678901", 400),
        ("GET", "/containers/abc/logs?since=1.1234567890", 400),
        ("GET", "/containers/abc/logs?tail=12345678", 400),
        ("GET", "/containers/abc/logs?tail=-1", 400),
        ("GET", "/containers/abc/logs?timestamps=2", 400),
        ("GET", "/containers/abc/logs?details=1", 400),
        ("GET", "/containers/a%2Fb/json", 400),
        ("GET", "/containers/a%252Fb/json", 400),
        ("GET", "/containers/-web/json", 400),
        ("GET", "/containers/.web/json", 400),
        ("GET", "/containers/" + "a" * 129 + "/json", 400),
        ("GET", "/containers/web/top", 404),
        ("GET", "/containers/web", 404),
        ("GET", "/containers/web/logs/x", 404),
        ("GET", "/info/", 404),
        ("GET", "//info", 404),
        ("GET", "/version", 404),
        ("GET", "/_ping", 404),
        ("GET", "/images/json", 404),
        ("GET", "/v1.47/info", 404),
        ("GET", "/panoptes/other", 404),
    ],
)
async def test_refused_requests_never_reach_docker(
    relay: ASGIApp,
    fake: FakeDocker,
    method: str,
    path: str,
    status: int,
    every_record: pytest.LogCaptureFixture,
) -> None:
    async with client(relay) as agent:
        answer = await agent.request(method, path, headers=AUTH)
    assert answer.status_code == status
    assert fake.requests == []


@pytest.mark.parametrize(
    ("raw_path", "query", "status"),
    [
        (b"/containers/json/../x", b"", 404),
        (b"/containers/../json", b"", 400),
        (b"/containers/./json", b"", 400),
        (b"/containers/%2e%2e/json", b"", 400),
        (b"/containers//json", b"", 400),
        (b"/containers/web/json%3Fsize=1", b"", 404),
        (b"/containers/web%00/json", b"", 400),
        (b"/containers/w%C3%A9b/json", b"", 400),
        (b"/containers/w%ZZb/json", b"", 400),
        (b"/info", b"%61ll=1", 400),
        (b"/containers/json", b"all=%31&all=%31", 400),
    ],
)
async def test_paths_httpx_would_normalise_never_reach_docker(
    relay: ASGIApp, fake: FakeDocker, raw_path: bytes, query: bytes, status: int
) -> None:
    assert await raw_get(relay, raw_path, query) == status
    assert fake.requests == []


async def test_a_percent_encoded_value_is_read_once(relay: ASGIApp, fake: FakeDocker) -> None:
    assert await raw_get(relay, b"/containers/json", b"all=%31") == 200
    assert fake.requests == [("GET", "/containers/json?all=1")]


async def test_token_required(
    relay: ASGIApp, fake: FakeDocker, every_record: pytest.LogCaptureFixture
) -> None:
    for number, headers in enumerate(
        (
            {},
            {"Authorization": "Bearer test-agent-token-wrong"},
            {"Authorization": f"Bearer {TOKEN}x"},
            {"Authorization": f"bearer {TOKEN}"},
            {"Authorization": TOKEN},
            {"Authorization": f"Basic {TOKEN}"},
        )
    ):
        async with client(relay, f"192.0.2.{20 + number}") as agent:
            for path in ("/info", "/version", "/panoptes/hello"):
                answer = await agent.get(path, headers=headers)
                assert answer.status_code == 401
                assert answer.headers["www-authenticate"] == "Bearer"
                assert TOKEN not in answer.text
            assert (await agent.post("/panoptes/revoke", headers=headers)).status_code == 401
    assert fake.requests == []
    assert any("no token" in r.getMessage() for r in every_record.records)
    assert any("wrong token" in r.getMessage() for r in every_record.records)


async def test_lockout(
    relay: ASGIApp, fake: FakeDocker, clock: Clock, every_record: pytest.LogCaptureFixture
) -> None:
    wrong = {"Authorization": "Bearer test-agent-token-wrong"}
    async with client(relay, "192.0.2.10") as agent, client(relay, "192.0.2.11") as other:
        for _ in range(10):
            assert (await agent.get("/info", headers=wrong)).status_code == 401
            clock.now += 30
        # Locked by the tenth, half a minute ago.
        locked_at = clock.now - 30
        assert (await agent.get("/info", headers=wrong)).status_code == 429
        assert (await agent.get("/info")).status_code == 429
        assert (await other.get("/info", headers=wrong)).status_code == 401
        fake.requests.clear()
        clock.now = locked_at + 599
        assert (await agent.get("/info", headers=wrong)).status_code == 429
        assert fake.requests == []
        clock.now = locked_at + 600
        assert (await agent.get("/info", headers=wrong)).status_code == 401
    assert any("192.0.2.10" in r.getMessage() for r in every_record.records)


async def test_the_right_token_is_never_locked_out(relay: ASGIApp, clock: Clock) -> None:
    # The hub's address is shared by anything NATed with it, which could otherwise lock the hub
    # out with ten bad requests; the token has 256 bits, so the lock adds nothing against it.
    wrong = {"Authorization": "Bearer test-agent-token-wrong"}
    async with client(relay, "192.0.2.10") as shared:
        for _ in range(10):
            await shared.get("/info", headers=wrong)
        assert (await shared.get("/info", headers=wrong)).status_code == 429
        assert (await shared.get("/info", headers=AUTH)).status_code == 200
        # Having presented it, the address is spared the lockout for an hour.
        for _ in range(30):
            assert (await shared.get("/info", headers=wrong)).status_code == 401
        assert (await shared.get("/panoptes/hello", headers=AUTH)).status_code == 200
        clock.now += relay_module.VOUCHED_SECONDS
        for _ in range(10):
            await shared.get("/info", headers=wrong)
        assert (await shared.get("/info", headers=wrong)).status_code == 429


async def test_an_inspection_leaves_out_the_containers_environment(
    relay: ASGIApp, fake: FakeDocker
) -> None:
    secret = "synthetic-" + "container-secret"
    fake.add(
        FakeContainer(id=CONTAINER, name="db", labels={"a": "b"}, env=[f"DB_PASSWORD={secret}"])
    )
    async with client(relay) as agent:
        r = await agent.get(f"/containers/{CONTAINER}/json", headers=AUTH)
    assert r.status_code == 200
    assert secret not in r.text
    config = r.json()["Config"]
    assert "Env" not in config
    assert config["Labels"] == {"a": "b"} and config["Image"] == "example/app:1.0"


async def test_failures_older_than_ten_minutes_are_forgotten(relay: ASGIApp, clock: Clock) -> None:
    wrong = {"Authorization": "Bearer test-agent-token-wrong"}
    async with client(relay) as agent:
        for _ in range(30):
            assert (await agent.get("/info", headers=wrong)).status_code == 401
            clock.now += 70
        assert (await agent.get("/info", headers=AUTH)).status_code == 200


async def test_revoke(
    relay: ASGIApp,
    fake: FakeDocker,
    tmp_path: Path,
    clock: Clock,
    every_record: pytest.LogCaptureFixture,
) -> None:
    revoked = tmp_path / "revoked"
    async with client(relay) as agent:
        answer = await agent.post("/panoptes/revoke", headers=AUTH)
        assert answer.status_code == 204 and answer.content == b""
        assert revoked.read_text() == hashlib.sha256(TOKEN.encode()).hexdigest() + "\n"
        assert revoked.stat().st_mode & 0o777 == 0o600
        for method, path in (
            ("GET", "/info"),
            ("GET", "/panoptes/hello"),
            ("POST", "/panoptes/revoke"),
            ("GET", "/version"),
        ):
            assert (await agent.request(method, path, headers=AUTH)).status_code == 403
    assert fake.requests == []
    afresh = create_relay(client_for(fake), TOKEN, revoked, clock=clock, version="0.1.0")
    async with client(afresh) as agent:
        assert (await agent.get("/panoptes/hello", headers=AUTH)).status_code == 403
        # A revoked token is the right one, so its refusals never lock the hub out.
        for _ in range(12):
            assert (await agent.get("/info", headers=AUTH)).status_code == 403
    assert revoked.read_text().count("\n") == 1
    assert fake.requests == []


async def test_a_revoked_token_is_refused_whatever_the_agent_now_holds(
    fake: FakeDocker, tmp_path: Path
) -> None:
    revoked = tmp_path / "revoked"
    revoked.write_text("not a digest\n\n" + hashlib.sha256(TOKEN.encode()).hexdigest() + "\n")
    relay = create_relay(client_for(fake), "test-agent-token-newer", revoked, version="0.1.0")
    async with client(relay) as agent:
        assert (await agent.get("/info", headers=AUTH)).status_code == 403
        newer = {"Authorization": "Bearer test-agent-token-newer"}
        assert (await agent.get("/info", headers=newer)).status_code == 200


async def test_hello(relay: ASGIApp, fake: FakeDocker) -> None:
    async with client(relay) as agent:
        answer = await agent.get("/panoptes/hello", headers=AUTH)
        assert answer.status_code == 200
        assert answer.headers["content-type"] == "application/json"
        # Docker's API version is learnt from its replies: hello itself never calls Docker.
        assert answer.json() == {"protocol": 1, "version": "0.1.0", "docker_api": None}
        assert fake.requests == []
        await agent.get("/info", headers=AUTH)
        answer = await agent.get("/panoptes/hello", headers=AUTH)
        assert answer.json() == {"protocol": 1, "version": "0.1.0", "docker_api": "1.47"}
        assert (await agent.get("/panoptes/hello?x=1", headers=AUTH)).status_code == 400


async def test_hello_ignores_an_api_version_of_another_shape(
    fake: FakeDocker, tmp_path: Path
) -> None:
    fake.api_version = "1.47<script>"
    relay = create_relay(client_for(fake), TOKEN, tmp_path / "revoked", version="0.1.0")
    async with client(relay) as agent:
        await agent.get("/info", headers=AUTH)
        answer = await agent.get("/panoptes/hello", headers=AUTH)
    assert answer.json()["docker_api"] is None


@pytest.mark.parametrize("failure", ["refuse", "permission_denied", "connect_timeout", "reset"])
async def test_docker_unreachable(
    relay: ASGIApp, fake: FakeDocker, failure: Any, every_record: pytest.LogCaptureFixture
) -> None:
    fake.transport_failure = failure
    async with client(relay) as agent:
        answer = await agent.get("/info", headers=AUTH)
    assert answer.status_code == 502
    assert answer.json() == {"message": DOCKER_UNREACHABLE}
    for text in ("refused", "denied", "timed out", "reset", "Errno"):
        assert text not in answer.text
        assert all(text not in r.getMessage() for r in every_record.records)


class _CutShort(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"first part"
        raise httpx.ReadError("connection reset")


class _DockerThatStops(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_CutShort(), request=request)


async def test_a_reply_cut_short_by_docker_is_not_ended_as_whole(tmp_path: Path) -> None:
    upstream = httpx.AsyncClient(transport=_DockerThatStops(), base_url="http://docker")
    relay = create_relay(upstream, TOKEN, tmp_path / "revoked", version="0.1.0")
    sent: list[MutableMapping[str, Any]] = []

    receive = _receiver()

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/info",
        "raw_path": b"/info",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {TOKEN}".encode())],
        "client": ("192.0.2.10", 50_000),
    }
    await relay(scope, receive, send)
    assert sent[0]["status"] == 200
    assert [m["body"] for m in sent[1:]] == [b"first part"]
    # Never ended, so that the server closes the connection on a body still open.
    assert all(m.get("more_body") for m in sent[1:])


async def test_a_reply_cut_short_reaches_the_hub_broken_and_logs_no_traceback(
    tmp_path: Path, every_record: pytest.LogCaptureFixture
) -> None:
    upstream = httpx.AsyncClient(transport=_DockerThatStops(), base_url="http://docker")
    relay = create_relay(upstream, TOKEN, tmp_path / "revoked", version="0.1.0")
    # Uvicorn's own log configuration would stop its records reaching the capture.
    config = uvicorn.Config(
        relay, host="127.0.0.1", port=0, log_config=None, lifespan="off", ws="none"
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if serving.done():
                serving.result()
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as hub:
            with pytest.raises(httpx.RemoteProtocolError):
                await hub.get("/info", headers=AUTH)
    finally:
        server.should_exit = True
        await serving
    logged = [logging.Formatter().format(record) for record in every_record.records]
    assert "Docker stopped answering part-way (ReadError)." in logged
    assert not any(record.exc_info for record in every_record.records)
    assert not any("Traceback" in text or "Exception in ASGI" in text for text in logged)


async def test_a_client_that_leaves_stops_the_relay(tmp_path: Path, fake: FakeDocker) -> None:
    relay = create_relay(client_for(fake), TOKEN, tmp_path / "revoked", version="0.1.0")
    sent: list[MutableMapping[str, Any]] = []
    calls = 0

    async def receive() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    container = fake.containers[CONTAINER]
    container.lines = [(1_700_000_000_000_000_000 + i, False, b"x" * 1000) for i in range(500)]
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"/containers/{CONTAINER}/logs",
        "raw_path": f"/containers/{CONTAINER}/logs".encode(),
        "query_string": b"stdout=1&stderr=1&timestamps=1",
        "headers": [(b"authorization", f"Bearer {TOKEN}".encode())],
        "client": ("192.0.2.10", 50_000),
    }
    await relay(scope, receive, send)
    assert sent[0]["status"] == 200
    assert len(sent) < 500
    assert not any(m.get("more_body") is False for m in sent[1:])


async def test_other_scopes_are_left_alone(relay: ASGIApp) -> None:
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    await relay({"type": "lifespan"}, receive, send)
    assert sent == []


async def test_an_unwritable_revocation_is_still_kept_in_memory(
    fake: FakeDocker, tmp_path: Path, every_record: pytest.LogCaptureFixture
) -> None:
    relay = create_relay(client_for(fake), TOKEN, tmp_path / "missing" / "revoked", version="0.1.0")
    async with client(relay) as agent:
        answer = await agent.post("/panoptes/revoke", headers=AUTH)
        assert answer.status_code == 500
        assert (await agent.get("/info", headers=AUTH)).status_code == 403
