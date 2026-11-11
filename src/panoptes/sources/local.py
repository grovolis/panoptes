"""The Docker host Panoptes runs on, as a source the hub and the run-once command both read."""

import socket
import time
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import Source, SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.settings import get_pipeline_settings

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
    """run_once, with the Docker source named after its host before the first pass that reaches
    it. Until then the name stays as it was, `local` for a new source."""

    def __init__(self) -> None:
        self._named: set[int] = set()

    async def __call__(self, engine: AsyncEngine, sources: Mapping[int, Source]) -> RunSummary:
        for source_id, source in sources.items():
            if source_id in self._named or not isinstance(source, DockerSource):
                continue
            try:
                name = (await source.host_name())[:MAX_NAME_CHARS]
            except SourceUnreachable:
                # The pass that follows records why, and the next one tries again.
                continue
            async with engine.begin() as conn:
                await store.rename_source(conn, source_id, name)
            self._named.add(source_id)
        return await run_once(engine, sources)


async def close_sources(sources: Mapping[int, Source]) -> None:
    for source in sources.values():
        await source.aclose()
