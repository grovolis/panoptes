from dataclasses import replace

from sqlalchemy import text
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
        source_id = await store.ensure_local_source(conn, "local", T0)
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


async def test_saving_a_known_stream_again_takes_no_new_id(engine: AsyncEngine) -> None:
    # An upsert takes a value of the table's sequence even when it updates, so a hub that saved
    # every stream on every pass ran its ids up by the hundred thousand.
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "local", T0)
        info = _info(5)
        _, snapshot = docker_observations(None, info, now_ms=T0, settings=PipelineSettings())
        first = await store.save_stream(conn, source_id, info, snapshot, T0)
        for n in range(1, 6):
            again = await store.save_stream(conn, source_id, info, snapshot, T0 + n)
            assert again == first
        other = await store.save_stream(conn, source_id, replace(info, key="db"), snapshot, T0)
        sequence = (
            await conn.execute(text("SELECT seq FROM sqlite_sequence WHERE name = 'streams'"))
        ).scalar_one()
    assert other == first + 1
    assert sequence == other
