"""The Docker host Panoptes runs on, as a source the hub and the run-once command both read."""

import logging
import socket
import time

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.sources.base import Source, SourceUnreachable
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.settings import get_pipeline_settings

logger = logging.getLogger(__name__)

_DAY_MS = 24 * 60 * 60 * 1000


async def open_local_sources(engine: AsyncEngine, docker_host: str | None) -> dict[int, Source]:
    """The local Docker source by its id, its row created if it is new; empty when it is off.

    A Docker that cannot be reached still gets its source, so that the runs record why.
    """
    if docker_host is None:
        return {}
    # Inside a container the hostname is the start of the container's id, which is how the source
    # knows to leave Panoptes's own logs alone.
    source = DockerSource.connect(docker_host, own_hostname=socket.gethostname())
    try:
        name: str | None = await source.host_name()
    except SourceUnreachable:
        name = None
    try:
        now_ms = time.time_ns() // 1_000_000
        async with engine.begin() as conn:
            learning_days = (await get_pipeline_settings(conn)).learning_days
            source_id = await store.ensure_local_source(
                conn, name, now_ms, now_ms + learning_days * _DAY_MS
            )
    except BaseException:
        await source.aclose()
        raise
    return {source_id: source}


async def close_sources(sources: dict[int, Source]) -> None:
    for source in sources.values():
        await source.aclose()
