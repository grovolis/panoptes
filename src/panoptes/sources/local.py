"""The sources the hub and the run-once command read: the Docker host Panoptes runs on, and every
Home Assistant instance the owner added."""

import socket
import time
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import LogBatch, LogRead, Source, SourceUnreachable, StreamInfo
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret
from panoptes.store.settings import PipelineSettings, get_pipeline_settings
from panoptes.triage.phase import DryRunSink

_DAY_MS = 24 * 60 * 60 * 1000
# Docker's own name for itself is shown to users; it is cut, since it comes from the daemon.
MAX_NAME_CHARS = 200
TOKEN_UNREADABLE = "The stored Home Assistant token cannot be read; enter it again."  # noqa: S105
URL_UNUSABLE = "The stored Home Assistant address cannot be used; enter it again."
# Home Assistant gives its own time zone; this is only for an instance that does not.
_FALLBACK_ZONE = "UTC"


class UnopenedSource:
    """A source that could not be opened: every pass finds it unreachable, for the reason given,
    rather than the hub failing to start."""

    def __init__(self, sentence: str) -> None:
        self._sentence = sentence

    async def list_streams(self) -> list[StreamInfo]:
        raise SourceUnreachable(self._sentence)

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
        raise SourceUnreachable(self._sentence)

    async def read_logs(
        self,
        container_id: str,
        *,
        since_ns: int,
        until_ns: int | None,
        tail: int,
        max_line_bytes: int,
    ) -> LogRead:
        raise SourceUnreachable(self._sentence)

    async def health(self) -> list[Observation]:
        raise SourceUnreachable(self._sentence)

    async def aclose(self) -> None:
        return None


async def open_sources(
    engine: AsyncEngine, box: SecretBox, docker_host: str | None
) -> dict[int, Source]:
    """Every source to read by its id: the local Docker, its row created if it is new, unless
    it is off in the configuration, and every Home Assistant source that is turned on.

    Only the database is consulted, so that the hub serves at once however the sources are
    doing. The local Docker is opened even while it is turned off, since the setup wizard turns
    it on and off between passes; the runner reads only the sources turned on. The Docker row is
    named after its host by the first pass that reaches it (see LocalRuns).
    """
    opened: dict[int, Source] = {}
    now_ms = time.time_ns() // 1_000_000
    async with engine.begin() as conn:
        settings = await get_pipeline_settings(conn)
        if docker_host is not None:
            source_id = await store.ensure_local_source(
                conn, None, now_ms, now_ms + settings.learning_days * _DAY_MS
            )
            # Inside a container the hostname is the start of the container's id, which is how
            # the source knows to leave Panoptes's own container alone.
            opened[source_id] = DockerSource.connect(docker_host, own_hostname=socket.gethostname())
        for config in await store.enabled_ha_sources(conn):
            opened[config.id] = await _home_assistant(conn, box, config, settings)
    return opened


async def _home_assistant(
    conn: AsyncConnection, box: SecretBox, config: store.HaSourceConfig, settings: PipelineSettings
) -> Source:
    try:
        token = await get_secret(conn, box, store.ha_token_name(config.id))
    except SecretUnreadable:
        token = None
    if token is None:
        return UnopenedSource(TOKEN_UNREADABLE)
    if not isinstance(config.url, str):
        return UnopenedSource(URL_UNUSABLE)
    try:
        return HomeAssistantSource(
            config.url, token, time_zone_fallback=_FALLBACK_ZONE, settings=settings
        )
    except Exception:
        # The client's own message could repeat the address; the sentence says what to do.
        return UnopenedSource(URL_UNUSABLE)


class LocalRuns:
    """run_once, with the Docker source named after its host by the first pass that lists its
    containers. Until then the name stays as it was, `local` for a new source.

    The name is asked for only once Docker has answered in a pass, so that a Docker that hangs
    costs no extra time-out, and only until it has been given once since the hub started.
    """

    def __init__(
        self, box: SecretBox, dry_run_sink: DryRunSink | None = None, *, dry_run: bool = False
    ) -> None:
        self._named: set[int] = set()
        self._box = box
        self._dry_run_sink = dry_run_sink
        self._dry_run = dry_run

    async def __call__(self, engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        async def name(source_id: int, source: Source) -> None:
            if source_id in self._named or not isinstance(source, DockerSource):
                return
            host = (await source.host_name())[:MAX_NAME_CHARS]
            async with engine.begin() as conn:
                await store.rename_source(conn, source_id, host)
            self._named.add(source_id)

        return await run_once(
            engine,
            sources,
            box=self._box,
            on_listed=name,
            dry_run_sink=self._dry_run_sink,
            dry_run=self._dry_run,
        )


async def close_sources(sources: Mapping[int, Source]) -> None:
    for source in sources.values():
        await source.aclose()
