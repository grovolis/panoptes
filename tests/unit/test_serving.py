"""Serving the hub's port and the public listener from one process, with one lifespan."""

import asyncio
import os
import signal
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from accounts import Clock
from panoptes.api.app import create_app
from panoptes.api.public_app import create_public_app
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.errors import StartupError
from panoptes.preflight import LockHeld, bind_port, take_hub_lock
from panoptes.serving import Listener, run_both, serve_both

PUBLIC = "https://panoptes.example.test"


def is_held(data_dir: Path) -> bool:
    try:
        lock = take_hub_lock(data_dir)
    except LockHeld:
        return True
    os.close(lock)
    return False


def listener(app: object, port: int, *, lifespan: str = "on") -> Listener:
    config = uvicorn.Config(
        app,  # type: ignore[arg-type]
        host="127.0.0.1",
        port=port,
        lifespan=lifespan,  # type: ignore[arg-type]
        log_level="critical",
    )
    return Listener(config)


def small_app(events: list[str], name: str, *, starting: asyncio.Event | None = None) -> Starlette:
    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        events.append(f"{name} started")
        if starting is not None:
            await starting.wait()
        yield
        events.append(f"{name} stopped")

    async def hello(_: object) -> PlainTextResponse:
        return PlainTextResponse(name)

    return Starlette(routes=[Route("/", hello)], lifespan=lifespan)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110  (Uvicorn's flags, which nothing awaits)
            await asyncio.sleep(0.01)


def refused(port: int) -> bool:
    with socket.socket() as probe:
        # A port bound but not listening is refused at once on Linux, and left unanswered on
        # macOS; either way nothing is served.
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) != 0


async def test_both_listeners_serve_one_hub_and_a_signal_stops_both(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    configured = settings.model_copy(update={"public_url": PUBLIC, "public_port": public_port})
    app = create_app(configured, engine, box=box, clock=clock)
    public = create_public_app(app.state, configured)
    hub_server = listener(app, hub_port)
    public_server = listener(public, public_port, lifespan="off")
    seen: dict[str, int] = {}

    async def drive() -> None:
        await until(lambda: hub_server.started and public_server.started)
        async with httpx.AsyncClient() as client:
            for name, url in (
                ("hub health", f"http://127.0.0.1:{hub_port}/api/health"),
                ("public health", f"http://127.0.0.1:{public_port}/api/health"),
                (
                    "hub document",
                    f"http://127.0.0.1:{hub_port}/.well-known/oauth-protected-resource",
                ),
                (
                    "public document",
                    f"http://127.0.0.1:{public_port}/.well-known/oauth-protected-resource",
                ),
            ):
                seen[name] = (await client.get(url)).status_code
        # The watcher started once, by the hub's lifespan alone.
        assert app.state.scheduler is not None
        signal.raise_signal(signal.SIGTERM)

    before = signal.getsignal(signal.SIGTERM)
    driver = asyncio.create_task(drive())
    await serve_both(hub_server, public_server, bind_port("127.0.0.1", public_port, "X"))
    await driver
    assert seen == {
        "hub health": 200,
        "public health": 404,
        "hub document": 404,
        "public document": 200,
    }
    assert refused(hub_port) and refused(public_port)
    assert signal.getsignal(signal.SIGTERM) == before


async def test_the_public_listener_stops_first_and_the_hubs_lifespan_last(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    events: list[str] = []
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()

    class Recorded(Listener):
        async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
            events.append(f"{self.config.port} closing")
            await super().shutdown(sockets)

    hub_server = Recorded(listener(small_app(events, "hub"), hub_port).config)
    public_server = Recorded(
        listener(small_app(events, "public"), public_port, lifespan="off").config
    )

    async def drive() -> None:
        await until(lambda: hub_server.started and public_server.started)
        signal.raise_signal(signal.SIGINT)

    driver = asyncio.create_task(drive())
    await serve_both(hub_server, public_server, bind_port("127.0.0.1", public_port, "X"))
    await driver
    assert events == ["hub started", f"{public_port} closing", f"{hub_port} closing", "hub stopped"]


async def test_nothing_is_served_on_the_public_port_before_the_hub_has_started(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    events: list[str] = []
    starting = asyncio.Event()
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    hub_server = listener(small_app(events, "hub", starting=starting), hub_port)
    public_server = listener(small_app(events, "public"), public_port, lifespan="off")

    async def drive() -> None:
        await until(lambda: events == ["hub started"])
        # Bound, so that no one else takes it, but not yet listening.
        assert refused(public_port)
        starting.set()
        await until(lambda: public_server.started)
        async with httpx.AsyncClient() as client:
            assert (await client.get(f"http://127.0.0.1:{public_port}/")).text == "public"
        public_server.should_exit = True

    driver = asyncio.create_task(drive())
    # The public listener ending on its own ends the hub too.
    await serve_both(hub_server, public_server, bind_port("127.0.0.1", public_port, "X"))
    await driver
    assert events == ["hub started", "hub stopped"]


async def test_a_hub_that_cannot_start_never_opens_the_public_port(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    @asynccontextmanager
    async def broken(_: Starlette) -> AsyncIterator[None]:
        raise RuntimeError("cannot start")
        yield

    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    hub_server = listener(Starlette(lifespan=broken), hub_port)
    public_server = listener(Starlette(), public_port, lifespan="off")
    held = bind_port("127.0.0.1", public_port, "X")
    with pytest.raises(SystemExit) as stopped:
        await serve_both(hub_server, public_server, held)
    assert stopped.value.code == 3
    assert not public_server.started and held.fileno() == -1


async def test_a_public_listener_that_fails_stops_the_hub_in_order(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    events: list[str] = []
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()

    class Broken(Listener):
        async def serve(self, sockets: list[socket.socket] | None = None) -> None:
            raise RuntimeError("the public listener broke")

    hub_server = listener(small_app(events, "hub"), hub_port)
    public_server = Broken(listener(Starlette(), public_port, lifespan="off").config)
    with pytest.raises(SystemExit) as stopped:
        await serve_both(hub_server, public_server, bind_port("127.0.0.1", public_port, "X"))
    assert stopped.value.code == 1
    assert events == ["hub started", "hub stopped"]
    assert refused(hub_port)


async def test_a_signal_while_the_hub_starts_stops_it_and_never_opens_the_public_port(
    unused_tcp_port_factory: Callable[[], int],
) -> None:
    events: list[str] = []
    starting = asyncio.Event()
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    hub_server = listener(small_app(events, "hub", starting=starting), hub_port)
    public_server = listener(small_app(events, "public"), public_port, lifespan="off")

    async def drive() -> None:
        await until(lambda: events == ["hub started"])
        signal.raise_signal(signal.SIGTERM)
        await until(lambda: hub_server.should_exit)
        starting.set()

    driver = asyncio.create_task(drive())
    held = bind_port("127.0.0.1", public_port, "X")
    await serve_both(hub_server, public_server, held)
    await driver
    assert events == ["hub started", "hub stopped"]
    assert not public_server.started and held.fileno() == -1


async def test_a_second_ctrl_c_forces_both(unused_tcp_port_factory: Callable[[], int]) -> None:
    hub_port, public_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    hub_server = listener(small_app([], "hub"), hub_port)
    public_server = listener(small_app([], "public"), public_port, lifespan="off")
    forced: list[bool] = []

    async def drive() -> None:
        await until(lambda: hub_server.started and public_server.started)
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGINT)
        await until(lambda: hub_server.force_exit)
        forced.extend([hub_server.force_exit, public_server.force_exit])

    driver = asyncio.create_task(drive())
    await serve_both(hub_server, public_server, bind_port("127.0.0.1", public_port, "X"))
    await driver
    assert forced == [True, True]


def listening(port: int) -> socket.socket:
    """The port taken as another server takes it. Listening, since Linux lets two sockets that
    reuse addresses bind one port while neither listens."""
    taken = bind_port("127.0.0.1", port, "X")
    taken.listen()
    return taken


def test_a_taken_public_port_is_refused_naming_its_setting(
    unused_tcp_port: int,
) -> None:
    with listening(unused_tcp_port), pytest.raises(StartupError) as error:
        bind_port("127.0.0.1", unused_tcp_port, "PANOPTES_PUBLIC_PORT")
    assert str(error.value) == (
        f"Port {unused_tcp_port} is already in use. Set PANOPTES_PUBLIC_PORT to a free port."
    )


@pytest.fixture
def hub_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unused_tcp_port_factory: Callable[[], int]
) -> tuple[Path, int]:
    public_port = unused_tcp_port_factory()
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PANOPTES_HOST", "127.0.0.1")
    monkeypatch.setenv("PANOPTES_PORT", str(unused_tcp_port_factory()))
    monkeypatch.setenv("PANOPTES_PUBLIC_PORT", str(public_port))
    monkeypatch.setenv("PANOPTES_PUBLIC_URL", PUBLIC)
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    return tmp_path, public_port


def test_the_hub_serves_the_public_listener_beside_its_own_when_its_port_is_set(
    hub_env: tuple[Path, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, public_port = hub_env
    seen: dict[str, object] = {}

    def run_both(app: Any, public: Any, settings: Settings, held: socket.socket) -> None:
        seen.update(
            shared=public.state is app.state,
            port=held.getsockname()[1],
            locked=is_held(data_dir),
            single=False,
        )
        seen["held"] = held

    monkeypatch.setattr("panoptes.serving.run_both", run_both)
    monkeypatch.setattr("uvicorn.run", lambda app, **options: seen.update(single=True))
    assert main(["hub"]) == 0
    held = seen.pop("held")
    assert seen == {"shared": True, "port": public_port, "locked": True, "single": False}
    assert isinstance(held, socket.socket) and held.fileno() == -1
    assert not is_held(data_dir)


def test_a_taken_public_port_stops_the_hub_before_it_touches_the_database(
    hub_env: tuple[Path, int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir, public_port = hub_env
    monkeypatch.setattr("panoptes.serving.run_both", lambda *args: None)
    with listening(public_port):
        assert main(["hub"]) == 1
    assert "Set PANOPTES_PUBLIC_PORT to a free port." in capsys.readouterr().err
    assert not (data_dir / "panoptes.db").exists()
    assert not is_held(data_dir)


def test_run_both_serves_through_uvicorn_with_the_lifespan_on_the_hub_alone(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, unused_tcp_port: int
) -> None:
    configs: list[uvicorn.Config] = []

    async def serve(hub: Listener, public: Listener, held: socket.socket) -> None:
        configs.extend([hub.config, public.config])
        held.close()

    monkeypatch.setattr("panoptes.serving.serve_both", serve)
    configured = settings.model_copy(update={"public_port": unused_tcp_port})
    hub_app, public_app = Starlette(), Starlette()
    run_both(hub_app, public_app, configured, bind_port("127.0.0.1", unused_tcp_port, "X"))
    hub_config, public_config = configs
    assert (hub_config.app, hub_config.port, hub_config.lifespan) == (hub_app, 7266, "auto")
    assert (public_config.app, public_config.port, public_config.lifespan) == (
        public_app,
        unused_tcp_port,
        "off",
    )
    for config in configs:
        assert config.proxy_headers is False
    # A connection the public listener cannot finish never holds the hub's own shutdown for long.
    assert public_config.timeout_graceful_shutdown == 10
    assert hub_config.timeout_graceful_shutdown is None


def test_the_public_port_binds_as_the_hubs_own_does(unused_tcp_port: int) -> None:
    with bind_port("127.0.0.1", unused_tcp_port, "X") as held:
        assert held.family == socket.AF_INET
        assert held.getsockname() == ("127.0.0.1", unused_tcp_port)
    with bind_port("::1", unused_tcp_port, "X") as held:
        assert held.family == socket.AF_INET6
        assert held.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 1
