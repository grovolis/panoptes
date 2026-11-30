"""The hub's configuration as a file the owner can keep."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response

import panoptes
from panoptes.api.auth import Confirmation, confirm_owner, session_of
from panoptes.rebuild.document import DocumentRefused
from panoptes.rebuild.export import export_document, export_text
from panoptes.store.auth import VIA_PROXY

router = APIRouter()


@router.post("/api/settings/export")
async def export_configuration(request: Request, body: Confirmation | None = None) -> Response:
    session = session_of(request)
    # The file names the owner's hosts and rules, so a session the proxy opened, which may belong
    # to someone who never typed a password, is asked for a code or a passkey first. Any other
    # session already proved the password, and the file holds nothing that proves more.
    if session.via == VIA_PROXY:
        await confirm_owner(request, session, body or Confirmation())
    state = request.app.state
    async with state.engine.connect() as conn:
        try:
            document, _ = await export_document(conn)
        except DocumentRefused as refused:
            raise HTTPException(status_code=409, detail=refused.problems[0].sentence) from None
    # The day by the app's clock in UTC, so that a name does not depend on the server's zone.
    today = datetime.fromtimestamp(state.clock() / 1000, UTC).date()
    try:
        text = export_text(document, exported=today, version=panoptes.__version__)
    except DocumentRefused as refused:
        raise HTTPException(status_code=409, detail=refused.problems[0].sentence) from None
    name = f"panoptes-config-{today.isoformat()}.yaml"
    return Response(
        text,
        media_type="application/yaml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )
