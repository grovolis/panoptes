"""The first-start wizard: the account and its second factor, then a configuration restored from
a file or the local Docker host and Home Assistant, and done.

The account is written only once its second factor is confirmed, so that a wizard abandoned after
the password leaves nothing behind: until then the step is held in memory, under a cookie of its
own, and a restarted hub has forgotten it.
"""

import hmac
import logging
import unicodedata
from dataclasses import asdict, dataclass, replace
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictStr, StringConstraints
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.api.auth import (
    Code,
    Password,
    lockout_address,
    open_session,
    record_failure,
    serialised,
    signed_in,
    too_many_attempts,
)
from panoptes.api.guard import clear_cookie, set_cookie
from panoptes.api.sources import add_home_assistant
from panoptes.auth.codes import code_hash, new_recovery_codes, normalise_code
from panoptes.auth.passwords import check_password, hash_password
from panoptes.auth.sessions import SETUP_COOKIE, new_token, token_hash
from panoptes.auth.throttle import locked_for_ms
from panoptes.auth.totp import new_secret, provisioning_uri, qr_data_uri, verify_code
from panoptes.rebuild.document import ALREADY_IN_USE, DocumentRefused, Problem, read_document
from panoptes.rebuild.restore import (
    NotFresh,
    destinations,
    is_fresh,
    needs,
    planned,
    restore_sources,
)
from panoptes.sources.local import LiveSources
from panoptes.store.auth import (
    create_account,
    get_failures,
    get_username,
    mark_setup_completed,
    replace_recovery_codes,
    setup_completed,
)
from panoptes.store.pipeline import LocalSource, get_local_source, set_source_enabled

ALREADY_SET_UP = "Panoptes is already set up."
WRONG_SETUP_CODE = "That setup code is not right. The hub prints it in its log when it starts."
BAD_USERNAME = "Choose a user name of 1 to 64 characters."
EXPIRED = "This setup has expired. Start again."
WRONG_CODE = "That code is not right. Check the time on your phone and try the newest code."
NO_LOCAL_DOCKER = "There is no local Docker host to watch. Set PANOPTES_DOCKER_HOST and restart."

MAX_PENDING = 16
PENDING_MS = 30 * 60_000
MAX_WRONG_CODES = 5
_COOKIE_SECONDS = PENDING_MS // 1000
MAX_USERNAME = 64

logger = logging.getLogger(__name__)
router = APIRouter()


@dataclass
class PendingSetup:
    username: str
    password_hash: str
    totp_secret: str
    created_ms: int
    wrong_codes: int = 0


class PendingSetups:
    """Setups waiting for their second factor, by the hash of their cookie's token."""

    def __init__(self) -> None:
        # In the order they were added, so that the oldest is the first.
        self._setups: dict[str, PendingSetup] = {}

    def __len__(self) -> int:
        return len(self._setups)

    def _expired(self, pending: PendingSetup, now_ms: int) -> bool:
        return now_ms - pending.created_ms >= PENDING_MS

    def add(self, token_hash: str, pending: PendingSetup, now_ms: int) -> None:
        for key in [k for k, p in self._setups.items() if self._expired(p, now_ms)]:
            del self._setups[key]
        # Each start needs the setup code, so only its holder can fill these places.
        while len(self._setups) >= MAX_PENDING:
            del self._setups[next(iter(self._setups))]
        self._setups[token_hash] = pending

    def get(self, token_hash: str, now_ms: int) -> PendingSetup | None:
        pending = self._setups.get(token_hash)
        if pending is not None and self._expired(pending, now_ms):
            self.discard(token_hash)
            return None
        return pending

    def discard(self, token_hash: str) -> None:
        self._setups.pop(token_hash, None)


async def announce_setup(engine: AsyncEngine, setup_code: str) -> None:
    """Log the setup code while there is no account: whoever can read the hub's log owns it."""
    async with engine.connect() as conn:
        if await get_username(conn) is not None:
            return
    # Never below the level the log shows, so that the code is printed however quiet it is set.
    logger.log(
        max(logging.WARNING, logger.getEffectiveLevel()),
        "Panoptes is not set up yet. Open the web app and enter the setup code %s.",
        setup_code,
    )


async def _not_set_up(request: Request) -> None:
    # A dependency rather than a check in the route, so that it runs before the body is validated.
    async with request.app.state.engine.connect() as conn:
        if await get_username(conn) is not None:
            raise HTTPException(status_code=409, detail=ALREADY_SET_UP)


NotSetUp = Depends(_not_set_up)


class SetupAccount(BaseModel):
    setup_code: Code
    # Surrounding spaces are stripped before the name's own limit is applied.
    username: Annotated[str, StringConstraints(max_length=1024)]
    password: Password


class SecondFactor(BaseModel):
    code: Code


class Watch(BaseModel):
    watch: StrictBool


def _username(given: str) -> str | None:
    name = given.strip()
    if not 1 <= len(name) <= MAX_USERNAME:
        return None
    # Control and formatting characters, such as a line break or a right-to-left override,
    # would make the name read differently wherever it is shown.
    if any(unicodedata.category(c).startswith("C") for c in name):
        return None
    return name


def _right_setup_code(request: Request, given: str) -> bool:
    expected: str = request.app.state.setup_code
    return hmac.compare_digest(normalise_code(given).encode(), normalise_code(expected).encode())


async def _check_lockout(request: Request, address: str, now_ms: int) -> None:
    async with request.app.state.engine.connect() as conn:
        failures = await get_failures(conn, address)
    wait_ms = locked_for_ms(failures, now_ms)
    if wait_ms:
        raise too_many_attempts(wait_ms)


@router.post("/api/setup/account", dependencies=[NotSetUp])
async def setup_account(body: SetupAccount, request: Request) -> JSONResponse:
    state = request.app.state
    address = lockout_address(request)
    async with serialised(request, address):
        now_ms: int = state.clock()
        await _check_lockout(request, address, now_ms)
        if not _right_setup_code(request, body.setup_code):
            await record_failure(request, address, now_ms)
            raise HTTPException(status_code=403, detail=WRONG_SETUP_CODE)
    username = _username(body.username)
    if username is None:
        raise HTTPException(status_code=422, detail=BAD_USERNAME)
    problem = check_password(body.password, username=username)
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)
    password_hash = await hash_password(body.password)
    secret = new_secret()
    token = new_token()
    setups: PendingSetups = state.pending_setups
    # Starting again from the same browser replaces its own earlier start.
    setups.discard(token_hash(request.cookies.get(SETUP_COOKIE, "")))
    setups.add(token_hash(token), PendingSetup(username, password_hash, secret, now_ms), now_ms)
    uri = provisioning_uri(secret, username)
    response = JSONResponse({"secret": secret, "uri": uri, "qr": qr_data_uri(uri)})
    set_cookie(response, request, SETUP_COOKIE, token, max_age=_COOKIE_SECONDS)
    return response


def _setup_over(request: Request, status: int, detail: str) -> JSONResponse:
    # The setup this cookie names is gone, so the browser need not keep sending it.
    response = JSONResponse(status_code=status, content={"detail": detail})
    clear_cookie(response, request, SETUP_COOKIE)
    return response


@router.post("/api/setup/second-factor", dependencies=[NotSetUp])
async def setup_second_factor(body: SecondFactor, request: Request) -> JSONResponse:
    state = request.app.state
    address = lockout_address(request)
    setups: PendingSetups = state.pending_setups
    key = token_hash(request.cookies.get(SETUP_COOKIE, ""))
    async with serialised(request, address):
        now_ms: int = state.clock()
        await _check_lockout(request, address, now_ms)
        pending = setups.get(key, now_ms)
        if pending is None:
            raise HTTPException(status_code=410, detail=EXPIRED)
        step = verify_code(pending.totp_secret, body.code, now_ms=now_ms, last_step=None)
        if step is None:
            pending.wrong_codes += 1
            await record_failure(request, address, now_ms)
            if pending.wrong_codes >= MAX_WRONG_CODES:
                setups.discard(key)
                return _setup_over(request, 410, EXPIRED)
            raise HTTPException(status_code=422, detail=WRONG_CODE)
        # Taken before anything is awaited, so that a second request with the same cookie
        # cannot also finish it.
        setups.discard(key)
    codes = new_recovery_codes()
    async with state.engine.begin() as conn:
        created = await create_account(
            conn,
            state.box,
            username=pending.username,
            password_hash=pending.password_hash,
            totp_secret=pending.totp_secret,
            totp_step=step,
            now_ms=now_ms,
        )
        if created:
            await replace_recovery_codes(conn, [code_hash(code) for code in codes], now_ms)
            token, csrf = await open_session(conn, request, address, now_ms)
    if not created:
        # Another setup finished first.
        return _setup_over(request, 409, ALREADY_SET_UP)
    response = signed_in(request, {"recovery_codes": codes, "csrf": csrf}, token, address, now_ms)
    clear_cookie(response, request, SETUP_COOKIE)
    return response


def _docker_body(source: LocalSource | None) -> dict[str, object]:
    if source is None:
        return {
            "configured": False,
            "name": None,
            "watching": False,
            "reachable": None,
            "containers": 0,
            "error": None,
        }
    if source.unreachable_since_ms is not None:
        reachable: bool | None = False
    elif source.last_ok_ms is not None:
        reachable = True
    else:
        reachable = None
    return {
        "configured": True,
        "name": source.name,
        "watching": source.enabled,
        "reachable": reachable,
        "containers": source.containers,
        "error": source.last_error if reachable is False else None,
    }


@router.get("/api/setup/docker")
async def docker_step(request: Request) -> JSONResponse:
    # The database only: what the last pass found, so that the page never waits on Docker.
    source = None
    if request.app.state.docker_host is not None:
        async with request.app.state.engine.connect() as conn:
            source = await get_local_source(conn)
    return JSONResponse(_docker_body(source))


@router.post("/api/setup/docker")
async def watch_docker(body: Watch, request: Request) -> JSONResponse:
    async with request.app.state.engine.begin() as conn:
        # A row left by a start that watched Docker counts for nothing once the setting is off.
        source = await get_local_source(conn) if request.app.state.docker_host is not None else None
        if source is None:
            raise HTTPException(status_code=409, detail=NO_LOCAL_DOCKER)
        await set_source_enabled(conn, source.id, body.watch, request.app.state.clock())
        source = await get_local_source(conn)
    return JSONResponse(_docker_body(source))


@router.post("/api/setup/home-assistant")
async def add_home_assistant_step(request: Request) -> JSONResponse:
    # One instance, as the spec's audience runs; a second is for the API.
    return await add_home_assistant(request, sole=True)


@router.post("/api/setup/home-assistant/skip", status_code=204)
async def skip_home_assistant() -> Response:
    # Nothing is kept: the steps are the web app's, and Settings adds Home Assistant at any time.
    return Response(status_code=204)


@router.post("/api/setup/finish", status_code=204)
async def finish(request: Request) -> Response:
    state = request.app.state
    async with state.engine.begin() as conn:
        await mark_setup_completed(conn, state.clock())
    return Response(status_code=204)


class RestoreFile(BaseModel):
    # The file's own size is checked by `read_document`, and the guard bounds the body.
    text: StrictStr


def _problems(problems: tuple[Problem, ...]) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"problems": [{"place": p.place, "sentence": p.sentence} for p in problems]},
    )


async def _fresh(request: Request) -> None:
    async with request.app.state.engine.connect() as conn:
        if not await is_fresh(conn):
            raise HTTPException(status_code=409, detail=ALREADY_IN_USE)


Fresh = Depends(_fresh)


@router.post("/api/setup/restore/check", dependencies=[Fresh])
async def check_restore(body: RestoreFile, request: Request) -> JSONResponse:
    try:
        document = read_document(body.text)
    except DocumentRefused as refused:
        return _problems(refused.problems)
    async with request.app.state.engine.connect() as conn:
        summary = await planned(conn, document)
    return JSONResponse({"summary": asdict(summary)})


@router.post("/api/setup/restore", dependencies=[Fresh])
async def write_restore(body: RestoreFile, request: Request) -> JSONResponse:
    state = request.app.state
    try:
        document = read_document(body.text)
    except DocumentRefused as refused:
        return _problems(refused.problems)
    try:
        async with state.engine.connect() as conn, conn.begin():
            summary, written = await restore_sources(conn, state.box, document, state.clock())
    except NotFresh:
        # Another restore, or something added, between the check and the write.
        raise HTTPException(status_code=409, detail=ALREADY_IN_USE) from None
    except DocumentRefused as refused:
        return _problems(refused.problems)
    live: LiveSources = state.live_sources
    for source_id in written:
        await live.changed(source_id)
    async with state.engine.connect() as conn:
        found = await needs(conn)
    summary = replace(summary, addresses=destinations(document))
    return JSONResponse({"summary": asdict(summary), "needs": [asdict(n) for n in found]})


@router.get("/api/setup/restore/needs")
async def restore_needs(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        # Read after the restore too, and after a reload, until the wizard is finished.
        if await setup_completed(conn):
            raise HTTPException(status_code=409, detail=ALREADY_IN_USE)
        found = await needs(conn)
    return JSONResponse({"needs": [asdict(n) for n in found]})
