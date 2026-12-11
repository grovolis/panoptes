from pathlib import Path
from typing import Any

from sqlalchemy import URL, event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_engine(database_path: Path, *, read_only: bool = False) -> AsyncEngine:
    if read_only:
        # SQLite's own read-only mode, so that nothing done through this engine can change the file.
        url = URL.create(
            "sqlite+aiosqlite",
            database=f"{database_path.resolve().as_uri()}?mode=ro",
            query={"uri": "true"},
        )
    else:
        url = URL.create("sqlite+aiosqlite", database=str(database_path))
    # A failed statement's text can reach a log, and its values may be a secret or a token.
    engine = create_async_engine(url, hide_parameters=True)

    @event.listens_for(engine.sync_engine, "connect")
    def _configure_connection(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        # WAL lets the API read while the ingest loop writes. SQLite leaves foreign keys off
        # and waits for no one unless told to, and both are per connection. A read-only
        # connection cannot set the journal mode, and finds it in the file anyway.
        if not read_only:
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        # Under WAL, NORMAL syncs at checkpoints rather than at every commit: a crash may lose
        # the last few commits, which the next pass reads again, but never corrupts the file.
        if not read_only:
            cursor.execute("PRAGMA synchronous=NORMAL")
        # Per connection, and the pool may hold several, so the cache stays modest; the map is
        # the operating system's pages, shared and given back under pressure.
        cursor.execute("PRAGMA cache_size=-8000")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.execute(f"PRAGMA mmap_size={128 * 1024 * 1024}")
        cursor.close()

    return engine
