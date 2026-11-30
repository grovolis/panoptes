"""The Docker source: containers and their logs, read from the Docker Engine API.

Only GET requests are ever sent. Docker's own log files are the buffer between runs: each read
asks for the lines after a checkpoint, so nothing is lost while the hub is down.
"""

import contextlib
import heapq
import json
import logging
import os
import re
import ssl
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Self
from urllib.parse import quote

import httpx

from panoptes.agent import relay
from panoptes.pipeline.maintenance import clean_fact
from panoptes.pipeline.normalise import TRUNCATED, clean_text
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.types import RawLine
from panoptes.sources.base import (
    ConnectionLost,
    ContainerGone,
    ContainerState,
    InvalidCheckpoint,
    LogBatch,
    LogRead,
    SourceUnreachable,
    StreamInfo,
)

__all__ = [
    "AGENT_CERT_CHANGED",
    "AGENT_PROTOCOL",
    "AGENT_REVOKED",
    "AGENT_TOKEN_REFUSED",
    "AGENT_UNREACHABLE",
    "DockerSource",
    "SourceUnreachable",
    "demux",
    "parse_docker_ts",
    "stream_key",
]

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT = 5.0
# Between bytes, not for a whole reply: a long log can take longer than this to arrive.
READ_TIMEOUT = 30.0
LOG_DRIVERS_WITH_LOGS = frozenset({"json-file", "local", "journald"})
# Far more containers than a small setup runs; it bounds the work of one listing.
MAX_CONTAINERS = 1_000
# A listing of the most containers, or one container's inspection, fits easily.
MAX_REPLY_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_LINE_BYTES = 1024 * 1024

# The timestamp in front of each line is 30 to 36 bytes. A line is cut before cleaning at twice
# the limit and this much more, so escape sequences that cleaning removes rarely cost text.
_TIMESTAMP_ROOM = 64
# Docker stores a longer line as several partial messages, each behind the line's timestamp.
_PART_BYTES = 16 * 1024
_COMPOSE_PROJECT = "com.docker.compose.project"
_COMPOSE_SERVICE = "com.docker.compose.service"
_COMPOSE_NUMBER = "com.docker.compose.container-number"
_DOCKER_TS = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)", flags=re.ASCII
)
# Docker names its own container's host after the first twelve characters of its id.
_CONTAINER_HOSTNAME = re.compile(r"[0-9a-f]{12,64}", flags=re.ASCII)
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}", flags=re.ASCII)
# How far ahead of the clock a checkpoint may be. Docker's clock and this one can differ, but a
# position a day ahead would hold the stream still until that day came.
_CHECKPOINT_AHEAD_NS = 24 * 3600 * 1_000_000_000

# What a host read through an agent says when the agent, rather than Docker, is the trouble.
AGENT_UNREACHABLE = (
    "The agent on this host does not answer; check that its container is running and that its "
    "port is reachable from the hub."
)
AGENT_CERT_CHANGED = (
    "The agent's certificate has changed. Check the fingerprint again on the Hosts page."
)
AGENT_TOKEN_REFUSED = (
    "The agent refused this hub's token. If the host was paired with another hub, add it again."  # noqa: S105  (a sentence)
)
AGENT_REVOKED = "The agent has revoked this hub's token. Add the host again to watch it."
AGENT_PROTOCOL = (
    "The agent and the hub speak different protocol versions; run the same Panoptes version on "
    "both."
)
# Told apart by the agent's own sentence as well as the status: Docker's replies come back
# through the agent with their status, and a socket proxy behind it can answer 401 or 403 too.
# The hub is locked out only after requests with a wrong token, so a lockout is said as one.
_AGENT_REFUSALS = {
    (401, relay.NO_TOKEN): AGENT_TOKEN_REFUSED,
    (401, relay.WRONG_TOKEN): AGENT_TOKEN_REFUSED,
    (403, relay.REVOKED): AGENT_REVOKED,
    (429, relay.LOCKED_OUT): AGENT_TOKEN_REFUSED,
}
# Far more than any of the agent's own refusals, which are all that is looked for in one.
_REFUSAL_BYTES = 4096


def agent_message(body: bytes) -> str | None:
    """The sentence in one of the agent's own JSON replies, if the body is one."""
    try:
        parsed = json.loads(body)
    except ValueError, RecursionError:
        return None
    message = parsed.get("message") if isinstance(parsed, dict) else None
    return message if isinstance(message, str) else None


def agent_refusal(status: int, body: bytes) -> str | None:
    """The hub's sentence for the agent refusing its token, or None for any other reply."""
    message = agent_message(body)
    return None if message is None else _AGENT_REFUSALS.get((status, message))


def agent_connect_failure(exc: httpx.HTTPError) -> str:
    """The hub's sentence for a connection to an agent that failed before any reply."""
    if any(isinstance(cause, ssl.SSLCertVerificationError) for cause in _os_errors(exc)):
        return AGENT_CERT_CHANGED
    return AGENT_UNREACHABLE


async def read_start(response: httpx.Response, limit: int = _REFUSAL_BYTES) -> bytes:
    """At most `limit` bytes of a reply's body: enough to tell a refusal, never a whole flood."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) >= limit:
            break
    return bytes(body[:limit])


def stream_key(name: str, labels: Mapping[str, str]) -> str:
    project, service = labels.get(_COMPOSE_PROJECT), labels.get(_COMPOSE_SERVICE)
    if not project or not service:
        return name.removeprefix("/")
    number = labels.get(_COMPOSE_NUMBER, "")
    if number.isascii() and number.isdigit() and int(number) > 1:
        return f"{project}/{service}#{int(number)}"
    return f"{project}/{service}"


def parse_docker_ts(text: str) -> int:
    match = _DOCKER_TS.fullmatch(text)
    if match is None:
        raise ValueError(f"not an RFC 3339 time: {text[:40]!r}")
    whole, fraction, zone = match.groups()
    # datetime keeps only microseconds, so the seconds and the fraction are read apart.
    moment = datetime.fromisoformat(whole + ("+00:00" if zone == "Z" else zone))
    nanos = int((fraction or "").ljust(9, "0"))
    return int(moment.timestamp()) * 1_000_000_000 + nanos


@dataclass
class _Tally:
    """How many entries Docker sent, counting each part of a line it split as one, as its `tail`
    does."""

    entries: int = 0


@dataclass
class _Line:
    """One line being put together, kept up to a cap however long it runs."""

    cap: int
    data: bytearray = field(default_factory=bytearray)
    cut: bool = False

    def take(self, chunk: bytes, start: int, end: int) -> list[tuple[bytes, bool]]:
        done: list[tuple[bytes, bool]] = []
        while start < end:
            newline = chunk.find(b"\n", start, end)
            stop = end if newline < 0 else newline
            room = self.cap - len(self.data)
            if stop - start > room:
                self.cut = True
            # Sliced through a view, so that a huge chunk is never copied whole.
            self.data += memoryview(chunk)[start : start + min(stop - start, max(room, 0))]
            if newline < 0:
                break
            done.append(self.finish())
            start = newline + 1
        return done

    @property
    def open(self) -> bool:
        """Whether a line has begun and not yet ended."""
        return bool(self.data) or self.cut

    def finish(self) -> tuple[bytes, bool]:
        line = (bytes(self.data), self.cut)
        self.data.clear()
        self.cut = False
        return line


async def _lines(
    chunks: AsyncIterator[bytes],
    tty: bool,
    cap: int,
    *,
    partial_stamps: bool = False,
    tally: _Tally | None = None,
) -> AsyncGenerator[tuple[bool, bytes, bool]]:
    """Yield (is_stderr, line, whether it was cut) from a log body, holding at most one line.

    With `partial_stamps`, the timestamp Docker puts in front of each frame of a line it split
    (every 16 KiB) is dropped from every frame but the first, so the line reads as it was written.
    """
    lines = {False: _Line(cap), True: _Line(cap)}
    header = bytearray()
    remaining = 0
    stderr = False
    unknown_reported = False
    # The start of a frame that continues a line, held until it shows whether it is a timestamp.
    probe: bytearray | None = None
    async for chunk in chunks:
        if tty:
            for line, cut in lines[False].take(chunk, 0, len(chunk)):
                yield False, line, cut
            continue
        position = 0
        while position < len(chunk):
            if remaining == 0:
                # Eight bytes: the stream (1 for stdout, 2 for stderr), three zeros, and the
                # payload's length, big-endian.
                wanted = 8 - len(header)
                header += chunk[position : position + wanted]
                position += wanted
                if len(header) < 8:
                    break
                stderr = header[0] != 1
                if header[0] not in (1, 2) and not unknown_reported:
                    # Read as stderr, as before; said once a read, since every frame may be odd.
                    unknown_reported = True
                    logger.warning(
                        "Docker sent a log frame of stream type %d, which is neither stdout nor "
                        "stderr; it is read as stderr.",
                        header[0],
                    )
                remaining = int.from_bytes(header[4:8], "big")
                header.clear()
                if tally is not None:
                    tally.entries += 1
                if partial_stamps and remaining and lines[stderr].open:
                    probe = bytearray()
                continue
            if probe is not None:
                taken = min(remaining, len(chunk) - position, _TIMESTAMP_ROOM - len(probe))
                probe += chunk[position : position + taken]
                position += taken
                remaining -= taken
                if b" " not in probe and len(probe) < _TIMESTAMP_ROOM and remaining:
                    continue
                rest = bytes(_without_timestamp(probe))
                probe = None
                for line, cut in lines[stderr].take(rest, 0, len(rest)):
                    yield stderr, line, cut
                continue
            end = min(len(chunk), position + remaining)
            for line, cut in lines[stderr].take(chunk, position, end):
                yield stderr, line, cut
            remaining -= end - position
            position = end
    if probe is not None:
        rest = bytes(_without_timestamp(probe))
        for line, cut in lines[stderr].take(rest, 0, len(rest)):
            yield stderr, line, cut
    for is_stderr, pending in lines.items():
        if pending.open:
            line, cut = pending.finish()
            yield is_stderr, line, cut


def _without_timestamp(start: bytearray) -> bytearray:
    space = start.find(b" ")
    if space > 0:
        try:
            parse_docker_ts(start[:space].decode("ascii"))
        except ValueError:
            return start
        return start[space + 1 :]
    return start


async def demux(
    chunks: AsyncIterator[bytes], tty: bool, *, max_line_bytes: int = DEFAULT_MAX_LINE_BYTES
) -> AsyncIterator[tuple[bool, bytes]]:
    """Yield (is_stderr, one line) from a log body; a line longer than the cap is cut to it."""
    async with contextlib.aclosing(_lines(chunks, tty, max_line_bytes)) as lines:
        async for stderr, line, _ in lines:
            yield stderr, line


def _split_timestamp(line: bytes) -> tuple[int, bytes] | None:
    space = line.find(b" ", 0, _TIMESTAMP_ROOM)
    stamp, body = (line, b"") if space < 0 else (line[:space], line[space + 1 :])
    try:
        return parse_docker_ts(stamp[:_TIMESTAMP_ROOM].decode("ascii")), body
    except ValueError:
        return None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _ms(text: object) -> int | None:
    try:
        ns = parse_docker_ts(_str(text))
    except ValueError:
        return None
    # Docker writes the year 1 for a time that has not happened.
    return ns // 1_000_000 if ns > 0 else None


def _without_part_stamps(body: bytes, stamp: bytes) -> bytes:
    """Drop the timestamps Docker repeats inside a long line from a terminal.

    Without frames to mark where its parts begin, they are found where Docker puts them: every
    16 KiB of the line's text, the line's own timestamp again.
    """
    parts: list[bytes] = []
    start, position = 0, _PART_BYTES
    # Each stamp sits a part's length after the end of the one before, in the line as it is
    # read; the parts are joined once, at the end, rather than the line copied for each.
    while body[position : position + len(stamp)] == stamp:
        parts.append(body[start:position])
        start = position + len(stamp)
        position = start + _PART_BYTES
    if not parts:
        return body
    parts.append(body[start:])
    return b"".join(parts)


def _token(out_ns: int, err_ns: int) -> str:
    return json.dumps({"out": out_ns, "err": err_ns}, separators=(",", ":"))


def _positions(checkpoint: str) -> tuple[int, int]:
    try:
        token = json.loads(checkpoint)
    except (ValueError, RecursionError) as exc:
        raise InvalidCheckpoint("not a Docker checkpoint") from exc
    if not isinstance(token, dict) or set(token) != {"out", "err"}:
        raise InvalidCheckpoint("not a Docker checkpoint")
    positions = token["out"], token["err"]
    if not all(isinstance(p, int) and not isinstance(p, bool) and p >= 0 for p in positions):
        raise InvalidCheckpoint("not a Docker checkpoint")
    if max(positions) > time.time_ns() + _CHECKPOINT_AHEAD_NS:
        raise InvalidCheckpoint("a Docker checkpoint more than a day ahead of the clock")
    return positions


async def _stamped(
    chunks: AsyncIterator[bytes], tty: bool, max_line_bytes: int, tally: _Tally | None = None
) -> AsyncGenerator[tuple[int, bool, bytes, bool]]:
    """Yield (time, is_stderr, text before cleaning, whether it was cut) from a log body read with
    timestamps."""
    last_ts: int | None = None
    cap = 2 * max_line_bytes + _TIMESTAMP_ROOM
    stream = _lines(chunks, tty, cap, partial_stamps=True, tally=tally)
    async with contextlib.aclosing(stream) as lines:
        async for stderr, line, cut in lines:
            if tty and tally is not None:
                # Without frames, a line is an entry, and so is each part after its first.
                tally.entries += 1
            stamped = _split_timestamp(line)
            if stamped is not None:
                last_ts, body = stamped
                if tty:
                    stamp = line[: len(line) - len(body)]
                    whole = _without_part_stamps(body, stamp)
                    if tally is not None:
                        tally.entries += (len(body) - len(whole)) // len(stamp)
                    body = whole
            elif last_ts is not None:
                # A line Docker did not stamp belongs with the one before it.
                body = line
            else:
                continue
            yield last_ts, stderr, body, cut


def _text(body: bytes, cut: bool, max_line_bytes: int) -> str:
    text = clean_text(body, max_line_bytes)
    if cut and not text.endswith(TRUNCATED):
        text += TRUNCATED
    return text


def _docker_time(ts_ns: int) -> str:
    seconds, nanos = divmod(max(ts_ns, 0), 1_000_000_000)
    return f"{seconds}.{nanos:09d}"


async def _batch(
    chunks: AsyncIterator[bytes],
    tty: bool,
    *,
    since_ns: int,
    limit: int,
    max_line_bytes: int,
    max_bytes: int,
    ahead_ns: int | None = None,
    on_ahead: Callable[[], None] | None = None,
) -> tuple[list[RawLine], int, bool]:
    """With `ahead_ns`, a line stamped after it is passed over, and `on_ahead` is called: such a
    line is read on a later run, once the clock has reached it, so that a position taken from it
    cannot hold the stream past lines stamped right that follow it in the log."""
    kept: list[RawLine] = []
    kept_bytes = 0
    next_ts: int | None = None
    async with contextlib.aclosing(_stamped(chunks, tty, max_line_bytes)) as entries:
        async for last_ts, stderr, body, cut in entries:
            if last_ts <= since_ns:
                continue
            if ahead_ns is not None and last_ts > ahead_ns:
                if on_ahead is not None:
                    on_ahead()
                continue
            text = _text(body, cut, max_line_bytes)
            size = len(text.encode("utf-8"))
            # The first line is always kept, however large, so that every read moves on.
            if kept and (len(kept) >= limit or kept_bytes + size > max_bytes):
                next_ts = last_ts
                break
            kept.append(RawLine(last_ts, text, stderr))
            kept_bytes += size
    if next_ts is None:
        return kept, kept[-1].ts_ns if kept else since_ns, False
    # Docker can only be asked for lines after a time, so a position inside a run of lines
    # sharing one time would lose the rest of the run. Give the run back to the next read,
    # unless it is the whole batch: then the rest of it is lost, which only a run longer
    # than the limit at a single nanosecond can cause.
    start_of_run = len(kept)
    while start_of_run > 0 and kept[start_of_run - 1].ts_ns == next_ts:
        start_of_run -= 1
    if start_of_run > 0:
        del kept[start_of_run:]
    return kept, kept[-1].ts_ns, True


class DockerSource:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        own_hostname: str | None = None,
        socket_path: str | None = None,
        remote: bool = False,
    ) -> None:
        """With `remote`, the client reaches Docker through an agent, and failures are worded for
        that host; how streams are listed and logs read does not change."""
        self.client = client
        # Only a hostname that is a container id can identify Panoptes's own container: a short
        # or custom one would match the start of unrelated ids.
        hostname = (own_hostname or "").lower()
        self._own_id_prefix = hostname if _CONTAINER_HOSTNAME.fullmatch(hostname) else None
        self._socket_path = socket_path
        self._ahead_reported: set[str] = set()
        self._where = socket_path or client.base_url.netloc.decode("ascii")
        self._remote = remote
        self._docker = (
            f"Docker through the agent at {self._where}" if remote else f"Docker at {self._where}"
        )

    @classmethod
    def connect(cls, docker_host: str, *, own_hostname: str | None = None) -> Self:
        timeout = httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)
        if docker_host.startswith("unix://") and len(docker_host) > len("unix://"):
            path = docker_host.removeprefix("unix://")
            transport = httpx.AsyncHTTPTransport(uds=path)
            client = httpx.AsyncClient(
                transport=transport, base_url="http://docker", timeout=timeout
            )
            return cls(client, own_hostname=own_hostname, socket_path=path)
        if docker_host.startswith("tcp://") and len(docker_host) > len("tcp://"):
            address = docker_host.removeprefix("tcp://")
            client = httpx.AsyncClient(base_url=f"http://{address}", timeout=timeout)
            return cls(client, own_hostname=own_hostname)
        # The value is not repeated: it can hold a user name and password.
        scheme, found, _ = docker_host.partition("://")
        if scheme in ("unix", "tcp") and found:
            given = f"nothing follows {scheme}://"
        elif found and scheme.isalnum():
            given = f"it starts with {scheme}://"
        else:
            given = "it is empty" if not docker_host else "it has neither"
        raise SourceUnreachable(
            "PANOPTES_DOCKER_HOST must be unix:// followed by the path of a socket, or tcp:// "
            f"followed by a host and port, but {given}."
        )

    @property
    def remote(self) -> bool:
        return self._remote

    async def aclose(self) -> None:
        await self.client.aclose()

    async def health(self) -> list[Observation]:
        return []

    async def host_name(self) -> str:
        info = _dict(await self._get_json("/info"))
        return _str(info.get("Name")) or "local"

    async def facts(self) -> dict[str, str] | None:
        try:
            info = _dict(await self._get_json("/info"))
        except Exception as exc:
            # A socket proxy may refuse `/info`, which costs the pass nothing but this fact.
            logger.debug("Docker's /info could not be read (%s).", type(exc).__name__)
            return None
        found = {}
        for key, field_ in (("docker", "ServerVersion"), ("kernel", "KernelVersion")):
            if (value := clean_fact(info.get(field_))) is not None:
                found[key] = value
        return found

    async def list_streams(self) -> list[StreamInfo]:
        listing = await self._get_json("/containers/json", params={"all": "1"})
        if not isinstance(listing, list):
            raise self._unreadable("/containers/json")
        if len(listing) > MAX_CONTAINERS:
            logger.warning(
                "Docker lists %d containers; only the first %d are watched.",
                len(listing),
                MAX_CONTAINERS,
            )
        streams = []
        for summary in listing[:MAX_CONTAINERS]:
            container_id = _str(_dict(summary).get("Id"))
            if not _CONTAINER_ID.fullmatch(container_id):
                # Docker's value is not repeated, nor put in a path to ask Docker about it.
                logger.warning(
                    "Docker listed a container whose id is not a container id; it is skipped."
                )
                continue
            if self._is_own(container_id):
                continue
            path = f"/containers/{quote(container_id, safe='')}/json"
            inspected = await self._get_json(path, missing_ok=True)
            # Removed between the listing and its inspection.
            if inspected is not None:
                streams.append(self._stream(container_id, _dict(inspected)))
        return streams

    def _report_ahead(self, stream: StreamInfo) -> None:
        # Once a container for the life of the source: every read would otherwise say it again.
        if stream.container_id in self._ahead_reported:
            return
        self._ahead_reported.add(stream.container_id)
        logger.warning(
            "Some log lines of %s are stamped more than a day ahead of this clock; they are read "
            "once the clock reaches them.",
            ascii(stream.name[:80]),
        )

    def _is_own(self, container_id: str) -> bool:
        # Left out entirely, not just ignored: Panoptes's own warnings about what it read must
        # never become something it reads.
        return self._own_id_prefix is not None and container_id.startswith(self._own_id_prefix)

    def _stream(self, container_id: str, inspected: dict[str, Any]) -> StreamInfo:
        config = _dict(inspected.get("Config"))
        state = _dict(inspected.get("State"))
        labels = {str(k): v for k, v in _dict(config.get("Labels")).items() if isinstance(v, str)}
        name = _str(inspected.get("Name")).removeprefix("/") or container_id[:12]
        driver = _str(_dict(_dict(inspected.get("HostConfig")).get("LogConfig")).get("Type"))
        status = _str(state.get("Status"))
        health = _dict(state.get("Health")).get("Status")
        return StreamInfo(
            key=stream_key(name, labels),
            name=name,
            container_id=container_id,
            image=_str(config.get("Image")),
            image_id=_str(inspected.get("Image")),
            created_ms=_ms(inspected.get("Created")) or 0,
            log_driver=driver,
            logs_available=driver in LOG_DRIVERS_WITH_LOGS,
            ignored=labels.get("panoptes.ignore", "").strip().lower() == "true",
            tty=config.get("Tty") is True,
            state=ContainerState(
                status=status,
                health=health if isinstance(health, str) and health else None,
                restart_count=_int(inspected.get("RestartCount")),
                oom_killed=state.get("OOMKilled") is True,
                exit_code=_int(state.get("ExitCode")) if status in ("exited", "dead") else None,
                finished_ms=_ms(state.get("FinishedAt")),
                started_ms=_ms(state.get("StartedAt")),
            ),
        )

    async def fetch_logs(
        self,
        stream: StreamInfo,
        *,
        checkpoint: str | None,
        start_ns: int,
        limit: int,
        max_line_bytes: int,
        max_bytes: int,
    ) -> LogBatch:
        start_ns = max(start_ns, 0)
        out_ns, err_ns = (start_ns, start_ns) if checkpoint is None else _positions(checkpoint)
        if not stream.logs_available:
            # Docker answers with an error for a driver it cannot read back.
            return LogBatch([], _token(out_ns, err_ns), False)
        if stream.tty:
            # A terminal has one output stream: everything arrives as stdout.
            lines, out_ns, truncated = await self._read(
                stream, "tty", out_ns, limit, max_line_bytes, max_bytes
            )
            return LogBatch(lines, _token(out_ns, err_ns), truncated)
        # Docker copies stdout and stderr into its log in two threads, so the log file holds them
        # out of timestamp order across the two. Each is in order on its own, and only a read of
        # one stream at a time can resume from a time without losing or repeating lines.
        # stderr is read first, with half of each cap, and stdout gets what stderr left: a
        # container that writes only to stdout keeps the whole budget, and a flood on stderr
        # cannot starve stdout below half. Each read keeps at least one line, so both move on.
        err, err_ns, err_cut = await self._read(
            stream, "stderr", err_ns, -(-limit // 2), max_line_bytes, -(-max_bytes // 2)
        )
        err_bytes = sum(len(line.text.encode("utf-8")) for line in err)
        out, out_ns, out_cut = await self._read(
            stream, "stdout", out_ns, limit - len(err), max_line_bytes, max_bytes - err_bytes
        )
        # Stable, so that stdout comes first where the two share a time.
        merged = sorted(out + err, key=lambda line: line.ts_ns)
        return LogBatch(merged, _token(out_ns, err_ns), out_cut or err_cut)

    async def _read(
        self,
        stream: StreamInfo,
        which: str,
        since_ns: int,
        limit: int,
        max_line_bytes: int,
        max_bytes: int,
    ) -> tuple[list[RawLine], int, bool]:
        """Read one output stream after a time: its lines, its new position, and whether it stopped
        short."""
        path = f"/containers/{quote(stream.container_id, safe='')}/logs"
        params = {
            "stdout": "0" if which == "stderr" else "1",
            "stderr": "0" if which == "stdout" else "1",
            "timestamps": "1",
            "since": _docker_time(since_ns),
        }
        try:
            async with self.client.stream("GET", path, params=params) as response:
                if response.status_code == httpx.codes.NOT_FOUND:
                    return [], since_ns, False
                await self._check(response, path)
                return await _batch(
                    response.aiter_bytes(),
                    stream.tty,
                    since_ns=since_ns,
                    limit=limit,
                    max_line_bytes=max_line_bytes,
                    max_bytes=max_bytes,
                    ahead_ns=time.time_ns() + _CHECKPOINT_AHEAD_NS,
                    on_ahead=lambda: self._report_ahead(stream),
                )
        except httpx.TransportError as exc:
            raise self._unreachable(exc) from None

    async def read_logs(
        self,
        container_id: str,
        *,
        since_ns: int,
        until_ns: int | None,
        tail: int,
        max_line_bytes: int,
    ) -> LogRead:
        if not _CONTAINER_ID.fullmatch(container_id):
            # Not put in a path: no container can have it, and it would reach Docker as given.
            raise ContainerGone
        inspected = await self._get_json(f"/containers/{container_id}/json", missing_ok=True)
        if inspected is None:
            raise ContainerGone
        tty = _dict(_dict(inspected).get("Config")).get("Tty") is True
        path = f"/containers/{container_id}/logs"
        params = {"stdout": "1", "stderr": "1", "timestamps": "1", "since": _docker_time(since_ns)}
        if until_ns is None:
            params["tail"] = str(tail)
        else:
            # Docker takes the tail of the whole log before it applies `until`, so a range that
            # ends in the past would come back empty from a busy container. It is read whole
            # instead, and only its newest lines are kept.
            params["until"] = _docker_time(until_ns)
        # Kept as Docker sent it, and cleaned only once the newest are known.
        kept: deque[tuple[int, bool, bytes, bool]] = deque(maxlen=max(tail, 1))
        dropped = False
        # A line from before the window shows that the read reached back past its start.
        reached_start = False
        # A line cut at the byte cap loses what follows the cap, the stamps of its later parts
        # among them, so the entries it held cannot be counted.
        overlong = False
        tally = _Tally()
        try:
            async with self.client.stream("GET", path, params=params) as response:
                if response.status_code == httpx.codes.NOT_FOUND:
                    raise ContainerGone
                await self._check(response, path)
                entries = _stamped(response.aiter_bytes(), tty, max_line_bytes, tally)
                async with contextlib.aclosing(entries) as stamped:
                    async for entry in stamped:
                        ts_ns = entry[0]
                        overlong = overlong or entry[3]
                        if ts_ns <= since_ns:
                            reached_start = True
                            continue
                        if until_ns is not None and ts_ns > until_ns:
                            continue
                        dropped = dropped or len(kept) == kept.maxlen
                        kept.append(entry)
        except httpx.TransportError as exc:
            raise self._unreachable(exc) from None
        streams: dict[bool, list[RawLine]] = {False: [], True: []}
        for ts_ns, stderr, body, cut in kept:
            streams[stderr].append(RawLine(ts_ns, _text(body, cut, max_line_bytes), stderr))
        # Each output stream stays in the order Docker wrote it; only the two are interleaved.
        lines = list(heapq.merge(streams[False], streams[True], key=lambda line: line.ts_ns))
        # Docker counts its tail in entries, the parts of a long line among them, so a read can
        # stop inside a line, or between a line and the next, with fewer lines than asked for.
        if until_ns is None and overlong:
            # Fail closed: the tally may have missed entries, so the tail may have cut the read.
            return LogRead(lines, True)
        tail_cut = until_ns is None and tally.entries >= tail and not reached_start
        return LogRead(lines, dropped or tail_cut)

    async def _get_json(
        self, path: str, *, params: Mapping[str, str] | None = None, missing_ok: bool = False
    ) -> Any:
        try:
            async with self.client.stream("GET", path, params=params) as response:
                if missing_ok and response.status_code == httpx.codes.NOT_FOUND:
                    return None
                await self._check(response, path)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_REPLY_BYTES:
                        raise self._unreadable(path)
        except httpx.TransportError as exc:
            raise self._unreachable(exc) from None
        try:
            return json.loads(body)
        except ValueError, RecursionError:
            raise self._unreadable(path) from None

    async def _check(self, response: httpx.Response, path: str) -> None:
        status = response.status_code
        if status < 400:
            return
        if self._remote and status in (401, 403, 429, 502):
            # Every later read would be refused the same way, so the host's pass ends here.
            body = await read_start(response)
            if (refusal := agent_refusal(status, body)) is not None:
                raise ConnectionLost(refusal)
            if status == 502 and agent_message(body) == relay.DOCKER_UNREACHABLE:
                raise ConnectionLost(
                    f"The agent at {self._where} could not reach Docker on its host; check that "
                    "Docker is running there and that the agent's PANOPTES_DOCKER_HOST points at "
                    "it."
                )
        # Docker's message is not repeated: it can quote a container's name or command.
        if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            proxy = (
                "if the agent reads Docker through a socket proxy"
                if self._remote
                else "if it is a socket proxy"
            )
            raise SourceUnreachable(
                f"{self._docker} refused to answer {path} (HTTP {status}); {proxy}, allow that "
                "request in its settings."
            )
        raise SourceUnreachable(f"{self._docker} answered {path} with HTTP {status}.")

    def _unreadable(self, path: str) -> SourceUnreachable:
        return SourceUnreachable(
            f"{self._docker} answered {path} with a reply Panoptes could not read."
        )

    def _unreachable(self, exc: httpx.TransportError) -> SourceUnreachable:
        """The sentence for a transport failure. Only a failure to connect means nothing more can
        be read from Docker now; one that came while a reply was being read is about that reply,
        as when one container's log read stalls, and the other containers are still read."""
        kind = (
            ConnectionLost
            if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
            else SourceUnreachable
        )
        if self._remote and kind is ConnectionLost:
            return kind(agent_connect_failure(exc))
        timeout = self.client.timeout
        if isinstance(exc, httpx.ConnectTimeout):
            return kind(
                f"Docker did not answer at {self._where} within {timeout.connect or 0:g} seconds; "
                "check that the host is up and that PANOPTES_DOCKER_HOST points at it."
            )
        if isinstance(exc, httpx.TimeoutException):
            return kind(
                f"{self._docker} stopped sending for {timeout.read or 0:g} "
                "seconds, which usually means it is overloaded or restarting."
            )
        if self._remote:
            return kind(f"The agent at {self._where} stopped answering part-way through a reply.")
        causes = _os_errors(exc)
        path = self._socket_path
        if path is not None and not os.path.exists(path):
            return kind(
                f"There is no Docker socket at {path}; mount the host's socket there, or set "
                "PANOPTES_DOCKER_HOST to the address of a socket proxy."
            )
        if path is not None and (
            any(isinstance(c, PermissionError) for c in causes)
            or not os.access(path, os.R_OK | os.W_OK)
        ):
            return kind(_permission_denied(path))
        refused = any(isinstance(c, ConnectionRefusedError) for c in causes)
        if refused and path is not None:
            return kind(
                f"Docker refused the connection at {self._where}; check that Docker is running "
                "and that PANOPTES_DOCKER_HOST points at it."
            )
        if refused:
            return kind(
                f"Nothing accepted the connection at {self._where}; check that Docker or the "
                "socket proxy is running there and that PANOPTES_DOCKER_HOST names the right host "
                "and port."
            )
        reasons = [c.strerror for c in causes if c.strerror]
        reason = reasons[0] if reasons else "the connection failed"
        return kind(f"Panoptes could not reach Docker at {self._where} ({reason}).")


def _os_errors(exc: BaseException) -> list[OSError]:
    """The operating system's errors under httpx's, outermost first.

    Over TCP the first is a summary without an errno ("All connection attempts failed"), and the
    refusal that says what happened is under it.
    """
    found: list[OSError] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, OSError):
            found.append(current)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return found


def _permission_denied(path: str) -> str:
    uid = os.getuid()
    try:
        group = f"group {os.stat(path).st_gid}"
    except OSError:
        group = "its group"
    return (
        f"Panoptes runs as uid {uid} and may not open the Docker socket {path}, so add "
        f"{group} to the container with group_add, or start the container as root so that "
        "Panoptes can drop to an unprivileged user that has it."
    )
