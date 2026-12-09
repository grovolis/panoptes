from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from panoptes.api.static import mount_public_web, mount_web
from panoptes.errors import StartupError
from raw_asgi import raw_get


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
    for path in ("/..%2fsecret.txt", "/%2e%2e/secret.txt"):
        r = await client_with_web.get(path)
        assert r.status_code == 200 and "<title>Panoptes</title>" in r.text
    # A control character in a path is no path of the hub's: refused before any route.
    for path in ("/%00", "/issues/%0A", "/%7F"):
        assert (await client_with_web.get(path)).status_code == 404, path


async def test_the_public_web_alone_judges_the_file_it_resolves_to(web_dir: Path) -> None:
    # Without the guard in front, as a second line: what is served is decided by the file a
    # path resolves to, never by how the path begins.
    (web_dir / "secret.txt").write_text("not for the public listener")
    (web_dir / "favicon.svg").write_text("<svg/>")
    app = FastAPI()
    mount_public_web(app, web_dir)
    for raw in (
        "/assets/%2e%2e/secret.txt",
        "/assets/..%2fsecret.txt",
        "/fonts/%2e%2e/index.html",
        "/assets/.%2e/secret.txt",
        "/assets%2f..%2fsecret.txt",
    ):
        status, body = await raw_get(app, raw)
        assert status == 404, raw
        assert b"not for the public listener" not in body and b"<title>" not in body, raw
    # Resolving into a listed file is that file, as asked for directly.
    assert await raw_get(app, "/assets/%2e%2e/favicon.svg") == (200, b"<svg/>")
    assert await raw_get(app, "/assets/app.js") == (200, b"console.log('panoptes');")


def test_refuses_a_web_dir_without_index(tmp_path: Path) -> None:
    with pytest.raises(StartupError):
        mount_web(FastAPI(), tmp_path)


async def test_named_assets_are_kept_and_everything_else_is_checked_each_visit(
    client_with_web: AsyncClient, web_dir: Path
) -> None:
    (web_dir / "sw.js").write_text("self.addEventListener('fetch', () => {});")
    immutable = "public, max-age=31536000, immutable"
    assert (await client_with_web.get("/assets/app.js")).headers["cache-control"] == immutable
    # The service worker above all, or an upgraded hub would go unnoticed by installed apps.
    for path in ("/sw.js", "/", "/issues/42"):
        assert (await client_with_web.get(path)).headers["cache-control"] == "no-cache", path
