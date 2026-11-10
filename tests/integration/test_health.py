import sqlite3
from typing import Any

from httpx import AsyncClient
from sqlalchemy import NullPool
from sqlalchemy.ext.asyncio import AsyncEngine

import panoptes


def break_database(engine: AsyncEngine) -> None:
    """Make every new connection fail the way an unopenable database file does."""

    def unopenable() -> Any:
        return sqlite3.connect("/nonexistent/panoptes.db")

    engine.sync_engine.pool = NullPool(unopenable)


async def test_health_ok(client: AsyncClient) -> None:
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "version": panoptes.__version__,
        "checks": {"database": "ok"},
    }


async def test_health_degraded_when_database_unavailable(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    await engine.dispose()
    break_database(engine)
    r = await client.get("/api/health")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded" and r.json()["checks"] == {"database": "error"}


async def test_unknown_api_path_is_json_404(client_with_web: AsyncClient) -> None:
    r = await client_with_web.get("/api/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
