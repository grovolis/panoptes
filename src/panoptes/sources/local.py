"""The sources the hub and the run-once command read: the Docker host Panoptes runs on, every
Docker host paired with an agent and every Home Assistant instance the owner added."""

import asyncio
import logging
import socket
import time
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import PassFunction, RunSummary, run_once
from panoptes.pipeline.windows import Tails
from panoptes.sources.agent_client import connect_agent
from panoptes.sources.base import LogBatch, LogRead, Source, SourceUnreachable, StreamInfo
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret
from panoptes.store.settings import PipelineSettings, get_pipeline_settings
from panoptes.triage.phase import DryRunSink

# Docker's own name for itself is shown to users; it is cut, since it comes from the daemon.
MAX_NAME_CHARS = 200
TOKEN_UNREADABLE = "The stored Home Assistant token cannot be read; enter it again."  # noqa: S105
URL_UNUSABLE = "The stored Home Assistant address cannot be used; enter it again."
AGENT_UNREADABLE = "The agent's token or certificate could not be read; add the host again."
# Home Assistant gives its own time zone; this is only for an instance that does not.
_FALLBACK_ZONE = "UTC"

logger = logging.getLogger(__name__)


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
    engine: AsyncEngine, box: SecretBox, docker_host: str | None, *, create_local: bool = True
) -> dict[int, Source]:
    """Every source to read by its id: the local Docker, its row created if it is new, unless
    it is off in the configuration, and every paired host and Home Assistant source that is
    turned on.

    Only the database is consulted, so that the hub serves at once however the sources are
    doing. The local Docker is opened even while it is turned off, since the setup wizard turns
    it on and off between passes; the runner reads only the sources turned on. The Docker row is
    named after its host by the first pass that reaches it (see LocalRuns).

    Without `create_local` nothing is written, so that `doctor` can open the sources through a
    read-only engine, and a local Docker that has no row yet is left out.
    """
    opened: dict[int, Source] = {}
    now_ms = time.time_ns() // 1_000_000
    async with engine.begin() if create_local else engine.connect() as conn:
        settings = await get_pipeline_settings(conn)
        local_id: int | None = None
        if docker_host is not None and create_local:
            local_id = await store.ensure_local_source(conn, None, now_ms)
        elif docker_host is not None:
            local = await store.get_local_source(conn)
            local_id = None if local is None else local.id
        if docker_host is not None and local_id is not None:
            # Inside a container the hostname is the start of the container's id, which is how
            # the source knows to leave Panoptes's own container alone.
            opened[local_id] = DockerSource.connect(docker_host, own_hostname=socket.gethostname())
        for host in await store.agent_hosts(conn):
            opened[host.id] = await _agent(conn, box, host)
        for config in await store.enabled_ha_sources(conn):
            opened[config.id] = await _home_assistant(conn, box, config, settings)
    return opened


async def _agent(conn: AsyncConnection, box: SecretBox, host: store.HostConfig) -> Source:
    try:
        token = await get_secret(conn, box, store.agent_token_name(host.id))
    except SecretUnreadable:
        token = None
    if token is None or host.address is None or host.port is None or host.cert is None:
        return UnopenedSource(AGENT_UNREADABLE)
    try:
        return connect_agent(host.address, host.port, host.cert, token)
    except Exception as exc:
        # Only the type: the message could quote the stored certificate or address.
        logger.warning(
            "Host %d could not be opened (%s); it is unreachable until it is added again.",
            host.id,
            type(exc).__name__,
        )
        return UnopenedSource(AGENT_UNREADABLE)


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
    """run_once, with the local Docker source named after its host by the first pass that lists
    its containers. Until then the name stays as it was, `local` for a new source. A host read
    through an agent keeps the name the owner gave it.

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
        # Kept for the hub's life, so that a window's lines before may come from the pass before.
        self._tails = Tails()

    async def __call__(
        self, engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
    ) -> RunSummary:
        async def name(source_id: int, source: Source) -> None:
            if source_id in self._named or not isinstance(source, DockerSource) or source.remote:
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
            requested=requested,
            tails=self._tails,
        )


async def close_sources(sources: Mapping[int, Source]) -> None:
    for source in sources.values():
        await source.aclose()


class LiveSources:
    """The opened sources by id, in the one mapping the schedule and the logs view read, kept in
    step with the database without a restart.

    A source is opened again, or closed and dropped, only between passes: a change made while a
    pass is running waits for it to end, so that no pass reads from a source closed under it.
    """

    def __init__(self, engine: AsyncEngine, box: SecretBox, docker_host: str | None) -> None:
        self._engine = engine
        self._box = box
        self._docker_host = docker_host
        self.opened: dict[int, Source] = {}
        # Held for the length of each pass, and of each change between passes.
        self._lock = asyncio.Lock()
        self._changed: set[int] = set()
        self._live = False

    async def start(self) -> None:
        self.opened.clear()
        self.opened.update(await open_sources(self._engine, self._box, self._docker_host))
        self._live = True

    async def close(self) -> None:
        # Under the lock, so that a change being applied cannot open a source after this.
        async with self._lock:
            self._live = False
            self._changed.clear()
            await close_sources(self.opened)
            self.opened.clear()

    def runs(self, run: PassFunction) -> PassFunction:
        """`run`, made to hold back changes to the sources until the pass has ended."""

        async def guarded(
            engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
        ) -> RunSummary:
            async with self._lock:
                # Changes a failure left for a later pass are tried again first.
                await self._apply()
                try:
                    return await run(engine, sources, requested=requested)
                finally:
                    await self._apply()

        return guarded

    async def changed(self, source_id: int) -> None:
        """Open the source again as the database now has it, or drop it when it is turned off or
        removed: at once between passes, or as the pass that is running ends."""
        if not self._live:
            return
        self._changed.add(source_id)
        if self._lock.locked():
            return
        async with self._lock:
            await self._apply()

    async def _apply(self) -> None:
        failed: set[int] = set()
        while self._live and self._changed:
            source_id = self._changed.pop()
            try:
                await self._reopen(source_id)
            except Exception as exc:
                # Only the type: the message could carry the address.
                logger.warning(
                    "Source %d could not be opened again (%s); the next run tries again.",
                    source_id,
                    type(exc).__name__,
                )
                failed.add(source_id)
        self._changed |= failed

    async def _reopen(self, source_id: int) -> None:
        replacement: Source | None = None
        async with self._engine.connect() as conn:
            found = await store.get_source(conn, source_id)
            # The local Docker stays open whether on or off, and is never removed.
            if found is not None and found.kind == store.LOCAL_KIND:
                return
            if found is not None and found.kind == store.HA_KIND and found.enabled:
                settings = await get_pipeline_settings(conn)
                config = store.HaSourceConfig(found.id, found.url)
                replacement = await _home_assistant(conn, self._box, config, settings)
            if found is not None and found.kind == store.AGENT_KIND:
                host = await store.host_config(conn, source_id)
                # A host waiting for pairing is never opened.
                if host is not None and host.enabled and host.paired:
                    replacement = await _agent(conn, self._box, host)
        previous = self.opened.pop(source_id, None)
        if replacement is not None:
            self.opened[source_id] = replacement
        if previous is not None:
            await previous.aclose()
