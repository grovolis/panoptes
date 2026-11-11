import contextlib
import itertools
import json
import os
import socket
import tempfile
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.pipeline.types import RawLine
from panoptes.sources.base import (
    ContainerGone,
    InvalidCheckpoint,
    LogBatch,
    LogRead,
    Source,
    StreamInfo,
)
from panoptes.sources.docker import DockerSource, SourceUnreachable

Docker = tuple[FakeDocker, DockerSource]

BASE_NS = 1_767_323_045_000_000_000
LINE_BYTES = 16_384
BUDGET = 32 * 1024 * 1024
TRUNCATED = "…[truncated]"


def container_id(n: int) -> str:
    return f"{n:012x}" + "0" * 52


def numbered(count: int, step_ns: int = 1_000) -> list[tuple[int, bool, bytes]]:
    return [(BASE_NS + i * step_ns, i % 7 == 3, f"line {i}".encode()) for i in range(count)]


def app(n: int = 1, **kwargs: object) -> FakeContainer:
    return FakeContainer(id=container_id(n), name=f"app-{n}", **kwargs)  # type: ignore[arg-type]


async def only_stream(src: DockerSource) -> StreamInfo:
    [stream] = await src.list_streams()
    return stream


def token(out_ns: int, err_ns: int) -> str:
    return json.dumps({"out": out_ns, "err": err_ns}, separators=(",", ":"))


def positions(checkpoint: str) -> tuple[int, int]:
    decoded = json.loads(checkpoint)
    return decoded["out"], decoded["err"]


async def fetch(
    src: DockerSource,
    stream: StreamInfo,
    checkpoint: str | None = None,
    start_ns: int = 0,
    limit: int = 100,
    max_bytes: int = BUDGET,
    max_line_bytes: int = LINE_BYTES,
) -> LogBatch:
    return await src.fetch_logs(
        stream,
        checkpoint=checkpoint,
        start_ns=start_ns,
        limit=limit,
        max_line_bytes=max_line_bytes,
        max_bytes=max_bytes,
    )


async def read_all(src: DockerSource, stream: StreamInfo, **kwargs: int) -> list[list[RawLine]]:
    """Every batch from the start until one comes back untruncated."""
    batches: list[list[RawLine]] = []
    checkpoint = None
    while True:
        batch = await fetch(src, stream, checkpoint, **kwargs)
        batches.append(batch.lines)
        if checkpoint is not None:
            before, after = positions(checkpoint), positions(batch.checkpoint)
            assert after[0] >= before[0] and after[1] >= before[1]
        checkpoint = batch.checkpoint
        if not batch.truncated:
            return batches
        assert len(batches) < 1_000


# --- listing -----------------------------------------------------------------------------------


async def test_lists_streams_with_state(docker: Docker) -> None:
    fake, src = docker
    fake.add(
        FakeContainer(
            id=container_id(1),
            name="media-jellyfin-1",
            image="example/media:2.1",
            image_id="sha256:" + "cd" * 32,
            labels={
                "com.docker.compose.project": "media",
                "com.docker.compose.service": "jellyfin",
            },
            created="2026-01-02T03:04:05.123456789Z",
            health="unhealthy",
            restart_count=4,
        )
    )
    fake.add(
        FakeContainer(
            id=container_id(2),
            name="worker",
            status="exited",
            exit_code=137,
            oom_killed=True,
            finished_at="2026-01-02T04:00:00.5Z",
            log_driver="local",
            tty=True,
        )
    )
    streams = {s.name: s for s in await src.list_streams()}
    jellyfin, worker = streams["media-jellyfin-1"], streams["worker"]
    assert jellyfin.key == "media/jellyfin"
    assert jellyfin.container_id == container_id(1)
    assert jellyfin.image == "example/media:2.1"
    assert jellyfin.image_id == "sha256:" + "cd" * 32
    assert jellyfin.created_ms == 1_767_323_045_123
    assert jellyfin.log_driver == "json-file"
    assert jellyfin.logs_available and not jellyfin.ignored and not jellyfin.tty
    assert jellyfin.state.status == "running"
    assert jellyfin.state.health == "unhealthy"
    assert jellyfin.state.restart_count == 4
    assert jellyfin.state.exit_code is None
    assert jellyfin.state.finished_ms is None
    assert not jellyfin.state.oom_killed
    assert worker.key == "worker"
    assert worker.tty and worker.logs_available
    assert worker.state.status == "exited"
    assert worker.state.health is None
    assert worker.state.exit_code == 137
    assert worker.state.oom_killed
    assert worker.state.finished_ms == 1_767_326_400_500


# Panoptes's own container is not a stream at all, so that nothing it logs about what it read can
# ever come back to it; a labelled container is listed, so that the dashboard can say it is ignored.
async def test_own_container_is_left_out_and_labelled_containers_are_ignored(
    docker: Docker,
) -> None:
    fake, _ = docker
    own = fake.add(app(1))
    fake.add(app(2, labels={"panoptes.ignore": "true"}))
    fake.add(app(3, labels={"panoptes.ignore": "false"}))
    fake.add(app(4))
    src = DockerSource(client_for(fake), own_hostname=own.id[:12])
    try:
        ignored = {s.name: s.ignored for s in await src.list_streams()}
    finally:
        await src.aclose()
    assert ignored == {"app-2": True, "app-3": False, "app-4": False}


@pytest.mark.parametrize("hostname", ["", "app", "0000", "not-a-container-id"])
async def test_a_hostname_that_is_not_a_container_id_ignores_nothing(
    docker: Docker, hostname: str
) -> None:
    fake, _ = docker
    fake.add(app(0))
    src = DockerSource(client_for(fake), own_hostname=hostname)
    try:
        assert [s.ignored for s in await src.list_streams()] == [False]
    finally:
        await src.aclose()


@pytest.mark.parametrize(
    ("driver", "available"),
    [("json-file", True), ("local", True), ("journald", True), ("syslog", False), ("none", False)],
)
async def test_unsupported_log_driver_is_listed_without_logs(
    docker: Docker, driver: str, available: bool
) -> None:
    fake, src = docker
    fake.add(app(log_driver=driver))
    stream = await only_stream(src)
    assert stream.log_driver == driver
    assert stream.logs_available is available


async def test_a_container_removed_while_listing_is_left_out(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1))
    gone = fake.add(app(2))
    original = fake.app

    async def remove_after_listing(scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["path"] == "/containers/json":
            await original(scope, receive, send)
            fake.containers.pop(gone.id, None)
            return
        await original(scope, receive, send)

    fake.app = remove_after_listing  # type: ignore[method-assign]
    assert [s.name for s in await src.list_streams()] == ["app-1"]


async def test_host_name_comes_from_docker_or_is_local(docker: Docker) -> None:
    fake, src = docker
    assert await src.host_name() == "fakehost"
    fake.host_name = ""
    assert await src.host_name() == "local"


# --- reading logs ------------------------------------------------------------------------------


async def test_fetch_returns_only_lines_after_since(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(5)))
    s = await only_stream(src)
    b1 = await fetch(src, s, start_ns=0)
    b2 = await fetch(src, s, checkpoint=b1.checkpoint)
    assert len(b1.lines) == 5 and b2.lines == [] and b2.checkpoint == b1.checkpoint
    assert not b1.truncated and not b2.truncated
    assert b1.lines[0] == RawLine(BASE_NS, "line 0", False)
    assert b1.lines[3] == RawLine(BASE_NS + 3_000, "line 3", True)
    assert b1.checkpoint == token(BASE_NS + 4_000, BASE_NS + 3_000)


async def test_since_is_sent_with_nanoseconds(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(3)))
    s = await only_stream(src)
    batch = await fetch(src, s, start_ns=BASE_NS + 1_000)
    assert [line.text for line in batch.lines] == ["line 2"]
    logs = [path for _, path in fake.requests if "/logs" in path]
    path = f"/containers/{s.container_id}/logs"
    assert logs == [
        f"{path}?stdout=0&stderr=1&timestamps=1&since=1767323045.000001000",
        f"{path}?stdout=1&stderr=0&timestamps=1&since=1767323045.000001000",
    ]


async def test_a_tty_container_is_read_in_one_request(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(tty=True, lines=numbered(3)))
    s = await only_stream(src)
    batch = await fetch(src, s, checkpoint=token(BASE_NS, BASE_NS + 7))
    assert [line.text for line in batch.lines] == ["line 1", "line 2"]
    assert batch.checkpoint == token(BASE_NS + 2_000, BASE_NS + 7)
    logs = [path for _, path in fake.requests if "/logs" in path]
    assert logs == [
        f"/containers/{s.container_id}/logs"
        "?stdout=1&stderr=1&timestamps=1&since=1767323045.000000000"
    ]


async def test_an_empty_log_keeps_the_checkpoint(docker: Docker) -> None:
    fake, src = docker
    fake.add(app())
    batch = await fetch(src, await only_stream(src), start_ns=BASE_NS)
    assert batch == LogBatch([], token(BASE_NS, BASE_NS), False)


@pytest.mark.parametrize(
    ("ties", "sizes"),
    [
        ((), [100, 100, 50]),
        # Lines 99 and 100 share a time, and so do 198 and 199, where the second batch is cut.
        # Each batch gives back its last line, and the next one starts with the pair.
        ((100, 199), [99, 99, 52]),
    ],
)
async def test_fetch_stops_at_the_limit_and_resumes_without_loss_or_repeats(
    docker: Docker, ties: tuple[int, ...], sizes: list[int]
) -> None:
    fake, src = docker
    lines = numbered(250)
    for tie in ties:
        lines[tie] = (lines[tie - 1][0], lines[tie][1], lines[tie][2])
    fake.add(app(tty=True, lines=lines))
    batches = await read_all(src, await only_stream(src), limit=100)
    assert [len(b) for b in batches] == sizes
    assert [line.text for b in batches for line in b] == [f"line {i}" for i in range(250)]


def tied_at_the_cuts(count: int) -> list[tuple[int, bool, bytes]]:
    """Lines in pairs sharing a timestamp, so that a cut after any odd number falls in a pair."""
    return [(BASE_NS + (i // 2) * 1_000, False, f"line {i}".encode()) for i in range(count)]


async def test_a_cut_inside_a_tie_backs_off_to_the_earlier_time(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(tty=True, lines=tied_at_the_cuts(10)))
    stream = await only_stream(src)
    batch = await fetch(src, stream, limit=5)
    assert [line.text for line in batch.lines] == [f"line {i}" for i in range(4)]
    assert positions(batch.checkpoint)[0] == BASE_NS + 1_000 and batch.truncated
    batches = await read_all(src, stream, limit=5)
    assert [line.text for b in batches for line in b] == [f"line {i}" for i in range(10)]


async def test_a_batch_that_is_all_one_time_is_kept_and_the_rest_of_that_time_dropped(
    docker: Docker,
) -> None:
    fake, src = docker
    same = [(BASE_NS, False, f"same {i}".encode()) for i in range(5)]
    fake.add(app(tty=True, lines=[*same, (BASE_NS + 1, False, b"later")]))
    stream = await only_stream(src)
    first = await fetch(src, stream, limit=3)
    assert [line.text for line in first.lines] == ["same 0", "same 1", "same 2"]
    assert positions(first.checkpoint)[0] == BASE_NS and first.truncated
    second = await fetch(src, stream, first.checkpoint, limit=3)
    # Docker reads by time, so the two lines left at that very nanosecond cannot be asked for.
    assert [line.text for line in second.lines] == ["later"]


async def test_fetch_stops_before_the_byte_budget_and_resumes(docker: Docker) -> None:
    fake, src = docker
    line = b"y" * 1_000
    fake.add(app(tty=True, lines=[(BASE_NS + i, False, line) for i in range(25)]))
    stream = await only_stream(src)
    first = await fetch(src, stream, max_bytes=10_500)
    assert len(first.lines) == 10 and first.truncated
    batches = await read_all(src, stream, max_bytes=10_500)
    assert [len(b) for b in batches] == [10, 10, 5]


async def test_one_line_over_the_byte_budget_is_still_read(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(tty=True, lines=[(BASE_NS, False, b"z" * 400), (BASE_NS + 1, False, b"next")]))
    stream = await only_stream(src)
    first = await fetch(src, stream, max_bytes=100, max_line_bytes=1_000)
    assert [len(line.text) for line in first.lines] == [400] and first.truncated
    second = await fetch(src, stream, first.checkpoint, max_bytes=100)
    assert [line.text for line in second.lines] == ["next"]


async def test_tty_container_logs_are_read_without_framing(docker: Docker) -> None:
    fake, src = docker
    fake.add(
        app(
            tty=True,
            lines=[(BASE_NS, False, b"\x1b[32mready\x1b[0m\r"), (BASE_NS + 1, False, b"two")],
        )
    )
    batch = await fetch(src, await only_stream(src))
    assert batch.lines == [RawLine(BASE_NS, "ready"), RawLine(BASE_NS + 1, "two")]


async def test_long_lines_are_cut_to_the_line_limit(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=[(BASE_NS, False, "é".encode() * 5_000), (BASE_NS + 1, False, b"ok")]))
    batch = await fetch(src, await only_stream(src), max_line_bytes=100)
    assert batch.lines[0].text == "é" * 50 + TRUNCATED
    assert batch.lines[1].text == "ok"


async def test_a_line_cut_before_cleaning_is_still_marked_truncated(docker: Docker) -> None:
    fake, src = docker
    # Mostly escape sequences: what is kept of it cleans down to less than the limit.
    fake.add(app(lines=[(BASE_NS, False, b"\x1b[0m" * 10_000 + b"tail")]))
    batch = await fetch(src, await only_stream(src), max_line_bytes=100)
    [line] = batch.lines
    assert line.text.endswith(TRUNCATED) and "tail" not in line.text


async def test_ten_megabyte_line_is_truncated_not_buffered(docker: Docker) -> None:
    fake, src = docker
    huge = b"A" * (10 * 1024 * 1024)
    fake.add(app(lines=[(BASE_NS, False, huge), (BASE_NS + 1, True, b"after")]))
    stream = await only_stream(src)
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        batch = await fetch(src, stream)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 5 * 1024 * 1024
    assert batch.lines[0].text == "A" * LINE_BYTES + TRUNCATED
    assert batch.lines[1] == RawLine(BASE_NS + 1, "after", True)


async def test_binary_and_ansi_lines_do_not_raise(docker: Docker) -> None:
    fake, src = docker
    junk = [
        b"\x1b[31mERROR\x1b[0m disk \x1b]0;title\x07full",
        b"\xff\xfe\x00\x01 invalid utf-8 \xc3",
        bytes(range(256)).replace(b"\n", b""),
        b"\x00" * 64,
        b"",
    ]
    fake.add(app(lines=[(BASE_NS + i, False, line) for i, line in enumerate(junk)]))
    batch = await fetch(src, await only_stream(src))
    assert len(batch.lines) == len(junk)
    assert batch.lines[0].text == "ERROR disk full"
    assert batch.lines[1].text.startswith("�� invalid utf-8")
    for line in batch.lines:
        assert not any(ord(c) < 32 and c != "\t" for c in line.text)


async def test_a_line_without_a_timestamp_takes_the_one_before_it(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=[(BASE_NS, False, b"stamped\nunstamped")]))
    batch = await fetch(src, await only_stream(src))
    assert batch.lines == [RawLine(BASE_NS, "stamped"), RawLine(BASE_NS, "unstamped")]


async def test_container_removed_between_list_and_fetch_is_an_empty_batch(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(3)))
    stream = await only_stream(src)
    fake.containers.clear()
    assert await fetch(src, stream, start_ns=BASE_NS) == LogBatch(
        [], token(BASE_NS, BASE_NS), False
    )


async def test_only_get_requests_are_ever_sent(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1, lines=numbered(5)))
    fake.add(app(2, tty=True, lines=numbered(5)))
    await src.host_name()
    for stream in await src.list_streams():
        await fetch(src, stream)
        await fetch(src, stream, start_ns=BASE_NS + 2_000, limit=1)
    fake.containers.clear()
    await fetch(src, stream)
    # Information, a listing, two inspections, and the reads: two per read of the container
    # without a terminal, one per read of the one with.
    assert len(fake.requests) == 4 + 2 * 2 + 2 * 1 + 1
    assert {m for m, _ in fake.requests} == {"GET"}


# --- failures ----------------------------------------------------------------------------------


def assert_one_sentence(error: pytest.ExceptionInfo[SourceUnreachable]) -> str:
    message = str(error.value)
    assert "\n" not in message and message.endswith(".")
    return message


async def test_missing_socket_is_unreachable_in_plain_words(tmp_path: Path) -> None:
    src = DockerSource.connect(f"unix://{tmp_path}/nope.sock")
    try:
        with pytest.raises(SourceUnreachable) as e:
            await src.list_streams()
    finally:
        await src.aclose()
    assert "nope.sock" in str(e.value) and "\n" not in str(e.value)
    assert "DOCKER_HOST" in assert_one_sentence(e)


async def test_permission_denied_names_the_group_and_the_fix(tmp_path: Path) -> None:
    fake = FakeDocker(transport_failure="permission_denied")
    socket_path = tmp_path / "docker.sock"
    socket_path.touch()
    src = DockerSource(client_for(fake), socket_path=str(socket_path))
    try:
        with pytest.raises(SourceUnreachable) as e:
            await src.list_streams()
    finally:
        await src.aclose()
    message = assert_one_sentence(e)
    assert "group_add" in message
    assert str(socket_path) in message
    assert f"uid {os.getuid()}" in message
    assert f"group {socket_path.stat().st_gid}" in message


@contextlib.contextmanager
def short_socket_path() -> Iterator[str]:
    # A Unix socket path is limited to about a hundred bytes, which pytest's own are not.
    with tempfile.TemporaryDirectory(prefix="pd") as directory:
        yield os.path.join(directory, "d.sock")


@pytest.mark.skipif(os.geteuid() == 0, reason="root may open any socket")
async def test_a_real_socket_without_permission_names_the_group() -> None:
    with short_socket_path() as path, socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()
        os.chmod(path, 0)
        src = DockerSource.connect(f"unix://{path}")
        try:
            with pytest.raises(SourceUnreachable) as e:
                await src.host_name()
        finally:
            await src.aclose()
    message = assert_one_sentence(e)
    assert path in message and "group_add" in message and f"uid {os.getuid()}" in message


async def test_a_socket_nobody_listens_on_is_refused() -> None:
    with short_socket_path() as path, socket.socket(socket.AF_UNIX) as stale:
        stale.bind(path)
        src = DockerSource.connect(f"unix://{path}")
        try:
            with pytest.raises(SourceUnreachable) as e:
                await src.list_streams()
        finally:
            await src.aclose()
    assert path in assert_one_sentence(e)
    assert "refused" in str(e.value)


@pytest.mark.parametrize(
    ("failure", "words"),
    [
        ("refuse", "Nothing accepted the connection"),
        ("connect_timeout", "within 5 seconds"),
    ],
)
async def test_a_host_that_cannot_be_reached_is_named(
    docker: Docker, failure: str, words: str
) -> None:
    fake, src = docker
    fake.transport_failure = failure  # type: ignore[assignment]
    with pytest.raises(SourceUnreachable) as e:
        await src.list_streams()
    message = assert_one_sentence(e)
    assert words in message and "docker" in message


@pytest.mark.parametrize("status", [500, 503])
async def test_a_daemon_error_is_unreachable_with_the_status(docker: Docker, status: int) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(1)))
    stream = await only_stream(src)
    fake.fail_status = status
    for call in (src.list_streams(), src.host_name(), fetch(src, stream)):
        with pytest.raises(SourceUnreachable) as e:
            await call
        assert f"HTTP {status}" in assert_one_sentence(e)
        assert "synthetic failure" not in str(e.value)


async def test_a_socket_proxy_refusing_an_endpoint_says_so(docker: Docker) -> None:
    fake, src = docker
    fake.fail_status = 403
    with pytest.raises(SourceUnreachable) as e:
        await src.list_streams()
    assert "socket proxy" in assert_one_sentence(e)


async def test_a_daemon_that_stalls_mid_log_is_unreachable() -> None:
    fake = FakeDocker(slow=0.5)
    fake.add(app(lines=numbered(3)))
    src = DockerSource(client_for(fake, read_timeout=0.05))
    try:
        stream = await only_stream(src)
        with pytest.raises(SourceUnreachable) as e:
            await fetch(src, stream)
    finally:
        await src.aclose()
    assert "0.05 seconds" in assert_one_sentence(e)


async def test_a_reply_that_is_not_what_docker_sends_is_unreachable(docker: Docker) -> None:
    fake, src = docker

    async def nonsense(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{not json", "more_body": False})

    fake.app = nonsense  # type: ignore[method-assign]
    for call in (src.list_streams(), src.host_name()):
        with pytest.raises(SourceUnreachable) as e:
            await call
        assert_one_sentence(e)


async def test_connect_sets_the_documented_time_outs(tmp_path: Path) -> None:
    for host in (f"unix://{tmp_path}/d.sock", "tcp://docker-proxy.example:2375"):
        src = DockerSource.connect(host)
        try:
            timeout = src.client.timeout
            assert (timeout.connect, timeout.read) == (5.0, 30.0)
        finally:
            await src.aclose()
    tcp = DockerSource.connect("tcp://docker-proxy.example:2375")
    assert str(tcp.client.base_url) == "http://docker-proxy.example:2375"
    await tcp.aclose()


@pytest.mark.parametrize(
    "host", ["", "http://docker:2375", "unix://", "tcp://", "npipe:////./pipe"]
)
def test_an_unusable_docker_host_is_refused_in_plain_words(host: str) -> None:
    with pytest.raises(SourceUnreachable) as e:
        DockerSource.connect(host)
    assert "DOCKER_HOST" in assert_one_sentence(e)


async def test_the_docker_source_meets_the_source_contract(docker: Docker) -> None:
    _, src = docker
    source: Source = src
    assert await source.list_streams() == []


async def test_a_connection_lost_for_another_reason_is_unreachable(docker: Docker) -> None:
    fake, src = docker
    fake.transport_failure = "reset"
    with pytest.raises(SourceUnreachable) as e:
        await src.list_streams()
    assert "could not reach Docker at docker" in assert_one_sentence(e)


async def test_a_listing_that_is_not_a_list_is_unreachable(docker: Docker) -> None:
    fake, src = docker

    async def an_object(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"Id": "x"}', "more_body": False})

    fake.app = an_object  # type: ignore[method-assign]
    with pytest.raises(SourceUnreachable) as e:
        await src.list_streams()
    assert "/containers/json" in assert_one_sentence(e)


async def test_a_reply_beyond_the_size_cap_is_refused_not_held(
    docker: Docker, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, src = docker
    for n in range(20):
        fake.add(app(n))
    monkeypatch.setattr("panoptes.sources.docker.MAX_REPLY_BYTES", 1_000)
    with pytest.raises(SourceUnreachable) as e:
        await src.list_streams()
    assert_one_sentence(e)


async def test_the_listing_is_capped(
    docker: Docker, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake, src = docker
    for n in range(5):
        fake.add(app(n))
    monkeypatch.setattr("panoptes.sources.docker.MAX_CONTAINERS", 3)
    assert len(await src.list_streams()) == 3
    assert "5 containers" in caplog.text


async def test_odd_container_fields_do_not_raise(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1, created="not a time", finished_at="", labels={}))
    original = fake.app

    async def with_a_nameless_entry(scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["path"] != "/containers/json":
            await original(scope, receive, send)
            return
        listing = [{"Names": ["/no-id"]}, "junk", fake.containers[container_id(1)].summary()]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        body = json.dumps(listing).encode()
        await send({"type": "http.response.body", "body": body, "more_body": False})

    fake.app = with_a_nameless_entry  # type: ignore[method-assign]
    stream = await only_stream(src)
    assert stream.created_ms == 0
    assert stream.state.finished_ms is None


async def test_text_before_the_first_timestamp_is_dropped(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(tty=True))
    stream = await only_stream(src)

    async def unstamped_first(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        body = b"no stamp\n2026-01-02T03:04:05.000000001Z stamped\n"
        await send({"type": "http.response.body", "body": body, "more_body": False})

    fake.app = unstamped_first  # type: ignore[method-assign]
    batch = await fetch(src, stream)
    assert batch.lines == [RawLine(BASE_NS + 1, "stamped")]


async def test_a_container_without_logs_is_not_asked_for_them(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(log_driver="syslog", lines=numbered(3)))
    stream = await only_stream(src)
    assert await fetch(src, stream, start_ns=BASE_NS) == LogBatch(
        [], token(BASE_NS, BASE_NS), False
    )
    assert not [path for _, path in fake.requests if "/logs" in path]


# --- stdout and stderr out of order ------------------------------------------------------------


def out_of_order(count: int) -> list[tuple[int, bool, bytes]]:
    """Lines as Docker's log file holds them: each stream in order, the two interleaved out of it.

    Docker copies the two streams in separate threads, so a stderr line written a little before a
    stdout line can be stored after it, and the other way round.
    """
    out = [(BASE_NS + i * 1_000, False, f"out {i}".encode()) for i in range(count)]
    err = [(BASE_NS + i * 1_000 + 500, True, f"err {i}".encode()) for i in range(count)]
    stored: list[tuple[int, bool, bytes]] = []
    # Runs of a few lines of one stream, then a few of the other, each run reaching back in time.
    while out or err:
        for source in (out, err):
            stored += source[:3]
            del source[:3]
        if out:
            stored.append(out.pop(0))
    return stored


async def test_lines_stored_out_of_order_come_back_in_timestamp_order(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=out_of_order(20)))
    stored = fake.containers[container_id(1)].lines
    assert any(b[0] < a[0] for a, b in itertools.pairwise(stored))
    batch = await fetch(src, await only_stream(src), limit=1_000)
    assert [line.ts_ns for line in batch.lines] == sorted(line.ts_ns for line in batch.lines)
    assert len(batch.lines) == 40 and not batch.truncated
    assert batch.checkpoint == token(BASE_NS + 19_000, BASE_NS + 19_500)


@pytest.mark.parametrize("limit", [1, 2, 3, 5, 7, 10, 50])
async def test_paging_out_of_order_lines_loses_and_repeats_nothing(
    docker: Docker, limit: int
) -> None:
    fake, src = docker
    fake.add(app(lines=out_of_order(60)))
    stream = await only_stream(src)
    whole = await fetch(src, stream, limit=1_000)
    paged = [line for batch in await read_all(src, stream, limit=limit) for line in batch]
    assert sorted(paged, key=lambda line: line.text) == sorted(
        whole.lines, key=lambda line: line.text
    )
    assert len(paged) == len(whole.lines) == 120


async def test_ties_across_the_two_streams_put_stdout_first(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=[(BASE_NS, True, b"err"), (BASE_NS, False, b"out")]))
    batch = await fetch(src, await only_stream(src))
    assert batch.lines == [RawLine(BASE_NS, "out", False), RawLine(BASE_NS, "err", True)]


async def test_the_two_streams_share_the_limit_and_the_budget(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=out_of_order(10)))
    stream = await only_stream(src)
    # stderr takes its half, rounded up, and stdout what is left of the limit.
    by_count = await fetch(src, stream, limit=5)
    assert [line.text for line in by_count.lines] == ["out 0", "err 0", "out 1", "err 1", "err 2"]
    assert by_count.truncated
    by_bytes = await fetch(src, stream, max_bytes=21)
    assert [line.text for line in by_bytes.lines] == ["out 0", "err 0", "out 1", "err 1"]
    assert by_bytes.truncated


async def test_a_container_that_writes_only_to_stdout_gets_the_whole_limit(
    docker: Docker,
) -> None:
    fake, src = docker
    fake.add(app(lines=[(BASE_NS + i, False, f"out {i}".encode()) for i in range(30)]))
    stream = await only_stream(src)
    by_count = await fetch(src, stream, limit=10)
    assert [line.text for line in by_count.lines] == [f"out {i}" for i in range(10)]
    assert by_count.truncated
    by_bytes = await fetch(src, stream, max_bytes=50)
    assert len(by_bytes.lines) == 10 and by_bytes.truncated


async def test_a_flood_on_stderr_leaves_stdout_at_least_half(docker: Docker) -> None:
    fake, src = docker
    flood = [(BASE_NS + i, True, f"err {i}".encode()) for i in range(100)]
    fake.add(app(lines=[*flood, *((BASE_NS + i, False, f"out {i}".encode()) for i in range(5))]))
    stream = await only_stream(src)
    batch = await fetch(src, stream, limit=10)
    assert sum(not line.stderr for line in batch.lines) == 5
    assert sum(line.stderr for line in batch.lines) == 5
    assert batch.truncated
    batches = await read_all(src, stream, limit=10)
    assert sum(len(b) for b in batches) == 105


async def test_a_stream_with_nothing_new_keeps_its_position(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=[(BASE_NS + 1, False, b"out")]))
    batch = await fetch(src, await only_stream(src), checkpoint=token(0, BASE_NS + 9))
    assert batch.checkpoint == token(BASE_NS + 1, BASE_NS + 9)


@pytest.mark.parametrize(
    "checkpoint",
    [
        "",
        "not json",
        "[]",
        "{}",
        "5",
        '{"out":1}',
        '{"out":1,"err":2,"extra":3}',
        '{"out":"1","err":2}',
        '{"out":true,"err":2}',
        '{"out":1.5,"err":2}',
        '{"out":-1,"err":2}',
        "[" * 100_000,
    ],
)
async def test_a_checkpoint_that_is_not_one_of_ours_is_refused(
    docker: Docker, checkpoint: str
) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(3)))
    stream = await only_stream(src)
    with pytest.raises(InvalidCheckpoint, match="not a Docker checkpoint"):
        await fetch(src, stream, checkpoint=checkpoint)
    assert not [path for _, path in fake.requests if "/logs" in path]


# --- long lines in partial messages ------------------------------------------------------------


async def test_a_long_line_reads_without_the_timestamps_of_its_parts(docker: Docker) -> None:
    fake, src = docker
    # As Docker sends a 40,000-byte line: three frames, each behind the same timestamp.
    text = bytes(ord("a") + i % 26 for i in range(40_000))
    fake.add(app(lines=[(BASE_NS, False, text), (BASE_NS + 1, True, b"next")]))
    batch = await fetch(src, await only_stream(src), max_line_bytes=100_000)
    assert batch.lines == [RawLine(BASE_NS, text.decode()), RawLine(BASE_NS + 1, "next", True)]


def frame(stream: int, payload: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


@pytest.mark.parametrize("chunk", [1, 3, 8, 64, 10_000])
async def test_part_timestamps_are_found_however_the_body_is_cut(
    docker: Docker, chunk: int
) -> None:
    fake, src = docker
    fake.add(app())
    stream = await only_stream(src)
    stamp = b"2026-01-02T03:04:05.000000001Z "
    body = (
        frame(1, stamp + b"first part, ")
        + frame(2, stamp + b"an error\n")
        + frame(1, stamp + b"second part, ")
        + frame(1, b"not a stamp, ")
        + frame(1, stamp[:-1])
        + frame(1, b" last part\n")
    )

    async def parts(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        sent = body if b"stderr=0" in scope["query_string"] else b""
        for start in range(0, len(sent), chunk):
            piece = sent[start : start + chunk]
            await send({"type": "http.response.body", "body": piece, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    fake.app = parts  # type: ignore[method-assign]
    batch = await fetch(src, stream)
    assert sorted(line.text for line in batch.lines) == [
        "an error",
        "first part, second part, not a stamp, 2026-01-02T03:04:05.000000001Z last part",
    ]


async def test_a_refused_tcp_connection_names_the_address_and_the_fix() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    src = DockerSource.connect(f"tcp://127.0.0.1:{port}")
    try:
        with pytest.raises(SourceUnreachable) as e:
            await src.list_streams()
    finally:
        await src.aclose()
    message = assert_one_sentence(e)
    assert f"Nothing accepted the connection at 127.0.0.1:{port}" in message
    assert "DOCKER_HOST" in message


@pytest.mark.parametrize(
    "host", ["https://admin:hunter2@docker.example:2376", "admin:hunter2@docker.example"]
)
def test_a_bad_docker_host_is_not_repeated(host: str) -> None:
    with pytest.raises(SourceUnreachable) as e:
        DockerSource.connect(host)
    message = assert_one_sentence(e)
    assert "hunter2" not in message and "admin" not in message


async def test_a_long_line_from_a_terminal_reads_without_the_timestamps_of_its_parts(
    docker: Docker,
) -> None:
    fake, src = docker
    text = bytes(ord("a") + i % 26 for i in range(40_000))
    fake.add(app(tty=True, lines=[(BASE_NS, False, text), (BASE_NS + 1, False, b"next")]))
    batch = await fetch(src, await only_stream(src), max_line_bytes=100_000)
    assert batch.lines == [RawLine(BASE_NS, text.decode()), RawLine(BASE_NS + 1, "next")]


async def test_a_timestamp_written_by_the_program_itself_is_kept(docker: Docker) -> None:
    fake, src = docker
    # The program's own timestamp, right where Docker puts the second part's, is kept.
    text = b"a" * 16_384 + b"2026-01-02T03:04:05.000000009Z " + b"b" * 10
    fake.add(app(tty=True, lines=[(BASE_NS, False, text)]))
    batch = await fetch(src, await only_stream(src), max_line_bytes=100_000)
    assert batch.lines[0].text == text.decode()


async def test_a_body_that_ends_inside_a_part_keeps_what_came(docker: Docker) -> None:
    fake, src = docker
    fake.add(app())
    stream = await only_stream(src)
    stamp = b"2026-01-02T03:04:05.000000001Z "
    # The last frame promises more than arrives, and stops inside its timestamp.
    body = frame(1, stamp + b"begun, ") + b"\x01\x00\x00\x00\x00\x00\x00\x40" + stamp[:10]

    async def cut_short(scope, receive, send):  # type: ignore[no-untyped-def]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        sent = body if b"stderr=0" in scope["query_string"] else b""
        await send({"type": "http.response.body", "body": sent, "more_body": False})

    fake.app = cut_short  # type: ignore[method-assign]
    batch = await fetch(src, stream)
    assert [line.text for line in batch.lines] == ["begun, 2026-01-02"]


async def test_a_checkpoint_more_than_a_day_ahead_is_refused(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(lines=numbered(3)))
    stream = await only_stream(src)
    ahead = time.time_ns() + 25 * 3600 * 1_000_000_000
    with pytest.raises(InvalidCheckpoint, match="ahead"):
        await fetch(src, stream, checkpoint=token(ahead, 0))
    soon = time.time_ns() + 3600 * 1_000_000_000
    assert (await fetch(src, stream, checkpoint=token(soon, soon))).lines == []


@pytest.mark.parametrize("bad", ["", "abc", "AB" * 32, "ab" * 31, "ab" * 33, "../" + "a" * 61])
async def test_a_container_id_that_is_not_one_is_skipped_and_said(
    docker: Docker, caplog: pytest.LogCaptureFixture, bad: str
) -> None:
    fake, src = docker
    fake.add(app(1))
    fake.add(FakeContainer(id=bad, name="odd"))
    streams = await src.list_streams()
    assert [s.name for s in streams] == ["app-1"]
    assert not [path for _, path in fake.requests if "odd" in path or (bad and bad in path)]
    assert "not a container id" in caplog.text
    # Docker's own text is not repeated: it is not to be trusted in a log.
    assert not bad or bad not in caplog.text


async def test_an_unknown_stream_in_a_frame_is_logged_once(
    docker: Docker, caplog: pytest.LogCaptureFixture
) -> None:
    fake, src = docker
    fake.add(app(1))
    original = fake.app
    stamp = b"2026-01-02T03:04:05.000000001Z "

    def frame(kind: int, text: bytes) -> bytes:
        payload = stamp + text + b"\n"
        return bytes([kind, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload

    async def odd_frames(scope, receive, send):  # type: ignore[no-untyped-def]
        if not scope["path"].endswith("/logs"):
            await original(scope, receive, send)
            return
        body = frame(1, b"one") + frame(7, b"two") + frame(9, b"three")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body, "more_body": False})

    fake.app = odd_frames  # type: ignore[method-assign]
    stream = await only_stream(src)
    batch = await fetch(src, stream)
    assert [line.text for line in batch.lines][:3] == ["one", "two", "three"]
    unknown = [r for r in caplog.records if "stream type" in r.getMessage()]
    assert len(unknown) == 2  # once for each of the two reads, stderr's and stdout's


async def test_lines_stamped_more_than_a_day_ahead_are_left_until_the_clock_reaches_them(
    docker: Docker, caplog: pytest.LogCaptureFixture
) -> None:
    fake, src = docker
    now_ns = time.time_ns()
    day_ns = 24 * 3600 * 1_000_000_000
    fake.add(
        app(
            lines=[
                (now_ns - 1_000, False, b"on time"),
                (now_ns + 2 * day_ns, False, b"ahead"),
                (now_ns + 2 * day_ns + 1, True, b"ahead on stderr"),
            ]
        )
    )
    stream = await only_stream(src)
    batch = await fetch(src, stream, start_ns=now_ns - day_ns)
    assert [line.text for line in batch.lines] == ["on time"]
    out, err = positions(batch.checkpoint)
    assert out == now_ns - 1_000 and err == now_ns - day_ns
    again = await fetch(src, stream, checkpoint=batch.checkpoint)
    assert again.lines == [] and again.checkpoint == batch.checkpoint
    # Said once for the container, not on every read.
    assert caplog.text.count("ahead of this clock") == 1


# --- reading on demand -------------------------------------------------------------------------

SECOND = 1_000_000_000


async def read_whole(
    src: DockerSource,
    container: str = container_id(1),
    *,
    since_ns: int = 0,
    until_ns: int | None = None,
    tail: int = 100,
    max_line_bytes: int = LINE_BYTES,
) -> LogRead:
    return await src.read_logs(
        container, since_ns=since_ns, until_ns=until_ns, tail=tail, max_line_bytes=max_line_bytes
    )


async def read(src: DockerSource, container: str = container_id(1), **kwargs: Any) -> list[RawLine]:
    return (await read_whole(src, container, **kwargs)).lines


def by_second(count: int) -> list[tuple[int, bool, bytes]]:
    return [(BASE_NS + i * SECOND, i % 2 == 1, f"line {i}".encode()) for i in range(count)]


async def test_read_logs_returns_the_range_and_only_gets(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1, lines=by_second(10)))
    fake.add(app(2, tty=True, lines=by_second(10)))
    lines = await read(src, since_ns=BASE_NS + 2 * SECOND, until_ns=BASE_NS + 5 * SECOND)
    # After `since`, up to and including `until`, each with its stream.
    assert lines == [
        RawLine(BASE_NS + 3 * SECOND, "line 3", True),
        RawLine(BASE_NS + 4 * SECOND, "line 4", False),
        RawLine(BASE_NS + 5 * SECOND, "line 5", True),
    ]
    tty = await read(src, container_id(2), since_ns=BASE_NS + 7 * SECOND)
    assert tty == [RawLine(BASE_NS + i * SECOND, f"line {i}", False) for i in (8, 9)]
    assert {method for method, _ in fake.requests} == {"GET"}
    # One inspection for the terminal flag, and one read of both output streams.
    assert len(fake.requests) == 4
    logs = [path for _, path in fake.requests if "/logs" in path]
    assert "stdout=1" in logs[0] and "stderr=1" in logs[0] and "until=" in logs[0]


async def test_read_logs_tail_keeps_the_newest(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1, lines=by_second(10)))
    assert [line.text for line in await read(src, tail=3)] == ["line 7", "line 8", "line 9"]
    assert "tail=3" in fake.requests[-1][1]
    # Docker takes the tail of the whole log before it applies a range that ends earlier, so a
    # range with an end is read whole and its newest lines kept.
    bounded = await read(src, until_ns=BASE_NS + 5 * SECOND, tail=2)
    assert [line.text for line in bounded] == ["line 4", "line 5"]
    assert "tail=" not in fake.requests[-1][1]


async def test_read_logs_joins_the_parts_of_a_long_line_and_caps_it(docker: Docker) -> None:
    fake, src = docker
    long = b"x" * (3 * 16 * 1024 + 5)
    fake.add(app(1, lines=[(BASE_NS, False, long)]))
    fake.add(app(2, tty=True, lines=[(BASE_NS, False, long)]))
    [whole] = await read(src, max_line_bytes=64 * 1024)
    assert whole.text == long.decode()
    [cut] = await read(src, container_id(2), max_line_bytes=1024)
    assert cut.text.endswith(TRUNCATED) and len(cut.text.encode()) <= 1024 + len(TRUNCATED.encode())


@pytest.mark.parametrize("bad", ["", "abc", "AB" * 32, "ab" * 31, "../" + "a" * 61])
async def test_read_logs_never_sends_an_id_that_is_not_one(docker: Docker, bad: str) -> None:
    fake, src = docker
    with pytest.raises(ContainerGone):
        await read(src, bad)
    assert fake.requests == []


async def test_read_logs_of_a_removed_container_says_so(docker: Docker) -> None:
    fake, src = docker
    with pytest.raises(ContainerGone):
        await read(src)
    fake.add(app(1, lines=by_second(3)))
    # Removed between the inspection and the read.
    fake.remove_before_logs = True
    with pytest.raises(ContainerGone):
        await read(src)


async def test_read_logs_from_an_unreachable_docker_is_one_sentence(docker: Docker) -> None:
    fake, src = docker
    fake.transport_failure = "refuse"
    with pytest.raises(SourceUnreachable) as error:
        await read(src)
    assert_one_sentence(error)
    fake.transport_failure = None
    fake.fail_status = 500
    with pytest.raises(SourceUnreachable):
        await read(src)


async def test_read_logs_that_stall_are_one_sentence() -> None:
    fake = FakeDocker(slow=1.0)
    fake.add(app(1, lines=by_second(3)))
    src = DockerSource(client_for(fake, read_timeout=0.05))
    try:
        with pytest.raises(SourceUnreachable, match="stopped sending") as error:
            await read(src)
        assert_one_sentence(error)
    finally:
        await src.aclose()


async def test_read_logs_says_when_the_tail_may_have_cut_it(docker: Docker) -> None:
    fake, src = docker
    fake.add(app(1, lines=by_second(5)))
    assert not (await read_whole(src, tail=6)).cut
    assert not (await read_whole(src, since_ns=BASE_NS + 2 * SECOND, tail=3)).cut
    whole = await read_whole(src, tail=5)
    assert whole.cut and len(whole.lines) == 5
    # A range with an end is read whole, and cut only when lines beyond the tail were left out.
    assert not (await read_whole(src, until_ns=BASE_NS + 4 * SECOND, tail=5)).cut
    assert (await read_whole(src, until_ns=BASE_NS + 4 * SECOND, tail=4)).cut


@pytest.mark.parametrize("tty", [False, True])
async def test_the_parts_of_a_long_line_count_towards_the_tail(docker: Docker, tty: bool) -> None:
    fake, src = docker
    long = b"y" * (3 * 16 * 1024 + 5)
    lines = [(BASE_NS, False, b"first"), (BASE_NS + 1, False, long), (BASE_NS + 2, False, b"last")]
    fake.add(app(1, tty=tty, lines=lines))
    # Four parts and a line: five entries, in two lines.
    found = await read_whole(src, tail=5, max_line_bytes=64 * 1024)
    assert [len(line.text) for line in found.lines] == [len(long), 4]
    assert found.cut
    # Started inside the long line: what is left of it comes back as a line of its own.
    inside = await read_whole(src, tail=3, max_line_bytes=64 * 1024)
    assert inside.cut and [line.text for line in inside.lines][-1] == "last"
    assert len(inside.lines[0].text) < len(long)
    assert not (await read_whole(src, tail=7, max_line_bytes=64 * 1024)).cut


async def test_read_logs_keeps_each_stream_in_the_order_it_was_written(docker: Docker) -> None:
    fake, src = docker
    # A clock that stepped back between two lines of one stream.
    fake.add(
        app(
            lines=[
                (BASE_NS + 5, False, b"out 1"),
                (BASE_NS + 2, False, b"out 2"),
                (BASE_NS + 3, True, b"err 1"),
                (BASE_NS + 6, True, b"err 2"),
            ]
        )
    )
    texts = [line.text for line in await read(src)]
    assert [t for t in texts if t.startswith("out")] == ["out 1", "out 2"]
    assert [t for t in texts if t.startswith("err")] == ["err 1", "err 2"]


@pytest.mark.parametrize("tty", [False, True])
async def test_a_line_past_the_byte_cap_makes_a_tail_read_cut(docker: Docker, tty: bool) -> None:
    fake, src = docker
    long = b"z" * (3 * 16 * 1024 + 5)
    lines = [(BASE_NS, False, b"first"), (BASE_NS + 1, False, long), (BASE_NS + 2, False, b"last")]
    fake.add(app(1, tty=tty, lines=lines))
    # Fewer entries than the tail, but the long line was cut, so its parts cannot all be counted.
    found = await read_whole(src, tail=10, max_line_bytes=1024)
    assert found.cut and [line.text for line in found.lines][-1] == "last"
    # A range with an end is read whole, so a cut line does not make it cut.
    bounded = await read_whole(src, until_ns=BASE_NS + 2, tail=10, max_line_bytes=1024)
    assert not bounded.cut
