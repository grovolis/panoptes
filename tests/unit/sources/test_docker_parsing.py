from collections.abc import AsyncIterator, Iterable

import pytest

from panoptes.sources.docker import demux, parse_docker_ts, stream_key


def test_parse_docker_ts_keeps_nanoseconds() -> None:
    assert parse_docker_ts("2026-01-02T03:04:05.123456789Z") == 1767323045123456789
    assert parse_docker_ts("2026-01-02T03:04:05Z") == 1767323045000000000
    assert parse_docker_ts("2026-01-02T05:04:05.5+02:00") == 1767323045500000000


def test_parse_docker_ts_reads_the_zero_time_docker_uses_for_never() -> None:
    assert parse_docker_ts("0001-01-01T00:00:00Z") < 0


@pytest.mark.parametrize(
    "text",
    [
        "",
        "yesterday",
        "2026-01-02 03:04:05Z",
        "2026-01-02T03:04:05",
        "2026-01-02T03:04:05.1234567890Z",
        "2026-13-02T03:04:05Z",
        "2026-01-02T03:04:05.Z",
        "\uff12\uff10\uff12\uff16-01-02T03:04:05Z",
    ],
)
def test_parse_docker_ts_refuses_what_is_not_a_docker_time(text: str) -> None:
    with pytest.raises(ValueError):
        parse_docker_ts(text)


@pytest.mark.parametrize(
    ("name", "labels", "key"),
    [
        ("/caddy", {}, "caddy"),
        (
            "/media-jellyfin-1",
            {"com.docker.compose.project": "media", "com.docker.compose.service": "jellyfin"},
            "media/jellyfin",
        ),
        (
            "/web-app-3",
            {
                "com.docker.compose.project": "web",
                "com.docker.compose.service": "app",
                "com.docker.compose.container-number": "3",
            },
            "web/app#3",
        ),
        (
            "/web-app-1",
            {
                "com.docker.compose.project": "web",
                "com.docker.compose.service": "app",
                "com.docker.compose.container-number": "1",
            },
            "web/app",
        ),
        (
            "/web-app-x",
            {
                "com.docker.compose.project": "web",
                "com.docker.compose.service": "app",
                "com.docker.compose.container-number": "many",
            },
            "web/app",
        ),
        ("/half-labelled", {"com.docker.compose.project": "web"}, "half-labelled"),
        ("no-slash", {}, "no-slash"),
    ],
)
def test_stream_key(name: str, labels: dict[str, str], key: str) -> None:
    assert stream_key(name, labels) == key


def frame(stream: int, payload: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


async def chunks_of(data: bytes, cuts: Iterable[int]) -> AsyncIterator[bytes]:
    start = 0
    for cut in [*cuts, len(data)]:
        yield data[start:cut]
        start = cut


async def collect(
    data: bytes, cuts: Iterable[int], tty: bool, **kwargs: int
) -> list[tuple[bool, bytes]]:
    return [line async for line in demux(chunks_of(data, cuts), tty, **kwargs)]


STREAM = (
    frame(1, b"first line\n")
    + frame(2, b"an error\n")
    + frame(1, b"split ")
    + frame(1, b"across frames\n")
    + frame(1, b"")
    + frame(2, b"two\nlines\n")
)
EXPECTED = [
    (False, b"first line"),
    (True, b"an error"),
    (False, b"split across frames"),
    (True, b"two"),
    (True, b"lines"),
]


async def test_demux_reassembles_frames_split_across_chunks() -> None:
    assert await collect(STREAM, [], tty=False) == EXPECTED
    for offset in range(1, len(STREAM)):
        assert await collect(STREAM, [offset], tty=False) == EXPECTED, offset
    every_byte = range(1, len(STREAM))
    assert await collect(STREAM, every_byte, tty=False) == EXPECTED


async def test_demux_keeps_a_last_line_without_a_newline() -> None:
    data = frame(1, b"done\n") + frame(2, b"no newline")
    assert await collect(data, [], tty=False) == [(False, b"done"), (True, b"no newline")]


async def test_demux_ignores_a_header_cut_off_at_the_end() -> None:
    assert await collect(frame(1, b"whole\n") + b"\x01\x00\x00", [], tty=False) == [
        (False, b"whole")
    ]


async def test_demux_tty_stream_has_no_headers() -> None:
    data = b"one\r\ntwo\n\x01\x00\x00\x00 not a header\nlast"
    expected = [(False, b"one\r"), (False, b"two"), (False, b"\x01\x00\x00\x00 not a header")]
    expected.append((False, b"last"))
    for offset in range(len(data)):
        assert await collect(data, [offset], tty=True) == expected


async def test_demux_cuts_a_long_line_and_keeps_the_next() -> None:
    data = frame(1, b"x" * 50 + b"\nshort\n")
    lines = await collect(data, range(1, len(data), 7), tty=False, max_line_bytes=10)
    assert lines == [(False, b"x" * 10), (False, b"short")]
