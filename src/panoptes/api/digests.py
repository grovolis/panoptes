"""The digests made, newest first, and each one as it was stored, with the digests before and
after it for the page's way between them. Their text came from the logs or the model and is
returned as it was kept; the web app shows it as text."""

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from panoptes.api.params import MAX_ID, path_id, whole_number
from panoptes.digest.make import reason_sentence
from panoptes.store.digests import DigestRow, Neighbour, get_digest, list_digests, neighbours

NO_SUCH_DIGEST = "No such digest."
BEFORE_ID = "before_id must be a whole number from 1."

router = APIRouter()


def _row(row: DigestRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "period_start_ms": row.period_start_ms,
        "period_end_ms": row.period_end_ms,
        "created_ms": row.created_ms,
        "kind": row.kind,
        "delivered": row.delivered,
    }


def _neighbour(found: Neighbour | None) -> dict[str, int] | None:
    return None if found is None else {"id": found.id, "period_end_ms": found.period_end_ms}


@router.get("/api/digests")
async def read_digests(request: Request) -> JSONResponse:
    before_id = whole_number(request, "before_id", 1, MAX_ID, BEFORE_ID)
    async with request.app.state.engine.connect() as conn:
        rows = await list_digests(conn, before_id)
    return JSONResponse({"digests": [_row(row) for row in rows]})


@router.get("/api/digests/{digest_id}")
async def read_digest(digest_id: str, request: Request) -> JSONResponse:
    found_id = path_id(digest_id, NO_SUCH_DIGEST)
    async with request.app.state.engine.connect() as conn:
        found = await get_digest(conn, found_id)
        if found is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_DIGEST)
        older, newer = await neighbours(conn, found_id)
    return JSONResponse(
        _row(found.row)
        | {
            "reason_sentence": reason_sentence(found.reason),
            "summary": found.summary,
            "items": list(found.items),
            "counts": found.counts,
            "muted": found.muted,
            "ignored": found.ignored,
            "learning": found.learning,
            "older": _neighbour(older),
            "newer": _neighbour(newer),
        }
    )
