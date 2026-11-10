from pathlib import Path

from httpx import AsyncClient


async def test_serves_index_and_assets(client_with_web: AsyncClient) -> None:
    assert "<title>Panoptes</title>" in (await client_with_web.get("/")).text
    assert (await client_with_web.get("/assets/app.js")).status_code == 200


async def test_spa_fallback_for_client_routes(client_with_web: AsyncClient) -> None:
    r = await client_with_web.get("/issues/42")
    assert r.status_code == 200 and "<title>Panoptes</title>" in r.text


async def test_runs_without_web_dir(client: AsyncClient) -> None:
    assert (await client.get("/")).status_code == 404


async def test_paths_outside_web_dir_fall_back_to_index(
    client_with_web: AsyncClient, web_dir: Path
) -> None:
    (web_dir.parent / "secret.txt").write_text("not for the web")
    for path in ("/..%2fsecret.txt", "/%2e%2e/secret.txt", "/%00"):
        r = await client_with_web.get(path)
        assert r.status_code == 200 and "<title>Panoptes</title>" in r.text
