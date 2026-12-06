"""Serving the hub's port and the public listener from one process and one event loop.

The hub's server runs the lifespan, and with it the watcher, the notifier and the MCP server; the
public listener's runs none, and opens its port only once the hub has started, so that nothing is
served before the grants epoch is checked. A signal stops the public listener first and the hub
after it, so that the hub's lifespan never closes the database under a request still answering
on the public port. Either server ending ends the other.
"""

import asyncio
import contextlib
import logging
import signal
import socket
import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import uvicorn

from panoptes.errors import log_unexpected

if TYPE_CHECKING:
    from panoptes.config import Settings

logger = logging.getLogger(__name__)

_SIGNALS = (signal.SIGINT, signal.SIGTERM)


class Listener(uvicorn.Server):
    """A server whose signals `serve_both` handles, so that one signal stops both in order.

    Each `uvicorn.Server` otherwise takes the process's signal handlers for itself, and the
    second to start would leave the first deaf to them."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _serving(server: Listener, sockets: list[socket.socket] | None = None) -> int:
    """Serve until stopped, and the exit status Uvicorn would give: 0, or what it exits with when
    it cannot start or 1 when it fails, returned here so that the other server can still stop in
    order."""
    try:
        await server.serve(sockets=sockets)
    except SystemExit as stopped:
        return stopped.code if isinstance(stopped.code, int) else 1
    except Exception as error:
        # Caught so that the other server still stops in order, closing the database last.
        log_unexpected(logger, f"the server on port {server.config.port}", error)
        return 1
    return 0


async def serve_both(hub: Listener, public: Listener, public_socket: socket.socket) -> None:
    loop = asyncio.get_running_loop()
    public_task: asyncio.Task[int] | None = None

    def stop(signum: int) -> None:
        # A second Ctrl-C forces both, as Uvicorn's own handling does for one server.
        if signum == signal.SIGINT and (hub.should_exit or public.should_exit):
            hub.force_exit = public.force_exit = True
        if public_task is None:
            hub.should_exit = True
        else:
            public.should_exit = True

    handled = threading.current_thread() is threading.main_thread()
    if handled:
        for signum in _SIGNALS:
            loop.add_signal_handler(signum, stop, signum)
    try:
        hub_task = asyncio.create_task(_serving(hub))
        # Uvicorn says it has started only through this flag.
        while not hub.started and not hub_task.done():  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        if hub.started and not hub.should_exit:
            public_task = asyncio.create_task(_serving(public, [public_socket]))
            await asyncio.wait({hub_task, public_task}, return_when=asyncio.FIRST_COMPLETED)
            public.should_exit = True
            public_status = await public_task
        else:
            public_status = 0
        hub.should_exit = True
        status = await hub_task or public_status
    finally:
        public_socket.close()
        if handled:
            for signum in _SIGNALS:
                loop.remove_signal_handler(signum)
    if status:
        raise SystemExit(status)


def run_both(
    hub_app: Any, public_app: Any, settings: Settings, public_socket: socket.socket
) -> None:
    """Serve both apps until a signal, as `uvicorn.run` serves one."""
    from panoptes.commands import public_server_options, server_options

    hub = Listener(uvicorn.Config(hub_app, **server_options(settings)))
    public = Listener(uvicorn.Config(public_app, **public_server_options(settings)))
    logger.info(
        "The public listener opens on port %d once the hub has started.", settings.public_port
    )
    asyncio.run(serve_both(hub, public, public_socket), loop_factory=hub.config.get_loop_factory())
