from collections.abc import Callable

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

import panoptes


async def test_health_ok(client: AsyncClient) -> None:
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "version": panoptes.__version__,
        "checks": {"database": "ok"},
    }


async def test_health_degraded_when_database_unavailable(
    client: AsyncClient, engine: AsyncEngine, break_database: Callable[[], None]
) -> None:
    await engine.dispose()
    break_database()
    r = await client.get("/api/health")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded" and r.json()["checks"] == {"database": "error"}


async def test_unknown_api_path_is_json_404(client_with_web: AsyncClient) -> None:
    r = await client_with_web.get("/api/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
