from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from panoptes.api.guard import reserved, served_on
from panoptes.preflight import check_web_dir

# The built app's scripts and styles are named by their content, so a name is never reused for
# other bytes. Everything else keeps its name across versions, the service worker above all, which
# a browser must check on every visit to learn that the hub was upgraded.
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"


def _file(path: Path, root: Path) -> FileResponse:
    named = path.relative_to(root).parts[:1] == ("assets",)
    return FileResponse(path, headers={"cache-control": IMMUTABLE if named else REVALIDATE})


def mount_web(app: FastAPI, web_dir: Path) -> None:
    check_web_dir(web_dir)
    root = web_dir.resolve()
    index = root / "index.html"

    # Registered last, so every real route wins over the fallback.
    @app.get("/{path:path}", include_in_schema=False)
    async def serve(path: str) -> FileResponse:
        # A mistyped API path must fail as an API would, not return the page, and a path kept for
        # programs is never the page either, whether or not anything is served there yet.
        if path == "api" or path.startswith("api/") or reserved(f"/{path}"):
            raise HTTPException(status_code=404)
        try:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return _file(candidate, root)
        except ValueError:
            # An embedded null byte cannot name a file; treat it as a client route.
            pass
        return _file(index, root)


def mount_public_web(app: FastAPI, web_dir: Path) -> None:
    """The web app as the public listener serves it: the page at `/connect`, which signs the
    owner in and asks for consent, and the files it loads. No other page, and no fallback."""
    check_web_dir(web_dir)
    root = web_dir.resolve()
    index = root / "index.html"

    @app.get("/connect", include_in_schema=False)
    async def connect() -> FileResponse:
        return _file(index, root)

    @app.get("/{path:path}", include_in_schema=False)
    async def serve(path: str) -> FileResponse:
        # The guard refuses every other path first; this holds without it, judging the file the
        # path resolves to, since a path can begin in a listed directory and step out of it.
        try:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                served = "/" + candidate.relative_to(root).as_posix()
                if served_on(served, "public"):
                    return _file(candidate, root)
        except ValueError:
            pass
        raise HTTPException(status_code=404)
