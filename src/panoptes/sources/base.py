"""What every source gives the pipeline: its streams, and the log lines of each after a checkpoint.

A source never writes to the system it reads.
"""

from dataclasses import dataclass
from typing import Protocol

from panoptes.pipeline.types import RawLine


class SourceUnreachable(Exception):
    """The source cannot be read. The message is one plain sentence, with the fix where known."""


class ConnectionLost(SourceUnreachable):
    """The connection to the source failed, so nothing more can be read from it for now."""


class InvalidCheckpoint(ValueError):
    """A checkpoint the source cannot read, so the stream has to start again from a time."""


@dataclass(frozen=True)
class ContainerState:
    status: str
    health: str | None
    restart_count: int
    oom_killed: bool
    # Only for a container that has stopped; a running one has no exit code yet.
    exit_code: int | None
    finished_ms: int | None


@dataclass(frozen=True)
class StreamInfo:
    key: str
    name: str
    container_id: str
    image: str
    image_id: str
    created_ms: int
    log_driver: str
    logs_available: bool
    ignored: bool
    # A container with a terminal has one output stream and no framing around its lines.
    tty: bool
    state: ContainerState


@dataclass(frozen=True)
class LogBatch:
    lines: list[RawLine]
    # Where the next read starts, in a form only the source that wrote it reads.
    checkpoint: str
    truncated: bool


class Source(Protocol):
    async def list_streams(self) -> list[StreamInfo]: ...

    # Reads after `checkpoint`, a value this source returned earlier; with none, after `start_ns`.
    # A checkpoint the source cannot read raises InvalidCheckpoint.
    async def fetch_logs(
        self,
        stream: StreamInfo,
        *,
        checkpoint: str | None,
        start_ns: int,
        limit: int,
        max_line_bytes: int,
        max_bytes: int,
    ) -> LogBatch: ...

    async def aclose(self) -> None: ...
