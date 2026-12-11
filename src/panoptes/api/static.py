import mimetypes
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from panoptes.api.guard import reserved, served_on
from panoptes.preflight import check_web_dir

# The built app's scripts and styles are named by their content, so a name is never reused for
# other bytes. Everything else keeps its name across versions, the service worker above all, which
# a browser must check on every visit to learn that the hub was upgraded.
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"

# The copies the build writes beside each script and style, best first. Only these files are ever
# sent compressed: the hub compresses nothing as it answers, and never the API's JSON, where a
# session's token sits beside text read from logs, which together compressed would let a page
# that can put words into the logs learn the token from the answers' lengths (BREACH).
ENCODINGS = (("br", ".br"), ("gzip", ".gz"))


def _accepted(header: str) -> set[str]:
    """The encodings an `Accept-Encoding` header allows, `*` standing for any it does not name."""
    weights: dict[str, float] = {}
    for part in header.split(","):
        coding, _, params = part.strip().partition(";")
        weight = 1.0
        for param in params.split(";"):
            name, _, value = param.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if coding.strip():
            weights[coding.strip().lower()] = weight
    anything = weights.get("*", 0.0) > 0
    return {
        encoding for encoding, _ in ENCODINGS if weights.get(encoding, 1.0 if anything else 0.0) > 0
    }


def _file(path: Path, root: Path, request: Request) -> FileResponse:
    if path.relative_to(root).parts[:1] != ("assets",):
        return FileResponse(path, headers={"cache-control": REVALIDATE})
    headers = {"cache-control": IMMUTABLE, "vary": "Accept-Encoding"}
    accepted = _accepted(request.headers.get("accept-encoding", ""))
    for encoding, suffix in ENCODINGS:
        copy = path.with_name(path.name + suffix)
        if encoding in accepted and copy.is_file():
            # The original's type, which a browser reads the decoded bytes as.
            media_type, _ = mimetypes.guess_type(path.name)
            return FileResponse(
                copy,
                media_type=media_type or "application/octet-stream",
                headers={**headers, "content-encoding": encoding},
            )
    return FileResponse(path, headers=headers)


def mount_web(app: FastAPI, web_dir: Path) -> None:
    check_web_dir(web_dir)
    root = web_dir.resolve()
    index = root / "index.html"

    # Registered last, so every real route wins over the fallback.
    @app.get("/{path:path}", include_in_schema=False)
    async def serve(path: str, request: Request) -> FileResponse:
        # A mistyped API path must fail as an API would, not return the page, and a path kept for
        # programs is never the page either, whether or not anything is served there yet.
        if path == "api" or path.startswith("api/") or reserved(f"/{path}"):
            raise HTTPException(status_code=404)
        try:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return _file(candidate, root, request)
        except ValueError:
            # An embedded null byte cannot name a file; treat it as a client route.
            pass
        return _file(index, root, request)


def mount_public_web(app: FastAPI, web_dir: Path) -> None:
    """The web app as the public listener serves it: the page at `/connect`, which signs the
    owner in and asks for consent, and the files it loads. No other page, and no fallback."""
    check_web_dir(web_dir)
    root = web_dir.resolve()
    index = root / "index.html"

    @app.get("/connect", include_in_schema=False)
    async def connect(request: Request) -> FileResponse:
        return _file(index, root, request)

    @app.get("/{path:path}", include_in_schema=False)
    async def serve(path: str, request: Request) -> FileResponse:
        # The guard refuses every other path first; this holds without it, judging the file the
        # path resolves to, since a path can begin in a listed directory and step out of it.
        try:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                served = "/" + candidate.relative_to(root).as_posix()
                if served_on(served, "public"):
                    return _file(candidate, root, request)
        except ValueError:
            pass
        raise HTTPException(status_code=404)
