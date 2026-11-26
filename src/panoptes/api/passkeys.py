"""Signing in with a passkey, and the owner's passkeys on the account page."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal, Self

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.api.auth import (
    NOT_SET_UP,
    ChallengeId,
    Code,
    Credential,
    GlobalSlot,
    PasskeyAnswer,
    Password,
    PasswordCheck,
    attempt_sign_in,
    challenge_gone,
    confirm_password,
    lockout_address,
    open_session,
    prove_passkey,
    record_failure,
    refuse_sign_in,
    request_party,
    serialised,
    session_of,
    signed_in,
    spend_code,
    too_many_attempts,
)
from panoptes.api.guard import SIGN_IN_FIRST
from panoptes.api.params import path_id
from panoptes.auth.passkeys import (
    Party,
    PasskeyRefused,
    authentication_options,
    registration_options,
    verify_registration,
)
from panoptes.auth.passwords import verify_password
from panoptes.auth.throttle import locked_for_ms
from panoptes.store.auth import (
    VIA_PASSKEY,
    Account,
    StoredSession,
    clear_failures,
    get_account,
    get_failures,
    recovery_codes_left,
)
from panoptes.store.passkeys import (
    MAX_PASSKEYS,
    StoredPasskey,
    TooManyPasskeys,
    add_passkey,
    count_passkeys,
    list_passkeys,
    passkey_name,
    remove_passkey,
    rename_passkey,
)

PASSKEYS_UNAVAILABLE = (
    "Passkeys need the hub served over HTTPS at a hostname, such as through a reverse proxy."
)
TOO_MANY = "You have 10 passkeys, the most Panoptes keeps. Remove one first."
NAME_RULE = "A passkey's name is 1 to 60 characters."
NOT_ACCEPTED = "That passkey was not accepted. Try again."
CONFIRM_REFUSED = "The password, code or passkey is not right."
NO_SUCH_PASSKEY = "There is no such passkey."

# Well above the longest name, so that one too long is refused with the rule rather than as an
# invalid request.
Name = Annotated[str, StringConstraints(max_length=256)]

router = APIRouter()


PasskeyId = Annotated[StrictInt, Field(gt=0, le=2**31 - 1)]


class Options(BaseModel):
    purpose: Literal["sign-in", "confirm"]
    # The passkey a confirmation is for, which the browser is not to offer, since it cannot vouch
    # for its own removal.
    except_: PasskeyId | None = Field(default=None, alias="except")


class NewPasskey(BaseModel):
    challenge_id: ChallengeId
    credential: Credential
    name: Name


class Rename(BaseModel):
    name: Name


class Removal(BaseModel):
    password: Password
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    @model_validator(mode="after")
    def _one_second_factor(self) -> Self:
        if (self.code is None) == (self.passkey is None):
            raise ValueError("a code or a passkey")
        return self


def _party(request: Request) -> Party:
    party = request_party(request)
    if party is None:
        raise HTTPException(status_code=404, detail=PASSKEYS_UNAVAILABLE)
    return party


def _row(passkey: StoredPasskey, party: Party | None) -> dict[str, object]:
    return {
        "id": passkey.id,
        "name": passkey.name,
        "created_ms": passkey.created_ms,
        "last_used_ms": passkey.last_used_ms,
        "here": party is not None and passkey.rp_id == party.rp_id,
    }


@asynccontextmanager
async def _write_locked(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction that holds SQLite's writer lock from its start, so that the count the add
    checks is still the count when it inserts."""
    async with engine.connect() as conn, conn.begin():
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


@router.post("/api/auth/passkey/options")
async def passkey_options(body: Options, request: Request) -> JSONResponse:
    party = _party(request)
    state = request.app.state
    if body.purpose == "confirm":
        session: StoredSession | None = request.state.session
        if session is None:
            raise HTTPException(status_code=401, detail=SIGN_IN_FIRST)
        challenge_id, challenge = state.challenges.issue("confirm", bound=session.id)
        async with state.engine.connect() as conn:
            here = [
                p.credential_id
                for p in await list_passkeys(conn)
                if p.rp_id == party.rp_id and p.id != body.except_
            ]
        options = authentication_options(party, challenge=challenge, allow=here)
        return JSONResponse({"challenge_id": challenge_id, "options": options})

    address = lockout_address(request)
    async with serialised(request, address):
        now_ms: int = state.clock()
        async with state.engine.connect() as conn:
            account = await get_account(conn, state.box)
            failures = await get_failures(conn, address)
        if account is None:
            raise HTTPException(status_code=409, detail=NOT_SET_UP)
        # A locked address is told so before it runs a ceremony that could not count. Asking
        # records nothing: the failure is the answer that does not verify.
        wait_ms = locked_for_ms(failures, now_ms)
        if wait_ms:
            raise too_many_attempts(wait_ms)
        challenge_id, challenge = state.challenges.issue("sign-in", bound=address)
    # No credentials are named, so that the browser offers any of the account's passkeys and the
    # page needs no user name.
    options = authentication_options(party, challenge=challenge)
    return JSONResponse({"challenge_id": challenge_id, "options": options})


@router.post("/api/auth/passkey/sign-in")
async def passkey_sign_in(body: PasskeyAnswer, request: Request) -> JSONResponse:
    async def attempt(
        _account: Account, address: str, now_ms: int, slot: GlobalSlot
    ) -> JSONResponse:
        state = request.app.state
        challenge = state.challenges.take(body.challenge_id, "sign-in", bound=address)
        if challenge is None:
            raise challenge_gone()
        if await prove_passkey(request, body.credential, challenge, now_ms) is None:
            await refuse_sign_in(request, address, now_ms, slot, detail=NOT_ACCEPTED)
        async with state.engine.begin() as conn:
            token, csrf = await open_session(conn, request, address, now_ms, via=VIA_PASSKEY)
            left = await recovery_codes_left(conn)
        body_out = {"csrf": csrf, "recovery_codes_left": left}
        return signed_in(request, body_out, token, address, now_ms)

    return await attempt_sign_in(request, attempt)


@router.get("/api/account/passkeys")
async def read_passkeys(request: Request) -> JSONResponse:
    session_of(request)
    party = request_party(request)
    async with request.app.state.engine.connect() as conn:
        stored = await list_passkeys(conn)
    return JSONResponse(
        {"passkeys": [_row(p, party) for p in stored], "possible": party is not None}
    )


@router.post("/api/account/passkeys/options")
async def registration(body: PasswordCheck, request: Request) -> JSONResponse:
    session = session_of(request)
    party = _party(request)
    account, _now_ms = await confirm_password(request, body.password)
    state = request.app.state
    async with state.engine.begin() as conn:
        await clear_failures(conn, lockout_address(request))
        stored = await list_passkeys(conn)
    if len(stored) >= MAX_PASSKEYS:
        raise HTTPException(status_code=409, detail=TOO_MANY)
    challenge_id, challenge = state.challenges.issue("register", bound=session.id)
    # Every passkey kept is excluded, so that the browser refuses a second on one authenticator.
    options = registration_options(
        party,
        user_name=account.username,
        challenge=challenge,
        exclude=[p.credential_id for p in stored],
    )
    return JSONResponse({"challenge_id": challenge_id, "options": options})


@router.post("/api/account/passkeys")
async def add(body: NewPasskey, request: Request) -> JSONResponse:
    session = session_of(request)
    party = _party(request)
    state = request.app.state
    name = passkey_name(body.name)
    # Before the challenge is taken, so that a name to correct does not spend the ceremony.
    if name is None:
        raise HTTPException(status_code=422, detail=NAME_RULE)
    challenge = state.challenges.take(body.challenge_id, "register", bound=session.id)
    if challenge is None:
        raise challenge_gone()
    try:
        made = verify_registration(party, body.credential, challenge)
    except PasskeyRefused:
        raise HTTPException(status_code=422, detail=NOT_ACCEPTED) from None
    now_ms: int = state.clock()
    try:
        async with _write_locked(state.engine) as conn:
            passkey_id = await add_passkey(
                conn,
                name=name,
                credential_id=made.credential_id,
                public_key=made.public_key,
                sign_count=made.sign_count,
                transports=made.transports,
                rp_id=party.rp_id,
                now_ms=now_ms,
            )
    except TooManyPasskeys:
        raise HTTPException(status_code=409, detail=TOO_MANY) from None
    except IntegrityError:
        # A credential already kept, from an authenticator that ignored the exclusion.
        raise HTTPException(status_code=422, detail=NOT_ACCEPTED) from None
    return JSONResponse(
        {
            "id": passkey_id,
            "name": name,
            "created_ms": now_ms,
            "last_used_ms": None,
            "here": True,
        }
    )


@router.patch("/api/account/passkeys/{passkey_id}")
async def rename(passkey_id: str, body: Rename, request: Request) -> JSONResponse:
    session_of(request)
    found = path_id(passkey_id, NO_SUCH_PASSKEY)
    name = passkey_name(body.name)
    if name is None:
        raise HTTPException(status_code=422, detail=NAME_RULE)
    async with request.app.state.engine.begin() as conn:
        if not await rename_passkey(conn, found, name):
            raise HTTPException(status_code=404, detail=NO_SUCH_PASSKEY)
        stored = next(p for p in await list_passkeys(conn) if p.id == found)
    return JSONResponse(_row(stored, request_party(request)))


@router.post("/api/account/passkeys/{passkey_id}/remove")
async def remove(passkey_id: str, body: Removal, request: Request) -> JSONResponse:
    session = session_of(request)
    found = path_id(passkey_id, NO_SUCH_PASSKEY)
    state = request.app.state
    async with state.engine.connect() as conn:
        exists = any(p.id == found for p in await list_passkeys(conn))
    # Before the owner is asked to prove anything, so that a code is not spent on nothing.
    if not exists:
        raise HTTPException(status_code=404, detail=NO_SUCH_PASSKEY)
    await _confirm_owner(request, body, session, removing=found)
    async with state.engine.begin() as conn:
        if not await remove_passkey(conn, found):
            raise HTTPException(status_code=404, detail=NO_SUCH_PASSKEY)
        left = await count_passkeys(conn)
    return JSONResponse({"left": left})


async def _confirm_owner(
    request: Request, body: Removal, session: StoredSession, *, removing: int
) -> None:
    """The password and a second factor, checked as one, so that a stolen session learns nothing
    from which of them was wrong. The passkey being removed is no proof: it may be the one lost."""
    state = request.app.state
    address = lockout_address(request)
    async with serialised(request, address):
        now_ms: int = state.clock()
        async with state.engine.connect() as conn:
            account = await get_account(conn, state.box)
            failures = await get_failures(conn, address)
        if account is None:
            raise HTTPException(status_code=409, detail=NOT_SET_UP)
        wait_ms = locked_for_ms(failures, now_ms)
        if wait_ms:
            raise too_many_attempts(wait_ms)
        challenge = (
            None
            if body.passkey is None
            else state.challenges.take(body.passkey.challenge_id, "confirm", bound=session.id)
        )
        proved = await verify_password(account.password_hash, body.password)
        if proved and body.code is not None:
            proved = await spend_code(request, account, body.code, now_ms)
        elif proved and body.passkey is not None:
            used = await prove_passkey(request, body.passkey.credential, challenge, now_ms)
            proved = used is not None and used != removing
        if not proved:
            # As with the password alone: a stolen session must not make free guesses.
            await record_failure(request, address, now_ms)
            raise HTTPException(status_code=403, detail=CONFIRM_REFUSED)
        async with state.engine.begin() as conn:
            await clear_failures(conn, address)
