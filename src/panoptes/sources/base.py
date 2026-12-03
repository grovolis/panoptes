"""What every source gives the pipeline: its streams, and the log lines of each after a checkpoint.

A source never writes to the system it reads.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from panoptes.pipeline.types import RawLine

if TYPE_CHECKING:
    # Observations are about streams, so their module imports this one.
    from panoptes.pipeline.observations import Observation
    from panoptes.store.settings import PipelineSettings


class SourceUnreachable(Exception):
    """The source cannot be read. The message is one plain sentence, with the fix where known."""


class ConnectionLost(SourceUnreachable):
    """The connection to the source failed, so nothing more can be read from it for now."""


class ChecksUnreadable(Exception):
    """The source answered, but its own checks could not be read. The message is one plain
    sentence; what the checks found last stands until they are read again."""


class ContainerGone(Exception):
    """The container asked about does not exist, or no longer does."""


class InvalidCheckpoint(ValueError):
    """A checkpoint the source cannot read, so the stream has to start again from a time."""


class PositionLost(InvalidCheckpoint):
    """A checkpoint the source wrote that the system it reads could not read on from. The message
    is one plain sentence, which the run's errors show: unlike a checkpoint of the wrong shape, it
    says something about the system."""


@dataclass(frozen=True)
class ContainerState:
    status: str
    health: str | None
    restart_count: int
    oom_killed: bool
    # Only for a container that has stopped; a running one has no exit code yet.
    exit_code: int | None
    finished_ms: int | None
    # When the container last started; None for one never started and for what is not a container.
    started_ms: int | None = None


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
    # What the stream is: `container`, or for Home Assistant `ha_core`, `ha_supervisor`,
    # `ha_host` or `ha_addon`.
    kind: str = "container"


@dataclass(frozen=True)
class LogBatch:
    lines: list[RawLine]
    # Where the next read starts, in a form only the source that wrote it reads.
    checkpoint: str
    truncated: bool
    # The log could not be had, as a journal endpoint answering 404: nothing read, and nothing to
    # say the stream was quiet.
    unavailable: bool = False


@dataclass(frozen=True)
class LogRead:
    lines: list[RawLine]
    # Whether the read may have stopped short of the start: its oldest line can then be the middle
    # of an event.
    cut: bool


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

    # The lines after `since_ns` and up to `until_ns` (with none, up to now), at most the newest
    # `tail` entries, each output stream in the order it was written; for the logs view, so
    # nothing is kept. A container that does not exist raises ContainerGone.
    async def read_logs(
        self,
        container_id: str,
        *,
        since_ns: int,
        until_ns: int | None,
        tail: int,
        max_line_bytes: int,
    ) -> LogRead: ...

    # Findings about the source as a whole rather than one of its streams; a Docker host has none.
    # Called after `list_streams` in the same pass. Raises SourceUnreachable when the source cannot
    # be reached, and ChecksUnreadable when it answered but not in a form the checks can read.
    async def health(self) -> list[Observation]: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class UsesSettings(Protocol):
    """A source whose reads depend on the pipeline's settings. It is handed them at the start of
    each pass, so that a change applies from the next pass without reopening the source."""

    def use_settings(self, settings: PipelineSettings) -> None: ...


@runtime_checkable
class HasFacts(Protocol):
    """A source that can say what it is running on, such as Docker's version and the host's
    kernel, which the pass compares with what it said before to tell maintenance."""

    async def facts(self) -> dict[str, str] | None:
        """What the source says of itself now, or None when it could not be read, which leaves
        the stored facts as they were."""
        ...
