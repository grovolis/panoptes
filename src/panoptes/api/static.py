from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from panoptes.api.guard import reserved
from panoptes.preflight import check_web_dir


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
                return FileResponse(candidate)
        except ValueError:
            # An embedded null byte cannot name a file; treat it as a client route.
            pass
        return FileResponse(index)
