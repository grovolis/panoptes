from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Headers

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


SCRIPT = b"console.log('panoptes');"
# Stand-ins for the build's copies: what matters is which file is sent, under which headers.
BROTLI = b"brotli copy of app.js"
GZIP = b"gzip copy of app.js"


def compressed_copies(web_dir: Path) -> None:
    (web_dir / "assets" / "app.js.br").write_bytes(BROTLI)
    (web_dir / "assets" / "app.js.gz").write_bytes(GZIP)


async def raw(app: FastAPI, path: str, accept: str | None) -> tuple[int, Headers, bytes]:
    """The answer as sent, its body not decoded, as a browser's cache would keep it."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # The client's own default would otherwise be sent.
        del client.headers["accept-encoding"]
        if accept is not None:
            client.headers["accept-encoding"] = accept
        async with client.stream("GET", path) as answer:
            body = b"".join([part async for part in answer.aiter_raw()])
            return answer.status_code, answer.headers, body


@pytest.fixture(params=["hub", "public"])
def web_app(request: pytest.FixtureRequest, web_dir: Path) -> FastAPI:
    """The web app as either listener serves it, so that the two stay alike."""
    compressed_copies(web_dir)
    app = FastAPI()
    (mount_web if request.param == "hub" else mount_public_web)(app, web_dir)
    return app


@pytest.mark.parametrize(
    ("accept", "encoding", "body"),
    [
        ("gzip, deflate, br, zstd", "br", BROTLI),
        ("br", "br", BROTLI),
        ("*", "br", BROTLI),
        ("gzip, deflate", "gzip", GZIP),
        ("br;q=0, gzip", "gzip", GZIP),
        ("br;q=0, *", "gzip", GZIP),
        ("deflate", None, SCRIPT),
        ("identity", None, SCRIPT),
        ("br;q=0, gzip;q=0", None, SCRIPT),
        ("*;q=0", None, SCRIPT),
        (None, None, SCRIPT),
    ],
)
async def test_an_asset_is_sent_in_the_smallest_encoding_the_browser_accepts(
    web_app: FastAPI, accept: str | None, encoding: str | None, body: bytes
) -> None:
    status, headers, sent = await raw(web_app, "/assets/app.js", accept)
    assert status == 200
    assert sent == body
    assert headers.get("content-encoding") == encoding
    # The original's type whatever the copy, and a cache told that the encoding decides.
    assert headers["content-type"].startswith("text/javascript")
    assert headers["vary"].lower() == "accept-encoding"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert headers["content-length"] == str(len(body))


async def test_an_asset_without_copies_is_sent_as_it_is(web_dir: Path) -> None:
    (web_dir / "assets" / "font.woff2").write_bytes(b"wOF2")
    app = FastAPI()
    mount_web(app, web_dir)
    _, headers, sent = await raw(app, "/assets/font.woff2", "br, gzip")
    assert sent == b"wOF2"
    assert "content-encoding" not in headers


async def test_only_assets_are_sent_compressed(web_dir: Path) -> None:
    # The page and the service worker are checked on every visit, and are small.
    (web_dir / "index.html.gz").write_bytes(b"gzip copy of the page")
    (web_dir / "sw.js").write_text("self.addEventListener('fetch', () => {});")
    (web_dir / "sw.js.br").write_bytes(b"brotli copy of the worker")
    app = FastAPI()
    mount_web(app, web_dir)
    for path in ("/", "/issues/42", "/sw.js"):
        _, headers, sent = await raw(app, path, "br, gzip")
        assert "content-encoding" not in headers, path
        assert b"copy of" not in sent, path


async def test_the_api_is_never_sent_compressed(
    client_with_web: AsyncClient, web_dir: Path
) -> None:
    # A session's token beside text read from logs, compressed together, would let a page that
    # can put words into the logs guess the token from the answer's length (BREACH).
    compressed_copies(web_dir)
    for path in ("/api/health", "/api/auth/state", "/api/no-such-route"):
        answer = await client_with_web.get(path, headers={"accept-encoding": "br, gzip"})
        assert "content-encoding" not in answer.headers, path
