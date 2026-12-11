"""Where a signed-in read's time went, in `Server-Timing`, so that the owner's own browser can tell
a slow database from slow work in the hub."""

import contextvars
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass
class _Spent:
    db_s: float = 0.0
    queries: int = 0


_spent: contextvars.ContextVar[_Spent | None] = contextvars.ContextVar("spent", default=None)
_STARTED = "panoptes_timing_started"


def _before(conn: Any, *_args: Any) -> None:
    if _spent.get() is not None:
        conn.info.setdefault(_STARTED, []).append(time.perf_counter())


def _after(conn: Any, *_args: Any) -> None:
    spent = _spent.get()
    started = conn.info.get(_STARTED)
    if spent is None or not started:
        return
    spent.db_s += time.perf_counter() - started.pop()
    spent.queries += 1


def watch_engine(engine: AsyncEngine) -> None:
    """Count each statement's time against the request it runs for; idempotent."""
    target = engine.sync_engine
    if not event.contains(target, "before_cursor_execute", _before):
        event.listen(target, "before_cursor_execute", _before)
        event.listen(target, "after_cursor_execute", _after)


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:.1f}"


class ServerTiming:
    """Added inside the guard's reach: it tells only an answer to a request the guard found a
    session for, so that no one signed out learns how long a check of theirs took."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        spent = _Spent()
        token = _spent.set(spent)
        began = time.perf_counter()

        async def timed(message: Message) -> None:
            if message["type"] == "http.response.start" and _signed_in(scope):
                total = time.perf_counter() - began
                noun = "query" if spent.queries == 1 else "queries"
                value = (
                    f'db;dur={_ms(spent.db_s)};desc="{spent.queries} {noun}", '
                    f"app;dur={_ms(max(total - spent.db_s, 0.0))}, total;dur={_ms(total)}"
                )
                headers = [*message.get("headers", []), (b"server-timing", value.encode())]
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, timed)
        finally:
            _spent.reset(token)


def _signed_in(scope: Scope) -> bool:
    state = scope.get("state")
    return isinstance(state, dict) and state.get("session") is not None
