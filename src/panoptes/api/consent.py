"""The consent page's interface: what a client asked for, and the owner's answer to it.

Under the web app's session and CSRF checks like the rest of /api/, and served on the public
listener too, where an owner signs in to consent. The request is found by the cookie
`/oauth/authorize` set, never by anything in an address, and Allow confirms the owner again as
the app's other sensitive changes do. The client's name is its own, so it is shown as text beside
its client id and kind, and the exact callback the browser is sent back to.
"""

import hmac
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from panoptes.api.auth import Code, Confirmation, PasskeyAnswer, Password, confirm_owner, session_of
from panoptes.api.guard import LISTENER_KEY
from panoptes.api.oauth import redirect_to
from panoptes.auth.grants import Scope
from panoptes.oauth.clients import Client, Refused, admit_client
from panoptes.oauth.consent import CONSENT_COOKIE, Asking, Consents
from panoptes.oauth.provider import issue_code
from panoptes.store.model import get_model_settings

router = APIRouter()

NO_REQUEST = (
    "There is no request to connect waiting in this browser: it was answered, it ran out after "
    "ten minutes, or its client was removed. Start again from the assistant."
)
WIDER = "Only what the assistant asked for can be allowed."
# A registered client refused once the page was open: said as such, since nothing else is wrong.
REGISTERED_REFUSED = {
    Refused.REGISTRATION_OFF: (
        "Registration is off, so a program that registered itself cannot be allowed anything "
        "new. Turn it on in Settings, Access, then start again from the assistant."
    ),
    Refused.RAN_OUT: (
        "This program registered itself more than a day ago and was never allowed anything, so "
        "its registration has run out. Start again from the assistant."
    ),
}
REPLACED = (
    "Another request to connect has reached this browser since this page was opened. Reload "
    "the page to see it before you answer."
)


class Decision(BaseModel):
    # The id the page read with the request it shows, so that the answer is for that request.
    id: Annotated[str, StringConstraints(max_length=64)]
    allow: bool
    # What the owner ticked, of what was asked for; `read` goes with every grant.
    scopes: Annotated[list[Scope], Field(max_length=3)] = []
    privacy: Literal["standard", "strict"] = "standard"
    password: Password | None = None
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    def confirmation(self) -> Confirmation:
        return Confirmation(password=self.password, code=self.code, passkey=self.passkey)


def _handle(request: Request) -> str | None:
    return request.cookies.get(CONSENT_COOKIE)


def _waiting(request: Request) -> Asking | None:
    """The request this browser holds the handle of, on the listener it was made on."""
    consents: Consents = request.app.state.consents
    asking = consents.peek(_handle(request), request.app.state.clock())
    if asking is None or asking.audience != request.scope[LISTENER_KEY]:
        return None
    return asking


async def _client(request: Request, asking: Asking) -> Client | Refused:
    # Looked up again each time, so that a connector removed while the owner reads the page cannot
    # be allowed, nor a registered client once registration is turned off.
    async with request.app.state.engine.connect() as conn:
        admitted = await admit_client(
            conn, asking.client_id, asking.redirect_uri, now_ms=request.app.state.clock()
        )
    return admitted


def _refusal(refused: Refused) -> HTTPException:
    return HTTPException(status_code=404, detail=REGISTERED_REFUSED.get(refused, NO_REQUEST))


def _gone(request: Request, refused: Refused) -> HTTPException:
    consents: Consents = request.app.state.consents
    consents.take(_handle(request), request.app.state.clock())
    return _refusal(refused)


@router.get("/api/oauth/consent")
async def read_consent(request: Request) -> JSONResponse:
    session_of(request)
    asking = _waiting(request)
    if asking is None:
        raise HTTPException(status_code=404, detail=NO_REQUEST)
    client = await _client(request, asking)
    if isinstance(client, Refused):
        raise _gone(request, client)
    async with request.app.state.engine.connect() as conn:
        privacy = (await get_model_settings(conn)).privacy
    shown: dict[str, Any] = {
        "id": asking.id,
        "client": {"name": client.name, "client_id": client.client_id, "kind": client.kind},
        "redirect_uri": asking.redirect_uri,
        "resource": asking.resource,
        "scopes": sorted(asking.scopes),
        # The hub's own level, as the form's default.
        "privacy": privacy,
        "expires_ms": asking.expires_ms,
    }
    return JSONResponse(shown)


@router.post("/api/oauth/consent")
async def decide(body: Decision, request: Request) -> JSONResponse:
    session = session_of(request)
    asking = _waiting(request)
    if asking is None:
        raise HTTPException(status_code=404, detail=NO_REQUEST)
    if not hmac.compare_digest(body.id.encode(), asking.id.encode()):
        # The cookie now holds another request than the page showed: the owner would be allowing
        # something unseen. The one waiting stays, for the owner to read and answer.
        raise HTTPException(status_code=409, detail=REPLACED)
    approved = frozenset(body.scopes) | {Scope.READ}
    if body.allow:
        if not approved <= asking.scopes | {Scope.READ}:
            raise HTTPException(status_code=422, detail=WIDER)
        # A refusal leaves the request waiting, for the owner to try again.
        await confirm_owner(request, session, body.confirmation())
    state = request.app.state
    consents: Consents = state.consents
    now_ms: int = state.clock()
    # Taken only now, so that each request is decided once, however many answers race.
    if consents.take(_handle(request), now_ms) is None:
        raise HTTPException(status_code=404, detail=NO_REQUEST)
    client = await _client(request, asking)
    if isinstance(client, Refused):
        raise _refusal(client)
    params: dict[str, str | None]
    if body.allow:
        code = await issue_code(
            state.engine, asking, scopes=approved, privacy=body.privacy, now_ms=now_ms
        )
        params = {"code": code}
    else:
        params = {"error": "access_denied"}
    url = redirect_to(asking.redirect_uri, params | {"state": asking.state, "iss": asking.issuer})
    response = JSONResponse({"redirect": url})
    response.delete_cookie(CONSENT_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response
