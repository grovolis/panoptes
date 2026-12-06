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
from panoptes.pipeline.runner import SOURCE_REMOVED
from panoptes.sources import local
from panoptes.sources.agent_client import revoke
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.sources.local import (
    AGENT_UNREADABLE,
    LiveSources,
    LocalRuns,
    close_sources,
    open_sources,
)
from panoptes.store import pipeline as store
from panoptes.store.secrets import delete_secret, put_secret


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
    # Named once since the hub started: later passes ask `/info` only for the host's facts.
    fake.requests.clear()
    fake.host_name = "renamed"
    await runs(engine, {source_id: source})
    assert fake.requests.count(("GET", "/info")) == 1
    assert (await _source(engine))[1] == "dockerhost"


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

    async def run(
        _engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
    ) -> Any:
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
        await store.set_source_enabled(conn, source_id, False, 0)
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
            await store.set_source_enabled(conn, docker_id, False, 0)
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

    async def run(
        _engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
    ) -> Any:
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

    async def run(
        _engine: AsyncEngine, sources: Mapping[int, Source], *, requested: bool = False
    ) -> Any:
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


# --- Docker hosts paired with an agent -----------------------------------------------------------

AgentServer = tuple[FakeDocker, str, int, str, str]


async def _host(engine: AsyncEngine, agent: AgentServer, name: str = "media-box") -> int:
    _, address, port, cert_pem, token = agent
    async with engine.begin() as conn:
        source_id, _ = await store.add_pending_host(conn, BOX, name, port, 0)
        # The served agent was started with a token of its own.
        await put_secret(conn, BOX, store.agent_token_name(source_id), token, 0)
        await store.pin_host(conn, source_id, address, cert_pem, 0, 0)
    return source_id


async def _names(engine: AsyncEngine) -> dict[int, str]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.sources.c.id, schema.sources.c.name))
        return {row.id: row.name for row in rows}


async def test_host_opened_and_named_as_typed(
    engine: AsyncEngine, agent_server: AgentServer
) -> None:
    fake = agent_server[0]
    fake.host_name = "dockerhost"
    fake.add(FakeContainer(id="ef" * 32, name="web"))
    source_id = await _host(engine, agent_server)
    async with engine.begin() as conn:
        pending_id, _ = await store.add_pending_host(conn, BOX, "web-01", 7267, 0)
    opened = await open_sources(engine, BOX, None)
    try:
        assert set(opened) == {source_id}
        assert isinstance(opened[source_id], DockerSource)
        summary = await LocalRuns(BOX)(engine, opened)
    finally:
        await close_sources(opened)
    assert summary.errors == ()
    async with engine.connect() as conn:
        streams = (await conn.execute(sa.select(schema.streams))).all()
    assert [(s.source_id, s.name) for s in streams] == [(source_id, "web")]
    # Only the local source takes Docker's name for its host.
    assert (await _names(engine))[source_id] == "media-box"
    # Asked for the host's facts only, never for its name.
    assert fake.requests.count(("GET", "/info")) == 1
    assert (await _names(engine))[pending_id] == "web-01"


async def test_a_host_that_cannot_be_opened_is_unreachable_with_a_sentence(
    engine: AsyncEngine, agent_server: AgentServer, caplog: pytest.LogCaptureFixture
) -> None:
    source_id = await _host(engine, agent_server)
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.sources)
            .where(schema.sources.c.id == source_id)
            .values(config={"address": "192.0.2.20", "port": 7267, "cert": "not a certificate"})
        )
    with caplog.at_level(logging.DEBUG):
        opened = await open_sources(engine, BOX, None)
    summary = await LocalRuns(BOX)(engine, opened)
    assert summary.errors == (f"media-box: {AGENT_UNREADABLE}",)
    # The type is logged, so that a fault is not hidden behind the sentence, and never the text.
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "could not be opened (SSLError)" in record.getMessage()
    assert "not a certificate" not in caplog.text
    async with engine.begin() as conn:
        await store.pin_host(conn, source_id, agent_server[1], agent_server[3], 0, 0)
        await delete_secret(conn, store.agent_token_name(source_id))
    opened = await open_sources(engine, BOX, None)
    summary = await LocalRuns(BOX)(engine, opened)
    assert summary.errors == (f"media-box: {AGENT_UNREADABLE}",)


class RevokedMidPass:
    """The host's source, removed and its change told to the live sources while the pass reads
    it, as revoking it from Settings would: before its streams are listed or after, and with
    the agent told to refuse the token first or not."""

    def __init__(
        self,
        inner: Source,
        engine: AsyncEngine,
        live: LiveSources,
        source_id: int,
        agent: AgentServer | None,
        *,
        before_listing: bool,
    ) -> None:
        self._inner = inner
        self._engine = engine
        self._live = live
        self._source_id = source_id
        self._agent = agent
        self._before_listing = before_listing
        self.closed = False

    async def _revoke(self) -> None:
        if self._agent is not None:
            _, address, port, cert_pem, token = self._agent
            assert await revoke(address, port, cert_pem, token)
        async with self._engine.begin() as conn:
            await store.remove_source(conn, self._source_id)
        await self._live.changed(self._source_id)

    async def list_streams(self) -> Any:
        if self._before_listing:
            await self._revoke()
        streams = await self._inner.list_streams()
        if not self._before_listing:
            await self._revoke()
        return streams

    async def aclose(self) -> None:
        self.closed = True
        await self._inner.aclose()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


@pytest.mark.parametrize(
    ("agent_told", "before_listing"), [(False, False), (True, False), (True, True)]
)
async def test_host_revoked_during_a_pass(
    engine: AsyncEngine,
    agent_server: AgentServer,
    caplog: pytest.LogCaptureFixture,
    agent_told: bool,
    before_listing: bool,
) -> None:
    fake, *_ = agent_server
    for n, name in enumerate(("web", "db", "cache")):
        fake.add(FakeContainer(id=f"{n:02x}" * 32, name=name))
    source_id = await _host(engine, agent_server)
    live = LiveSources(engine, BOX, None)
    await live.start()
    try:
        revoked = RevokedMidPass(
            live.opened[source_id],
            engine,
            live,
            source_id,
            agent_server if agent_told else None,
            before_listing=before_listing,
        )
        live.opened[source_id] = revoked
        with caplog.at_level(logging.DEBUG):
            summary = await live.runs(LocalRuns(BOX))(engine, live.opened)
        assert revoked.closed and source_id not in live.opened
        assert summary.errors == (f"media-box: {SOURCE_REMOVED}",)
        # The agent's own log says it refused the token; the hub's says nothing of a fault.
        hub = [r for r in caplog.records if not r.name.startswith("panoptes.agent")]
        assert [r.getMessage() for r in hub if r.levelno >= logging.WARNING] == []
        assert not any(".py:" in r.getMessage() or r.exc_info for r in hub)
        async with engine.connect() as conn:
            assert (await conn.execute(sa.select(schema.streams))).first() is None
            assert (await conn.execute(sa.select(schema.issues))).first() is None
            assert (await conn.execute(sa.select(schema.runs.c.id))).first() is not None
        fake.requests.clear()
        await live.runs(LocalRuns(BOX))(engine, live.opened)
        assert source_id not in live.opened and fake.requests == []
    finally:
        await live.close()


async def test_a_host_is_opened_once_paired_and_never_while_pending(
    engine: AsyncEngine, live: LiveSources, agent_server: AgentServer
) -> None:
    _, address, port, cert_pem, token = agent_server
    async with engine.begin() as conn:
        source_id, _ = await store.add_pending_host(conn, BOX, "media-box", port, 0)
        await put_secret(conn, BOX, store.agent_token_name(source_id), token, 0)
        # Turned on by hand while still pending, it is still not opened.
        await store.set_source_enabled(conn, source_id, True, 0)
    await live.changed(source_id)
    assert source_id not in live.opened
    async with engine.begin() as conn:
        await store.pin_host(conn, source_id, address, cert_pem, 0, 0)
    await live.changed(source_id)
    opened = live.opened[source_id]
    assert isinstance(opened, DockerSource) and opened.remote


async def test_a_pass_asked_for_is_told_so_through_to_run_once(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[bool] = []

    async def run_once(*args: Any, requested: bool = False, **kwargs: Any) -> Any:
        told.append(requested)

    monkeypatch.setattr(local, "run_once", run_once)
    live = LiveSources(engine, BOX, None)
    await live.start()
    try:
        passes = live.runs(LocalRuns(BOX))
        await passes(engine, live.opened)
        await passes(engine, live.opened, requested=True)
    finally:
        await live.close()
    assert told == [False, True]
