import itertools
import os
import shutil
import socket
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from argon2 import PasswordHasher
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from hypothesis import settings as hypothesis_settings
from sqlalchemy import NullPool
from sqlalchemy.dialects.sqlite.aiosqlite import AsyncAdapt_aiosqlite_connection
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import KEY, PASSWORD, SECRET, SECRET_KEY, USERNAME, Clock, Owner
from fakes.agent import ADDRESS, ServedAgent
from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeDocker, client_for
from fakes.home_assistant import FakeHomeAssistant
from fakes.notify import FakeSmtp, FakeWebhook
from fakes.openai import FakeOpenAI
from panoptes.api.app import create_app
from panoptes.auth import passwords
from panoptes.auth.codes import code_hash, new_recovery_codes
from panoptes.config import Settings, load_settings
from panoptes.crypto import SecretBox
from panoptes.db.engine import create_engine
from panoptes.db.migrate import upgrade_to_head
from panoptes.sources.docker import DockerSource
from panoptes.store.auth import create_account, mark_setup_completed, replace_recovery_codes


# When a task holding a connection is cancelled, SQLAlchemy closes the connection gracefully in a
# task of its own and also queues aiosqlite's immediate close, after which the worker thread ends.
# If a test's loop then ends while the graceful close is still running, the loop cancels it once
# and aiosqlite's close, in its `finally`, waits on that ended thread for ever. One hub's loop
# never ends that way, so only the tests are affected; here a connection SQLAlchemy is throwing
# away is always closed at once.
async def _close_at_once(_connection: AsyncAdapt_aiosqlite_connection) -> None:
    raise OSError("Closed at once in the tests.")


AsyncAdapt_aiosqlite_connection._terminate_graceful_close = _close_at_once  # type: ignore[method-assign,assignment]

# The generated tests run on every `make test`, so the default is small and the same each time;
# `HYPOTHESIS_PROFILE=deep` searches far wider, at random, when looking for gaps.
hypothesis_settings.register_profile(
    "ci", derandomize=True, max_examples=200, deadline=None, print_blob=True
)
hypothesis_settings.register_profile("deep", max_examples=5000, deadline=None, print_blob=True)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

# The OAuth tests' fixtures, kept apart since only they use them.
pytest_plugins = ["oauth_fixtures"]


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


# A port a test takes by number. The system gives a port just freed to the next socket that asks
# for any, which among several workers is often another worker's, so one found by binding and
# closing can be gone before the test uses it. These come from below the range the system gives
# out, a stretch for each worker, which no other worker is handed.
_PORT_BASE = 20_000
_PORT_STRETCH = 400
_ports = itertools.count()


def _a_port(worker_id: str) -> int:
    worker = 0 if worker_id == "master" else int(worker_id.removeprefix("gw")) % 30
    while True:
        port = _PORT_BASE + _PORT_STRETCH * worker + next(_ports) % _PORT_STRETCH
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                # Something else on this machine has it.
                continue
        return port


@pytest.fixture
def unused_tcp_port(worker_id: str) -> int:
    return _a_port(worker_id)


@pytest.fixture
def unused_tcp_port_factory(worker_id: str) -> Callable[[], int]:
    return lambda: _a_port(worker_id)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # Never the Docker of the machine running the tests.
    return load_settings(
        {
            "PANOPTES_DATA_DIR": str(tmp_path),
            "PANOPTES_DOCKER_HOST": "none",
            "PANOPTES_SECRET_KEY": SECRET_KEY,
        }
    )


@pytest.fixture
def box() -> SecretBox:
    """What the hub seals with under the tests' PANOPTES_SECRET_KEY."""
    return SecretBox(KEY)


@pytest.fixture
def web_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "web"
    (directory / "assets").mkdir(parents=True)
    (directory / "index.html").write_text("<!doctype html><title>Panoptes</title>")
    (directory / "assets" / "app.js").write_text("console.log('panoptes');")
    return directory


@pytest.fixture(scope="session")
def migrated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fresh database at the newest revision, made once: running every migration for each
    test was a large part of the suite's time. A test of the migrations themselves still runs
    them."""
    path = tmp_path_factory.mktemp("migrated") / "panoptes.db"
    upgrade_to_head(path, KEY)
    # A copy of the file alone is the whole database only if nothing was left beside it.
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]
    return path


@pytest.fixture
async def engine(settings: Settings, migrated: Path) -> AsyncIterator[AsyncEngine]:
    shutil.copy(migrated, settings.database_path)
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
def clock() -> Clock:
    # 2027-01-15, an arbitrary fixed point, so that nothing depends on when the tests run.
    return Clock(1_800_000_000_000)


@pytest.fixture
def app(settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    return create_app(settings, engine, box=box, clock=clock)


@pytest.fixture
async def mcp_app(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> AsyncIterator[FastAPI]:
    """The hub's app with its MCP server running and nothing else of its lifespan, so that no
    watcher, notifier or source starts."""
    app = create_app(settings, engine, box=box, clock=clock)
    async with app.state.mcp.lifespan():
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def other_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """A second browser, with cookies of its own."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def account(engine: AsyncEngine, box: SecretBox, clock: Clock) -> Owner:
    """The owner's account, made through the store as the setup wizard would leave it."""
    codes = new_recovery_codes()
    password_hash = await passwords.hash_password(PASSWORD)
    async with engine.begin() as conn:
        await create_account(
            conn,
            box,
            username=USERNAME,
            password_hash=password_hash,
            totp_secret=SECRET,
            # The step that confirmed the secret, well before the clock's own.
            totp_step=clock.now_ms // 30_000 - 10,
            now_ms=clock.now_ms,
        )
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], clock.now_ms)
        await mark_setup_completed(conn, clock.now_ms)
    return Owner(USERNAME, PASSWORD, SECRET, codes, clock)


@pytest.fixture
async def client_with_web(
    settings: Settings, engine: AsyncEngine, box: SecretBox, web_dir: Path, clock: Clock
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings.model_copy(update={"web_dir": web_dir}), engine, box=box, clock=clock)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def running_hub(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    unused_tcp_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[int]:
    """A hub serving on a free local port, in a thread, with PANOPTES_PORT pointing at it."""
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port))
    config = uvicorn.Config(
        create_app(settings, engine, box=box),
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


AGENT_TOKEN = "test-agent-token-not-real"  # noqa: S105  (made up for the tests)


@pytest.fixture
async def served_agent(tmp_path: Path) -> AsyncIterator[ServedAgent]:
    """The real agent's relay over a fake Docker, served over TLS on a free local port."""
    agent = ServedAgent(FakeDocker(api_version="1.47"), tmp_path / "agent", AGENT_TOKEN)
    await agent.start()
    yield agent
    await agent.stop()


@pytest.fixture
def agent_server(served_agent: ServedAgent) -> tuple[FakeDocker, str, int, str, str]:
    """The served agent as a hub sees it: its fake Docker, address, port, certificate and token."""
    agent = served_agent
    return agent.fake, ADDRESS, agent.port, agent.cert_pem, agent.token


@pytest.fixture
async def fake_anthropic() -> AsyncIterator[FakeAnthropic]:
    """A fake Anthropic API on a free local port."""
    fake = FakeAnthropic()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def fake_openai() -> AsyncIterator[FakeOpenAI]:
    """A fake OpenAI-compatible API on a free local port."""
    fake = FakeOpenAI()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def fake_home_assistant() -> AsyncIterator[FakeHomeAssistant]:
    """A fake Home Assistant OS, its REST and WebSocket APIs, on a free local port."""
    fake = FakeHomeAssistant()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def second_home_assistant() -> AsyncIterator[FakeHomeAssistant]:
    """Another fake Home Assistant on a port of its own, for a hub that watches two."""
    fake = FakeHomeAssistant()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
async def fake_webhook() -> AsyncIterator[FakeWebhook]:
    """A webhook on a free local port, for Apprise's json:// and form://."""
    fake = FakeWebhook()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
def fake_smtp() -> Iterator[FakeSmtp]:
    """An SMTP server on a free local port, for Apprise's mailto://."""
    fake = FakeSmtp()
    fake.start()
    yield fake
    fake.stop()
