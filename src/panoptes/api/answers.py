"""Answering an unchanged read from memory.

The hub is one event loop, and most of a read's time is its own work building the answer, so a
page's reads queue behind each other. The data changes only when a pass, the night or the owner
writes, so between writes most reads would rebuild the answer they gave a moment ago.

A read is remembered only if its route says so with `remembered`, under a key of its path, its
query, the database's `data_version`, a bucket of the hub's clock and whatever else the route
names that lives outside the database. `data_version` moves whenever any other connection
commits, in this process or another, so that no write needs to say it wrote. An answer is
therefore never older than the last write, nor than its route's bucket.

What is kept is the body and status a route built, never a header: those the middleware adds
(`Server-Timing`, `no-store`, the framing headers) are added again to each answer as it leaves.
Only answers to signed-in reads on the hub's own port are kept; the public listener and `/mcp`
never reach a remembered route, and nothing kept depends on whose session asked.
"""

import asyncio
import functools
import json
import sqlite3
import threading
import weakref
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.datastructures import State

from panoptes.api.guard import LISTENER_KEY

MAX_ENTRIES = 128
MAX_BYTES = 16 * 1024 * 1024

Key = tuple[Hashable, ...]


@dataclass(frozen=True)
class Kept:
    status: int
    body: bytes
    media_type: str | None
    # Whether the body is an object telling the hub's clock in `now_ms`, which the page sets its
    # own clock by and which is told afresh each time the answer is given.
    clocked: bool = False


def _clocked(body: bytes) -> bool:
    if b'"now_ms"' not in body:
        return False
    try:
        decoded = json.loads(body)
    except ValueError:
        return False
    return isinstance(decoded, dict) and isinstance(decoded.get("now_ms"), int)


def _told_now(body: bytes, now_ms: int) -> bytes:
    decoded = json.loads(body)
    decoded["now_ms"] = now_ms
    # As Starlette's JSONResponse renders, so that the answer reads as one built now would.
    return json.dumps(decoded, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class Rule:
    # None when the answer reads no clock, so that only a write ends it.
    bucket_s: int | None
    varies: Callable[[State], Hashable] | None


def database_of(engine: AsyncEngine) -> Path | None:
    """The file the engine writes, or None for one this module cannot watch from beside it."""
    name = engine.url.database
    if not name or name == ":memory:" or name.startswith("file:"):
        return None
    return Path(name)


class Versions:
    """`PRAGMA data_version` on a connection of its own, used for nothing else, since the number
    moves only for commits made by other connections."""

    def __init__(self, database: Path | None) -> None:
        self._database = database
        self._conn: sqlite3.Connection | None = None
        # Read on the event loop's thread, but a test or a command may share the object.
        self._lock = threading.Lock()

    def current(self) -> int | None:
        """The number now, or None when it cannot be read, and nothing is remembered."""
        if self._database is None:
            return None
        with self._lock:
            try:
                if self._conn is None:
                    self._conn = sqlite3.connect(
                        f"{self._database.resolve().as_uri()}?mode=ro",
                        uri=True,
                        check_same_thread=False,
                        # No transaction of its own, so that it never holds a snapshot the
                        # checkpoint would wait for.
                        isolation_level=None,
                    )
                    # An app made without its lifespan, as in the tests and the screenshots, is
                    # never closed, and its connection goes with it.
                    weakref.finalize(self, self._conn.close)
                # All rows, so that the statement is finished and its read lock let go.
                rows = self._conn.execute("PRAGMA data_version").fetchall()
            except sqlite3.Error:
                self._close()
                return None
        version: int = rows[0][0]
        return version

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class Answers:
    """The remembered answers, at most `MAX_ENTRIES` of them and `MAX_BYTES` in all, the least
    recently read let go first."""

    def __init__(
        self, database: Path | None, *, entries: int = MAX_ENTRIES, size: int = MAX_BYTES
    ) -> None:
        self.versions = Versions(database)
        self._entries = entries
        self._size = size
        self._kept: OrderedDict[Key, Kept] = OrderedDict()
        self._bytes = 0
        self._flights: dict[Key, asyncio.Future[Kept]] = {}
        # How many answers were built rather than found, for the tests.
        self.built = 0

    def __len__(self) -> int:
        return len(self._kept)

    @property
    def bytes(self) -> int:
        return self._bytes

    async def answer(self, key: Key, build: Callable[[], Awaitable[Kept]]) -> Kept:
        found = self._kept.get(key)
        if found is not None:
            self._kept.move_to_end(key)
            return found
        flight = self._flights.get(key)
        if flight is None:
            flight = asyncio.ensure_future(self._fly(key, build))
            self._flights[key] = flight
        # Shielded, so that a reader who leaves does not cancel the answer the others wait for.
        return await asyncio.shield(flight)

    async def _fly(self, key: Key, build: Callable[[], Awaitable[Kept]]) -> Kept:
        try:
            self.built += 1
            kept = await build()
            if kept.status == 200:
                self._keep(key, kept)
            return kept
        finally:
            self._flights.pop(key, None)

    def _keep(self, key: Key, kept: Kept) -> None:
        if len(kept.body) > self._size:
            return
        self._kept[key] = kept
        self._bytes += len(kept.body)
        while len(self._kept) > self._entries or self._bytes > self._size:
            _, dropped = self._kept.popitem(last=False)
            self._bytes -= len(dropped.body)

    def clear(self) -> None:
        self._kept.clear()
        self._bytes = 0

    def close(self) -> None:
        self.clear()
        self.versions.close()


def schedule(state: State) -> Hashable:
    """What the schedule holds in memory that an answer counts the next pass from."""
    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:
        return None
    return (scheduler.next_pass_ms, scheduler.interval_seconds)


Handler = Callable[[Request], Awaitable[Response]]


def remembered(
    bucket_s: int | None, *, varies: Callable[[State], Hashable] | None = None
) -> Callable[[Handler], Handler]:
    """Remember a GET route's answer until the next write, and for at most `bucket_s` of the
    hub's clock when it reads the clock at all. `varies` names what else, outside the database,
    the answer reads."""
    rule = Rule(bucket_s, varies)

    def wrap(handler: Handler) -> Handler:
        @functools.wraps(handler)
        async def answer(request: Request) -> Response:
            state = request.app.state
            answers: Answers | None = getattr(state, "answers", None)
            key = _key(request, answers, rule) if answers is not None else None
            if answers is None or key is None:
                return await handler(request)

            async def build() -> Kept:
                built = await handler(request)
                body = bytes(built.body)
                return Kept(built.status_code, body, built.media_type, _clocked(body))

            kept = await answers.answer(key, build)
            body = _told_now(kept.body, state.clock()) if kept.clocked else kept.body
            # A new response each time, since the middleware adds its headers to the one it is
            # given.
            return Response(body, status_code=kept.status, media_type=kept.media_type)

        setattr(answer, "remembered", rule)  # noqa: B010
        return answer

    return wrap


def rule_of(endpoint: Any) -> Rule | None:
    found = getattr(endpoint, "remembered", None)
    return found if isinstance(found, Rule) else None


def _key(request: Request, answers: Answers, rule: Rule) -> Key | None:
    if request.method != "GET" or request.scope.get(LISTENER_KEY) != "lan":
        return None
    # Read before the answer is built, so that a write during it leaves the answer under a
    # number no later read asks for.
    version = answers.versions.current()
    if version is None:
        return None
    state = request.app.state
    bucket = None if rule.bucket_s is None else state.clock() // (rule.bucket_s * 1000)
    varies = None if rule.varies is None else rule.varies(state)
    query = tuple(sorted(request.query_params.multi_items()))
    return (request.url.path, query, version, bucket, varies)
