from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse


def mount_web(app: FastAPI, web_dir: Path) -> None:
    root = web_dir.resolve()
    index = root / "index.html"

    # Registered last, so every real route wins over the fallback.
    @app.get("/{path:path}", include_in_schema=False)
    async def serve(path: str) -> FileResponse:
        # A mistyped API path must fail as an API would, not return the page.
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404)
        try:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return FileResponse(candidate)
        except ValueError:
            # An embedded null byte cannot name a file; treat it as a client route.
            pass
        return FileResponse(index)
