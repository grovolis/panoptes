"""Signing in and out, and the owner's own password and recovery codes."""

import asyncio
import hmac
import ipaddress
import logging
import unicodedata
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.guard import SIGN_IN_FIRST, clear_cookie, client_address, set_cookie
from panoptes.auth.codes import code_hash, looks_like_totp, new_recovery_codes
from panoptes.auth.passwords import check_password, hash_password, needs_rehash, verify_password
from panoptes.auth.sessions import CSRF_COOKIE, LIFETIME_MS, SESSION_COOKIE, new_token, token_hash
from panoptes.auth.throttle import GlobalLimit, after_failure, locked_for_ms
from panoptes.auth.totp import verify_code
from panoptes.store.auth import (
    Account,
    StoredSession,
    claim_totp_step,
    clear_failures,
    create_session,
    delete_session,
    delete_sessions,
    get_account,
    get_failures,
    get_username,
    recovery_codes_left,
    replace_password_hash,
    replace_recovery_codes,
    save_failures,
    set_password,
    setup_completed,
    use_recovery_code,
)

NOT_SET_UP = "Panoptes is not set up yet."
REFUSED = "The user name, password or code is not right."
CURRENT_REFUSED = "The current password is not right."

# Bounds well above any real value, so that an oversized body is refused before any work.
UserName = Annotated[str, StringConstraints(max_length=64)]
Password = Annotated[str, StringConstraints(max_length=1024)]
Code = Annotated[str, StringConstraints(max_length=64)]

logger = logging.getLogger(__name__)
router = APIRouter()


class SignIn(BaseModel):
    username: UserName
    password: Password
    code: Code


class PasswordChange(BaseModel):
    current_password: Password
    new_password: Password


class PasswordCheck(BaseModel):
    password: Password


def lockout_key(address: str) -> str:
    """What a client's failures are counted under: its IPv4 address, or its IPv6 /64 network.

    A single IPv6 client can use any address in its /64, so counting each address separately would
    give it as many free guesses as it likes. An IPv4-mapped address is the IPv4 client it is.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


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


def _signed_in(request: Request) -> StoredSession:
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


async def _spend(request: Request, account: Account, code: str, now_ms: int) -> bool:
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


@router.get("/api/auth/state")
async def auth_state(request: Request) -> JSONResponse:
    session: StoredSession | None = request.state.session
    async with request.app.state.engine.connect() as conn:
        has_account = await get_username(conn) is not None
        complete = await setup_completed(conn)
    cookie = request.cookies.get(CSRF_COOKIE)
    csrf = session.csrf if session is not None else cookie or new_token()
    response = JSONResponse(
        {
            "account": has_account,
            "signed_in": session is not None,
            "setup_complete": complete,
            "csrf": csrf,
        }
    )
    # A signed-out page needs a token to send with the sign-in, before there is a session.
    if session is None and not cookie:
        set_cookie(response, request, CSRF_COOKIE, csrf, max_age=None)
    return response


@router.post("/api/auth/sign-in")
async def sign_in(body: SignIn, request: Request) -> JSONResponse:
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
        slot = _GlobalSlot(state.global_limit, reserved=not spared)
        try:
            return await _sign_in(body, request, account, address, now_ms, slot)
        finally:
            slot.settle()


class _GlobalSlot:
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
    slot: _GlobalSlot,
) -> JSONResponse:
    state = request.app.state
    # A wrong user name still costs a hash, so that the time taken does not tell it apart.
    stored = account.password_hash if _same_name(body.username, account.username) else None
    # The code is spent only after the password is right, so that a guess cannot burn it.
    if not await verify_password(stored, body.password) or not await _spend(
        request, account, body.code, now_ms
    ):
        slot.settle(failed_at=now_ms)
        await record_failure(request, address, now_ms)
        raise HTTPException(status_code=401, detail=REFUSED)

    rehashed = await hash_password(body.password) if needs_rehash(account.password_hash) else None
    async with state.engine.begin() as conn:
        if rehashed is not None:
            await replace_password_hash(conn, rehashed)
        token, csrf = await open_session(conn, request, address, now_ms)
        left = await recovery_codes_left(conn)
    return signed_in(request, {"csrf": csrf, "recovery_codes_left": left}, token, address, now_ms)


async def open_session(
    conn: AsyncConnection, request: Request, address: str, now_ms: int
) -> tuple[str, str]:
    """A new session for whoever has just proved who they are, as its token and CSRF token."""
    token, csrf = new_token(), new_token()
    previous: StoredSession | None = request.state.session
    await clear_failures(conn, address)
    if previous is not None:
        await delete_session(conn, previous.id)
    await create_session(conn, token_hash(token), csrf, now_ms)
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
    session = _signed_in(request)
    async with request.app.state.engine.begin() as conn:
        await delete_session(conn, session.id)
    response = Response(status_code=204)
    clear_cookie(response, request, SESSION_COOKIE)
    return response


@router.post("/api/auth/sign-out-everywhere", status_code=204)
async def sign_out_everywhere(request: Request) -> Response:
    _signed_in(request)
    async with request.app.state.engine.begin() as conn:
        await delete_sessions(conn)
    response = Response(status_code=204)
    clear_cookie(response, request, SESSION_COOKIE)
    return response


async def _confirm_password(request: Request, password: str) -> tuple[Account, int]:
    """The account, once the signed-in owner has given its password again, and the time."""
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
        if not await verify_password(account.password_hash, password):
            # A stolen session must not make a free guess at the password.
            await record_failure(request, address, now_ms)
            raise HTTPException(status_code=403, detail=CURRENT_REFUSED)
    return account, now_ms


@router.post("/api/account/password", status_code=204)
async def change_password(body: PasswordChange, request: Request) -> Response:
    session = _signed_in(request)
    account, now_ms = await _confirm_password(request, body.current_password)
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
async def new_codes(body: PasswordCheck, request: Request) -> JSONResponse:
    _signed_in(request)
    _account, now_ms = await _confirm_password(request, body.password)
    codes = new_recovery_codes()
    async with request.app.state.engine.begin() as conn:
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], now_ms)
        await clear_failures(conn, lockout_address(request))
    return JSONResponse({"recovery_codes": codes})
