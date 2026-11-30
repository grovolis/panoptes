from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.pipeline.observations import docker_observations
from panoptes.sources.base import ContainerState, StreamInfo
from panoptes.store import pipeline as store
from panoptes.store.settings import PipelineSettings

T0 = 1_767_323_045_000


def _info(started_ms: int | None) -> StreamInfo:
    return StreamInfo(
        key="app",
        name="app",
        container_id="c" * 64,
        image="example/app:1.0",
        image_id="sha256:" + "ab" * 32,
        created_ms=T0 - 60_000,
        log_driver="json-file",
        logs_available=True,
        ignored=False,
        tty=False,
        state=ContainerState(
            status="running",
            health=None,
            restart_count=0,
            oom_killed=False,
            exit_code=None,
            finished_ms=None,
            started_ms=started_ms,
        ),
    )


async def test_a_streams_start_time_is_stored_and_read_back(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "local", T0, T0)
        info = _info(5)
        _, snapshot = docker_observations(None, info, now_ms=T0, settings=PipelineSettings())
        await store.save_stream(conn, source_id, info, snapshot, T0)
        stored = await store.get_stream(conn, source_id, "app")
    assert stored is not None
    assert stored.snapshot.started_ms == 5
    async with engine.begin() as conn:
        again = replace(stored.snapshot, started_ms=None)
        await store.save_stream(conn, source_id, _info(None), again, T0 + 1)
        stored = await store.get_stream(conn, source_id, "app")
    assert stored is not None and stored.snapshot.started_ms is None
