"""Signing in and out, and the owner's own password and recovery codes."""

import asyncio
import hmac
import json
import logging
import unicodedata
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any, NoReturn, Self

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, StringConstraints, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.guard import (
    MISMATCH_KEY,
    PROXY_MISMATCH,
    SIGN_IN_FIRST,
    clear_cookie,
    client_address,
    set_cookie,
)
from panoptes.auth.codes import code_hash, looks_like_totp, new_recovery_codes
from panoptes.auth.passkeys import (
    Party,
    PasskeyRefused,
    credential_id_of,
    party_of,
    verify_assertion,
)
from panoptes.auth.passwords import check_password, hash_password, needs_rehash, verify_password
from panoptes.auth.proxy import ProxySettings
from panoptes.auth.sessions import CSRF_COOKIE, LIFETIME_MS, SESSION_COOKIE, new_token, token_hash
from panoptes.auth.throttle import GlobalLimit, after_failure, locked_for_ms, lockout_key
from panoptes.auth.totp import new_secret, verify_code
from panoptes.store.auth import (
    VIA_PASSKEY,
    VIA_PASSWORD,
    VIA_PROXY,
    Account,
    StoredSession,
    Via,
    claim_totp_step,
    clear_failures,
    create_session,
    delete_session,
    delete_sessions,
    get_account,
    get_failures,
    get_session,
    get_username,
    peek_recovery_code,
    recovery_codes_left,
    replace_password_hash,
    replace_recovery_codes,
    save_failures,
    set_password,
    setup_completed,
    use_recovery_code,
)
from panoptes.store.passkeys import count_passkeys, find_passkey, record_use

NOT_SET_UP = "Panoptes is not set up yet."
REFUSED = "The user name, password or code is not right."
# A challenge that is missing, expired or pushed out by others' requests says nothing about who
# answered it, so it is refused without counting, or anyone could lock the owner out by asking for
# challenges until the owner's own was dropped. 409, not 401, since nobody's session has ended.
CHALLENGE_GONE = "That took too long. Try again."
CURRENT_REFUSED = "The current password is not right."
CONFIRM_REFUSED = "The password, code or passkey is not right."
FACTOR_REFUSED = "The code or passkey is not right."
CONFIRM_ENDED = "Too many wrong answers. This session has ended; sign in again."
NOT_VALID = "The request is not valid."
PROXY_SIGN_OUT = "You're signed in through your proxy. Sign out there to sign out of Panoptes."

# Bounds well above any real value, so that an oversized body is refused before any work.
UserName = Annotated[str, StringConstraints(max_length=64)]
Password = Annotated[str, StringConstraints(max_length=1024)]
Code = Annotated[str, StringConstraints(max_length=64)]
ChallengeId = Annotated[str, StringConstraints(max_length=64)]
MAX_CREDENTIAL_BYTES = 16_384


def _bounded_credential(value: dict[str, Any]) -> dict[str, Any]:
    # Far above any real answer, so that the library never parses a body no browser would send.
    if len(json.dumps(value, separators=(",", ":"))) > MAX_CREDENTIAL_BYTES:
        raise ValueError("too large")
    return value


# A browser's PublicKeyCredential.toJSON(), checked only by the ceremonies.
Credential = Annotated[dict[str, Any], AfterValidator(_bounded_credential)]

logger = logging.getLogger(__name__)
router = APIRouter()


class PasskeyAnswer(BaseModel):
    challenge_id: ChallengeId
    credential: Credential


class SignIn(BaseModel):
    username: UserName
    password: Password
    # The passkey takes the code's place, so exactly one of them is given.
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    @model_validator(mode="after")
    def _one_second_factor(self) -> Self:
        if (self.code is None) == (self.passkey is None):
            raise ValueError("a code or a passkey")
        return self


class Confirmation(BaseModel):
    """What confirms the owner again before a change to the account.

    The password on a session opened by password or passkey, as before. On a session the proxy
    opened, a code or a passkey in its place, since an owner the proxy signed in may not know the
    password. Which shape fits is the session's to say, so the route checks it, not the model.
    """

    password: Password | None = None
    code: Code | None = None
    passkey: PasskeyAnswer | None = None


class PasswordChange(BaseModel):
    current_password: Password | None = None
    new_password: Password
    code: Code | None = None
    passkey: PasskeyAnswer | None = None

    def confirmation(self) -> Confirmation:
        return Confirmation(password=self.current_password, code=self.code, passkey=self.passkey)


def lockout_address(request: Request) -> str:
    return lockout_key(client_address(request))


def too_many_attempts(wait_ms: int) -> HTTPException:
    minutes = max(1, -(-wait_ms // 60_000))
    unit = "minute" if minutes == 1 else "minutes"
    return HTTPException(
        status_code=429,
        detail=(
            f"Too many failed attempts. Try again in {minutes} {unit}. "
            "Attempts before then are not counted."
        ),
        headers={"Retry-After": str(-(-wait_ms // 1000))},
    )


def session_of(request: Request) -> StoredSession:
    session: StoredSession | None = request.state.session
    if session is None:
        # The guard has already refused this; the check keeps the route safe on its own.
        raise HTTPException(status_code=401, detail=SIGN_IN_FIRST)
    return session


def _same_name(given: str, stored: str) -> bool:
    def folded(name: str) -> bytes:
        return unicodedata.normalize("NFKC", name).casefold().encode()

    # Setup stored the name stripped, and a phone keyboard may add a space after it.
    return hmac.compare_digest(folded(given.strip()), folded(stored))


@asynccontextmanager
async def serialised(request: Request, address: str) -> AsyncIterator[None]:
    """One attempt at a time from this address, from its lockout check to its recorded failure."""
    locks: weakref.WeakValueDictionary[str, asyncio.Lock] = request.app.state.address_locks
    lock = locks.get(address)
    if lock is None:
        lock = locks[address] = asyncio.Lock()
    async with lock:
        yield


async def record_failure(request: Request, address: str, now_ms: int) -> None:
    # Called under serialised(), so that the count read here is the latest for the address.
    async with request.app.state.engine.begin() as conn:
        previous = await get_failures(conn, address)
        await save_failures(conn, address, after_failure(previous, now_ms), now_ms)


async def spend_code(request: Request, account: Account, code: str, now_ms: int) -> bool:
    """Whether the code is right, spending it if so; at most one request can spend each."""
    if looks_like_totp(code):
        step = verify_code(
            account.totp_secret, code, now_ms=now_ms, last_step=account.totp_last_step
        )
        if step is None:
            return False

        async def claim(conn: AsyncConnection) -> bool:
            return await claim_totp_step(conn, step)
    else:

        async def claim(conn: AsyncConnection) -> bool:
            return await use_recovery_code(conn, code_hash(code), now_ms)

    try:
        # Its own short transaction, which only writes, so that it does not wait behind a read.
        async with request.app.state.engine.begin() as conn:
            return await claim(conn)
    except SQLAlchemyError as error:
        # A code that could not be spent is not accepted.
        logger.warning("A second-factor code could not be checked (%s).", error.__class__.__name__)
        return False


def request_party(request: Request) -> Party | None:
    """The relying party for this request, from its scheme and its Host header: on the public
    listener the scheme is https once PANOPTES_PUBLIC_URL is set (see the guard)."""
    return party_of(request.url.scheme, request.headers.get("host", ""))


async def prove_passkey(
    request: Request, credential: dict[str, Any], challenge: bytes | None, now_ms: int
) -> int | None:
    """The id of the account's passkey that signed this challenge here, or None."""
    party = request_party(request)
    credential_id = credential_id_of(credential)
    if party is None or challenge is None or credential_id is None:
        return None
    state = request.app.state
    async with state.engine.connect() as conn:
        stored = await find_passkey(conn, credential_id)
    if stored is None:
        return None
    try:
        sign_count = verify_assertion(party, credential, challenge, stored)
    except PasskeyRefused:
        return None
    try:
        async with state.engine.begin() as conn:
            await record_use(conn, stored.id, sign_count, now_ms)
    except SQLAlchemyError as error:
        # The count must move on before the passkey is accepted, or the same count could pass
        # again.
        logger.warning("A passkey's use could not be recorded (%s).", error.__class__.__name__)
        return None
    return stored.id


@router.get("/api/auth/state")
async def auth_state(request: Request) -> JSONResponse:
    session: StoredSession | None = request.state.session
    async with request.app.state.engine.connect() as conn:
        has_account = await get_username(conn) is not None
        complete = await setup_completed(conn)
        party = request_party(request)
        # Counted for this hostname only, since a passkey made at another works only there.
        passkey = party is not None and await count_passkeys(conn, rp_id=party.rp_id) > 0
    cookie = request.cookies.get(CSRF_COOKIE)
    # Only a new token is ever written to the cookie, never a value the request sent.
    fresh: str | None = None
    if session is not None:
        csrf = session.csrf
    elif cookie:
        csrf = cookie
    else:
        csrf = fresh = new_token()
    response = JSONResponse(
        {
            "account": has_account,
            "signed_in": session is not None,
            "setup_complete": complete,
            "csrf": csrf,
            "passkey": passkey,
            "passkeys_possible": party is not None,
            "via": session.via if session is not None else None,
            "proxy_mismatch": _mismatch(request),
        }
    )
    # A signed-out page needs a token to send with the sign-in, before there is a session.
    if fresh is not None:
        set_cookie(response, request, CSRF_COOKIE, fresh, max_age=None)
    return response


def _mismatch(request: Request) -> str | None:
    proxy: ProxySettings | None = request.app.state.proxy
    if proxy is None or request.scope.get(MISMATCH_KEY) is not True:
        return None
    return PROXY_MISMATCH.format(header=proxy.header)


@router.post("/api/auth/sign-in")
async def sign_in(body: SignIn, request: Request) -> JSONResponse:
    async def attempt(
        account: Account, address: str, now_ms: int, slot: GlobalSlot
    ) -> JSONResponse:
        return await _sign_in(body, request, account, address, now_ms, slot)

    return await attempt_sign_in(request, attempt)


Attempt = Callable[[Account, str, int, "GlobalSlot"], Awaitable[JSONResponse]]


async def attempt_sign_in(request: Request, attempt: Attempt) -> JSONResponse:
    """Run a sign-in attempt under its address's lockout and the limit on all addresses."""
    state = request.app.state
    address = lockout_address(request)
    async with serialised(request, address):
        now_ms: int = state.clock()
        async with state.engine.connect() as conn:
            account = await get_account(conn, state.box)
            failures = await get_failures(conn, address)
        if account is None:
            raise HTTPException(status_code=409, detail=NOT_SET_UP)
        # Before any hash, so that a locked address costs the hub nothing.
        wait_ms = locked_for_ms(failures, now_ms)
        if wait_ms:
            raise too_many_attempts(wait_ms)
        # An address the owner signed in from is spared the limit on all addresses, so that
        # failures from elsewhere cannot keep the owner out; its own lockout still holds.
        spared = state.known_addresses.knows(address, now_ms)
        if not spared:
            # A slot is taken before the hash and given back after it, so that attempts from
            # many addresses hash side by side without together passing the limit.
            wait_ms = state.global_limit.reserve(now_ms)
            if wait_ms:
                raise too_many_attempts(wait_ms)
        slot = GlobalSlot(state.global_limit, reserved=not spared)
        try:
            return await attempt(account, address, now_ms, slot)
        finally:
            slot.settle()


def challenge_gone() -> HTTPException:
    return HTTPException(status_code=409, detail=CHALLENGE_GONE)


async def refuse_sign_in(
    request: Request, address: str, now_ms: int, slot: GlobalSlot, detail: str = REFUSED
) -> NoReturn:
    slot.settle(failed_at=now_ms)
    await record_failure(request, address, now_ms)
    raise HTTPException(status_code=401, detail=detail)


class GlobalSlot:
    """An attempt's place under the limit on all addresses, settled once, as a failure or not."""

    def __init__(self, limit: GlobalLimit, *, reserved: bool) -> None:
        self._limit = limit
        self._reserved = reserved
        self._settled = False

    def settle(self, failed_at: int | None = None) -> None:
        if self._settled:
            return
        self._settled = True
        if self._reserved:
            self._limit.release(failed_at=failed_at)
        elif failed_at is not None:
            self._limit.record_failure(failed_at)


async def _sign_in(
    body: SignIn,
    request: Request,
    account: Account,
    address: str,
    now_ms: int,
    slot: GlobalSlot,
) -> JSONResponse:
    state = request.app.state
    # Taken before the hash, so that the challenge is spent whatever the answer, and a gone one
    # is refused before the password is looked at, so that the refusal says nothing about it.
    challenge: bytes | None = None
    if body.passkey is not None:
        challenge = state.challenges.take(body.passkey.challenge_id, "sign-in", bound=address)
        if challenge is None:
            raise challenge_gone()
    # A wrong user name still costs a hash, so that the time taken does not tell it apart.
    stored = account.password_hash if _same_name(body.username, account.username) else None
    # The second factor is checked only after the password is right, so that a guess cannot
    # burn a code, and every failure gets the one answer, so that a right password is not told
    # apart from a wrong one.
    proved = await verify_password(stored, body.password)
    if proved and body.code is not None:
        proved = await spend_code(request, account, body.code, now_ms)
    elif proved and body.passkey is not None:
        proved = (
            await prove_passkey(request, body.passkey.credential, challenge, now_ms) is not None
        )
    elif body.code is not None or body.passkey is not None:
        # The same reads and writes on a wrong password, undone, so that how long the answer
        # takes does not tell a right password with a wrong second factor from a wrong one.
        await _decoy_second_factor(request, body, challenge)
    if not proved:
        await refuse_sign_in(request, address, now_ms, slot)

    rehashed = await hash_password(body.password) if needs_rehash(account.password_hash) else None
    async with state.engine.begin() as conn:
        if rehashed is not None:
            await replace_password_hash(conn, rehashed)
        via: Via = VIA_PASSWORD if body.passkey is None else VIA_PASSKEY
        token, csrf = await open_session(conn, request, address, now_ms, via=via)
        left = await recovery_codes_left(conn)
    return signed_in(request, {"csrf": csrf, "recovery_codes_left": left}, token, address, now_ms)


# What the decoy below checks a code against: never the account's, so that a wrong password
# says nothing about the code either.
_DECOY_SECRET = new_secret()
_DECOY_HASH = code_hash("decoy-" + new_token())


async def _decoy_second_factor(request: Request, body: SignIn, challenge: bytes | None) -> None:
    """Work of the same cost as checking a second factor, done on a wrong password.

    It never compares anything with the account's own secrets and never writes, so that it
    neither tells a right code from a wrong one nor holds SQLite's writer lock for a stranger."""
    state = request.app.state
    try:
        if body.code is not None:
            verify_code(_DECOY_SECRET, "000000", now_ms=state.clock(), last_step=None)
            code_hash(body.code)
            async with state.engine.connect() as conn:
                await peek_recovery_code(conn, _DECOY_HASH)
        elif body.passkey is not None:
            party = request_party(request)
            credential_id = credential_id_of(body.passkey.credential)
            if party is None or challenge is None or credential_id is None:
                return
            # The passkey's public key and its answer are the caller's own; nothing here is a
            # secret the caller lacks, and nothing is recorded.
            async with state.engine.connect() as conn:
                stored = await find_passkey(conn, credential_id)
            if stored is not None:
                with suppress(PasskeyRefused):
                    verify_assertion(party, body.passkey.credential, challenge, stored)
    except SQLAlchemyError:
        return


async def open_session(
    conn: AsyncConnection, request: Request, address: str, now_ms: int, *, via: Via = VIA_PASSWORD
) -> tuple[str, str]:
    """A new session for whoever has just proved who they are, as its token and CSRF token."""
    token, csrf = new_token(), new_token()
    previous: StoredSession | None = request.state.session
    await clear_failures(conn, address)
    if previous is not None:
        await delete_session(conn, previous.id)
    await create_session(conn, token_hash(token), csrf, now_ms, via=via)
    return token, csrf


def signed_in(
    request: Request, body: dict[str, object], token: str, address: str, now_ms: int
) -> JSONResponse:
    """The answer that hands over a session opened by open_session, once it is committed."""
    request.app.state.known_addresses.remember(address, now_ms)
    response = JSONResponse(body)
    set_cookie(response, request, SESSION_COOKIE, token, max_age=LIFETIME_MS // 1000)
    return response


@router.post("/api/auth/sign-out", status_code=204)
async def sign_out(request: Request) -> Response:
    session = session_of(request)
    if session.via == VIA_PROXY:
        # The proxy would sign the owner straight back in on the next request.
        raise HTTPException(status_code=409, detail=PROXY_SIGN_OUT)
    async with request.app.state.engine.begin() as conn:
        await delete_session(conn, session.id)
    response = Response(status_code=204)
    clear_cookie(response, request, SESSION_COOKIE)
    return response


@router.post("/api/auth/sign-out-everywhere", status_code=204)
async def sign_out_everywhere(request: Request) -> Response:
    session = session_of(request)
    if session.via == VIA_PROXY:
        # This one would only be opened again by the proxy, so it is kept and the page says so.
        async with request.app.state.engine.begin() as conn:
            await delete_sessions(conn, keep=session.id)
        return Response(status_code=204)
    async with request.app.state.engine.begin() as conn:
        await delete_sessions(conn)
    response = Response(status_code=204)
    clear_cookie(response, request, SESSION_COOKIE)
    return response


async def confirm_owner(
    request: Request,
    session: StoredSession,
    given: Confirmation,
    *,
    with_factor: bool = False,
    removing: int | None = None,
    refused: str = CURRENT_REFUSED,
) -> tuple[Account, int]:
    """The account, once the signed-in owner has confirmed who they are again, and the time.

    Every part is checked as one, so that a stolen session learns nothing from which was wrong,
    and every refusal counts toward the lockout, so that it makes no free guesses. `with_factor`
    asks a session opened by password or passkey for a second factor beside the password. The
    passkey being removed is no proof: it may be the one lost.
    """
    factors = (given.code is not None) + (given.passkey is not None)
    by_proxy = session.via == VIA_PROXY
    if by_proxy:
        fits = given.password is None and factors == 1
    else:
        fits = given.password is not None and factors == int(with_factor)
    if not fits:
        raise HTTPException(status_code=422, detail=NOT_VALID)
    state = request.app.state
    address = lockout_address(request)
    # One confirmation at a time on a session as well as from an address, so that requests on
    # one session naming many addresses cannot all be checked before the first failure counts.
    # Always the session's lock first, so that two requests never wait on each other.
    async with serialised(request, f"session:{session.id}"), serialised(request, address):
        now_ms: int = state.clock()
        async with state.engine.connect() as conn:
            account = await get_account(conn, state.box)
            failures = await get_failures(conn, address)
            alive = await get_session(conn, session.id, now_ms) is not None
        if not alive:
            # Ended by the confirmation ahead of this one.
            raise HTTPException(status_code=401, detail=CONFIRM_ENDED)
        if account is None:
            raise HTTPException(status_code=409, detail=NOT_SET_UP)
        wait_ms = locked_for_ms(failures, now_ms)
        if wait_ms:
            raise too_many_attempts(wait_ms)
        # The address a request names may be one of many, so a confirmation also takes a place
        # under a limit on all addresses, its own and not sign-in's. Through the proxy it is never
        # spared: the proxy names the address, and each session it opens remembers that one.
        spared = not by_proxy and state.known_addresses.knows(address, now_ms)
        if not spared:
            wait_ms = state.confirm_limit.reserve(now_ms)
            if wait_ms:
                raise too_many_attempts(wait_ms)
        slot = GlobalSlot(state.confirm_limit, reserved=not spared)
        try:
            challenge = (
                None
                if given.passkey is None
                else state.challenges.take(given.passkey.challenge_id, "confirm", bound=session.id)
            )
            proved = True
            if given.password is not None:
                proved = await verify_password(account.password_hash, given.password)
            if proved and given.code is not None:
                proved = await spend_code(request, account, given.code, now_ms)
            elif proved and given.passkey is not None:
                used = await prove_passkey(request, given.passkey.credential, challenge, now_ms)
                proved = used is not None and used != removing
            if not proved:
                slot.settle(failed_at=now_ms)
                await record_failure(request, address, now_ms)
                if state.confirm_failures.failed(session.id):
                    # A session that keeps guessing is ended, whatever addresses it names.
                    async with state.engine.begin() as conn:
                        await delete_session(conn, session.id)
                    raise HTTPException(status_code=401, detail=CONFIRM_ENDED)
                raise HTTPException(status_code=403, detail=FACTOR_REFUSED if by_proxy else refused)
        finally:
            slot.settle()
        state.confirm_failures.forget(session.id)
        async with state.engine.begin() as conn:
            await clear_failures(conn, address)
    return account, now_ms


@router.post("/api/account/password", status_code=204)
async def change_password(body: PasswordChange, request: Request) -> Response:
    session = session_of(request)
    account, now_ms = await confirm_owner(request, session, body.confirmation())
    problem = check_password(body.new_password, username=account.username)
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)
    password_hash = await hash_password(body.new_password)
    async with request.app.state.engine.begin() as conn:
        await set_password(conn, password_hash, now_ms)
        await clear_failures(conn, lockout_address(request))
        # Whoever else held a session may have been the reason for the change.
        await delete_sessions(conn, keep=session.id)
    return Response(status_code=204)


@router.post("/api/account/recovery-codes")
async def new_codes(body: Confirmation, request: Request) -> JSONResponse:
    session = session_of(request)
    _account, now_ms = await confirm_owner(request, session, body)
    codes = new_recovery_codes()
    async with request.app.state.engine.begin() as conn:
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], now_ms)
        await clear_failures(conn, lockout_address(request))
    return JSONResponse({"recovery_codes": codes})
