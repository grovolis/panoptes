"""The Docker host Panoptes runs on, as a source the hub and the run-once command both read."""

import socket
import time
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.crypto import SecretBox
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.settings import get_pipeline_settings
from panoptes.triage.phase import DryRunSink

_DAY_MS = 24 * 60 * 60 * 1000
# Docker's own name for itself is shown to users; it is cut, since it comes from the daemon.
MAX_NAME_CHARS = 200


async def open_local_sources(engine: AsyncEngine, docker_host: str | None) -> dict[int, Source]:
    """The local Docker source by its id, its row created if it is new; empty when it is off.

    Only the database is consulted, so that the hub serves at once however Docker is doing. The
    row is named after the Docker host by the first pass that reaches it (see LocalRuns).
    """
    if docker_host is None:
        return {}
    now_ms = time.time_ns() // 1_000_000
    async with engine.begin() as conn:
        learning_days = (await get_pipeline_settings(conn)).learning_days
        source_id = await store.ensure_local_source(
            conn, None, now_ms, now_ms + learning_days * _DAY_MS
        )
    # Inside a container the hostname is the start of the container's id, which is how the source
    # knows to leave Panoptes's own container alone.
    return {source_id: DockerSource.connect(docker_host, own_hostname=socket.gethostname())}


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
