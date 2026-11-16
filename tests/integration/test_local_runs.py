import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import TOKEN as HA_TOKEN
from panoptes.db import schema
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.sources.local import LiveSources, LocalRuns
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


# --- the open sources follow the database --------------------------------------------------------


class Recorded:
    """A source that only records whether it was closed."""

    closed = False

    async def aclose(self) -> None:
        self.closed = True


async def _home_assistant(engine: AsyncEngine, **values: object) -> int:
    async with engine.begin() as conn:
        source_id = await store.add_home_assistant_source(
            conn, BOX, name="Home", url="http://192.0.2.10:8123", token=HA_TOKEN, now_ms=0
        )
        if values:
            await conn.execute(
                sa.update(schema.sources).where(schema.sources.c.id == source_id).values(**values)
            )
    return source_id


@pytest.fixture
async def live(engine: AsyncEngine) -> AsyncIterator[LiveSources]:
    sources = LiveSources(engine, BOX, None)
    await sources.start()
    yield sources
    await sources.close()


async def test_a_change_waits_for_the_pass_that_is_running(
    engine: AsyncEngine, live: LiveSources
) -> None:
    source_id = await _home_assistant(engine)
    old = Recorded()
    live.opened[source_id] = old  # type: ignore[assignment]
    started, release = asyncio.Event(), asyncio.Event()
    seen: list[object] = []

    async def run(_engine: AsyncEngine, sources: Mapping[int, Source]) -> Any:
        started.set()
        await release.wait()
        # What the pass reads stays as it was until it ends.
        seen.append(sources.get(source_id))
        return None

    async def one_pass() -> object:
        return await live.runs(run)(engine, live.opened)

    running = asyncio.create_task(one_pass())
    await started.wait()
    await live.changed(source_id)
    still: object = live.opened[source_id]
    assert still is old and not old.closed
    release.set()
    await running
    assert seen == [old]
    assert old.closed
    assert isinstance(live.opened[source_id], HomeAssistantSource)


async def test_a_change_between_passes_applies_at_once(
    engine: AsyncEngine, live: LiveSources
) -> None:
    source_id = await _home_assistant(engine)
    await live.changed(source_id)
    opened = live.opened[source_id]
    assert isinstance(opened, HomeAssistantSource)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source_id, False)
    await live.changed(source_id)
    assert source_id not in live.opened
    async with engine.begin() as conn:
        await store.remove_source(conn, source_id)
    await live.changed(source_id)
    assert source_id not in live.opened


async def test_the_local_docker_is_never_reopened(engine: AsyncEngine) -> None:
    live = LiveSources(engine, BOX, "unix:///nonexistent/docker.sock")
    await live.start()
    try:
        [(docker_id, docker)] = live.opened.items()
        assert isinstance(docker, DockerSource)
        async with engine.begin() as conn:
            await store.set_source_enabled(conn, docker_id, False)
        await live.changed(docker_id)
        assert live.opened[docker_id] is docker
    finally:
        await live.close()
    assert live.opened == {}


async def test_a_change_that_fails_is_tried_again_by_the_next_pass(
    engine: AsyncEngine,
    live: LiveSources,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source_id = await _home_assistant(engine)

    async def broken(conn: Any, source_id: int) -> None:
        raise RuntimeError(HA_TOKEN)

    monkeypatch.setattr(store, "get_source", broken)
    with caplog.at_level(logging.DEBUG):
        await live.changed(source_id)
    assert source_id not in live.opened
    assert "could not be opened again (RuntimeError)" in caplog.text
    assert HA_TOKEN not in caplog.text
    monkeypatch.undo()

    async def run(_engine: AsyncEngine, sources: Mapping[int, Source]) -> Any:
        return None

    await live.runs(run)(engine, live.opened)
    assert isinstance(live.opened[source_id], HomeAssistantSource)


async def test_nothing_is_opened_before_start_or_after_close(engine: AsyncEngine) -> None:
    live = LiveSources(engine, BOX, None)
    source_id = await _home_assistant(engine)
    await live.changed(source_id)
    assert live.opened == {}
    await live.start()
    assert source_id in live.opened
    await live.close()
    await live.changed(source_id)
    assert live.opened == {}


async def test_close_waits_for_the_pass_that_is_running(engine: AsyncEngine) -> None:
    live = LiveSources(engine, BOX, None)
    await live.start()
    source_id = await _home_assistant(engine)
    started, release = asyncio.Event(), asyncio.Event()

    async def run(_engine: AsyncEngine, sources: Mapping[int, Source]) -> Any:
        started.set()
        await release.wait()
        return None

    async def one_pass() -> object:
        return await live.runs(run)(engine, live.opened)

    running = asyncio.create_task(one_pass())
    await started.wait()
    await live.changed(source_id)
    closing = asyncio.create_task(live.close())
    await asyncio.sleep(0.01)
    assert not closing.done()
    release.set()
    await running
    await closing
    # The change the pass applied as it ended was closed with the rest.
    assert live.opened == {}


class RemovedMidPass:
    """A source whose row is removed once its streams have been listed, as a DELETE made while
    the pass is reading it would."""

    def __init__(self, inner: DockerSource, engine: AsyncEngine, source_id: int) -> None:
        self._inner = inner
        self._engine = engine
        self._source_id = source_id

    async def list_streams(self) -> Any:
        streams = await self._inner.list_streams()
        async with self._engine.begin() as conn:
            await store.remove_source(conn, self._source_id)
        return streams

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


async def test_a_source_removed_during_a_pass_ends_as_a_sentence_in_its_errors(
    engine: AsyncEngine, docker: tuple[FakeDocker, DockerSource]
) -> None:
    fake, source = docker
    fake.add(FakeContainer(id="cd" * 32, name="db"))
    source_id = await _home_assistant(engine)
    removed = RemovedMidPass(source, engine, source_id)
    summary = await LocalRuns(BOX)(engine, {source_id: removed})
    assert summary.errors
    assert all(isinstance(e, str) and e.endswith(".") for e in summary.errors)
    assert not any(HA_TOKEN in e for e in summary.errors)
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.streams))).first() is None
        assert (await conn.execute(sa.select(schema.runs.c.id))).first() is not None


async def test_a_pass_skips_a_source_not_yet_opened(engine: AsyncEngine) -> None:
    live = LiveSources(engine, BOX, None)
    await live.start()
    try:
        # Added after the hub opened its sources, and not yet told of.
        await _home_assistant(engine)
        summary = await live.runs(LocalRuns(BOX))(engine, live.opened)
    finally:
        await live.close()
    assert summary.errors == ()
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.streams))).first() is None
