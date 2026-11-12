from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.sources.docker import DockerSource
from panoptes.sources.local import LocalRuns
from panoptes.store import pipeline as store


@pytest.fixture
async def docker() -> AsyncIterator[tuple[FakeDocker, DockerSource]]:
    fake = FakeDocker(host_name="dockerhost")
    fake.add(FakeContainer(id="ab" * 32, name="app"))
    source = DockerSource(client_for(fake))
    yield fake, source
    await source.aclose()


async def _source(engine: AsyncEngine) -> tuple[int, str]:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, None, 0, 0)
    async with engine.connect() as conn:
        name = (
            await conn.execute(
                sa.select(schema.sources.c.name).where(schema.sources.c.id == source_id)
            )
        ).scalar_one()
    return source_id, name


async def test_the_first_pass_that_lists_containers_names_the_source(
    engine: AsyncEngine, docker: tuple[FakeDocker, DockerSource]
) -> None:
    fake, source = docker
    source_id, _ = await _source(engine)
    runs = LocalRuns(BOX)
    s = await runs(engine, {source_id: source})
    assert s.errors == () and (await _source(engine))[1] == "dockerhost"
    # Named once since the hub started: later passes do not ask again.
    fake.requests.clear()
    fake.host_name = "renamed"
    await runs(engine, {source_id: source})
    assert ("GET", "/info") not in fake.requests and (await _source(engine))[1] == "dockerhost"


async def test_no_name_is_asked_for_while_docker_cannot_be_reached(
    engine: AsyncEngine, docker: tuple[FakeDocker, DockerSource]
) -> None:
    fake, source = docker
    source_id, _ = await _source(engine)
    fake.transport_failure = "refuse"
    runs = LocalRuns(BOX)
    s = await runs(engine, {source_id: source})
    assert len(s.errors) == 1 and ("GET", "/info") not in fake.requests
    assert (await _source(engine))[1] == "local"
    fake.transport_failure = None
    await runs(engine, {source_id: source})
    assert (await _source(engine))[1] == "dockerhost"


async def test_a_name_that_cannot_be_stored_is_one_of_the_passes_errors(
    engine: AsyncEngine, docker: tuple[FakeDocker, DockerSource], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, source = docker
    source_id, _ = await _source(engine)

    async def fails(*args: object) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "rename_source", fails)
    s = await LocalRuns(BOX)(engine, {source_id: source})
    [error] = s.errors
    assert "RuntimeError" in error and "locked" not in error
    assert s.run_id is not None and s.events_read == 0
