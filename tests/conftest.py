import os
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from argon2 import PasswordHasher
from httpx import ASGITransport, AsyncClient
from sqlalchemy import NullPool
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.docker import FakeDocker, client_for
from panoptes.api.app import create_app
from panoptes.auth import passwords
from panoptes.config import Settings, load_settings
from panoptes.db.engine import create_engine
from panoptes.db.migrate import upgrade_to_head
from panoptes.sources.docker import DockerSource


@pytest.fixture(autouse=True)
def _restore_umask() -> Iterator[None]:
    # The commands make the process's files private; a test that runs one must not change the
    # files every later test creates.
    previous = os.umask(0o022)
    os.umask(previous)
    yield
    os.umask(previous)


@pytest.fixture(autouse=True)
def _cheap_password_hasher(monkeypatch: pytest.MonkeyPatch) -> None:
    # Production parameters take about 100 ms and 64 MiB a hash; the tests only need the shape.
    monkeypatch.setattr(
        passwords, "HASHER", PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Never the Docker of the machine running the tests.
    return load_settings({"PANOPTES_DATA_DIR": str(tmp_path), "PANOPTES_DOCKER_HOST": "none"})


@pytest.fixture
def web_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "web"
    (directory / "assets").mkdir(parents=True)
    (directory / "index.html").write_text("<!doctype html><title>Panoptes</title>")
    (directory / "assets" / "app.js").write_text("console.log('panoptes');")
    return directory


@pytest.fixture
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    upgrade_to_head(settings.database_path)
    engine = create_engine(settings.database_path)
    yield engine
    await engine.dispose()


@pytest.fixture
def break_database(engine: AsyncEngine) -> Callable[[], None]:
    """Make every new connection the engine opens fail the way an unopenable database file does."""

    def unopenable() -> Any:
        return sqlite3.connect("/nonexistent/panoptes.db")

    def break_() -> None:
        engine.sync_engine.pool = NullPool(unopenable)

    return break_


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    app = create_app(settings, engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def client_with_web(
    settings: Settings, engine: AsyncEngine, web_dir: Path
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings.model_copy(update={"web_dir": web_dir}), engine)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def running_hub(
    settings: Settings,
    engine: AsyncEngine,
    unused_tcp_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[int]:
    """A hub serving on a free local port, in a thread, with PANOPTES_PORT pointing at it."""
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    config = uvicorn.Config(
        create_app(settings, engine),
        host="127.0.0.1",
        port=unused_tcp_port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "the hub did not start"
        time.sleep(0.01)
    yield unused_tcp_port
    server.should_exit = True
    thread.join(timeout=10)
    assert not thread.is_alive()


@pytest.fixture
async def docker() -> AsyncIterator[tuple[FakeDocker, DockerSource]]:
    """A fake Docker Engine API, and a Docker source that reads it."""
    fake = FakeDocker()
    source = DockerSource(client_for(fake))
    yield fake, source
    await source.aclose()
