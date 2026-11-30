"""Docker hosts read through an agent: added waiting for pairing with a Compose snippet that holds
their token, paired by the fingerprint of the certificate the hub reads from the agent, pinned
again when that certificate changes, and revoked.

The token is shown only inside the snippet of a host not yet paired. A certificate is trusted
only as the hub read it: the browser names a fingerprint, and the hub pins the certificate it
holds with that fingerprint, so that nothing the browser sends is taken as a certificate.
"""

import logging
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from panoptes.agent.keys import fingerprint
from panoptes.agent.protocol import AGENT_PORT
from panoptes.agent.snippet import agent_snippet
from panoptes.api.auth import CONFIRM_REFUSED, NOT_VALID, Confirmation, confirm_owner, session_of
from panoptes.api.params import path_id
from panoptes.api.sources import (
    NEEDED,
    NOT_USED_HERE,
    UNKNOWN,
    good_host,
    json_object,
    name_problem,
    network_of,
    one_source,
    refused,
)
from panoptes.crypto import SecretUnreadable
from panoptes.sources.agent_client import hello, read_certificate, revoke
from panoptes.sources.base import SourceUnreachable
from panoptes.sources.local import AGENT_UNREADABLE, LiveSources
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret
from panoptes.store.settings import get_pipeline_settings

logger = logging.getLogger(__name__)

MAX_ADDRESS = 253
# The fingerprint as the hub writes it is 103 characters; anything much longer is not one.
MAX_FINGERPRINT = 128
_DAY_MS = 24 * 60 * 60 * 1000

NO_SUCH_HOST = "No such host."
CONFIRM_TO_MOVE = (
    "This host is paired at another address. Confirm with your password and a code or a passkey "
    "to move it."
)
_CONFIRMATION = ("password", "code", "passkey")
PORT = "Must be a whole number from 1 to 65535."
ADDRESS = (
    f"Must be a host name, an IPv4 address or an IPv6 address in brackets, of at most "
    f"{MAX_ADDRESS} characters, with no scheme, port, path or user name."
)
FINGERPRINT = "Must be the fingerprint the hub showed for this host."
PAIRED_ALREADY = (
    "This host is paired, so its snippet, which holds its token, is not shown again. Revoke it "
    "and add it again for a new one."
)
NOT_HELD = (
    "This is not the fingerprint the hub read for this host in the last 10 minutes. Check the "
    "fingerprint again."
)

router = APIRouter()


@dataclass(frozen=True)
class _Held:
    address: str
    cert_pem: str
    read_ms: int


class PendingCertificates:
    """The certificates read for each host's fingerprint, held in memory for a while, so that a
    pin takes one the hub read itself. Only a host's latest few reads are kept, so that asking
    again and again cannot grow it."""

    HOLD_MS = 10 * 60 * 1000
    PER_HOST = 4

    def __init__(self) -> None:
        self._held: dict[int, OrderedDict[str, _Held]] = {}

    def hold(self, source_id: int, address: str, cert_pem: str, now_ms: int) -> str:
        found = fingerprint(cert_pem)
        held = self._held.setdefault(source_id, OrderedDict())
        held.pop(found, None)
        held[found] = _Held(address, cert_pem, now_ms)
        while len(held) > self.PER_HOST:
            held.popitem(last=False)
        return found

    def take(self, source_id: int, found: str, now_ms: int) -> tuple[str, str] | None:
        """The address and certificate held under the fingerprint, while the hold lasts."""
        host = self._held.get(source_id)
        held = host.get(found) if host is not None else None
        if held is None or now_ms - held.read_ms > self.HOLD_MS:
            return None
        return held.address, held.cert_pem

    def forget(self, source_id: int) -> None:
        self._held.pop(source_id, None)


def agent_address(value: object) -> str | None:
    """The address as it is stored, in lower case, or None when it is not one. A scheme, port,
    path or user name is refused rather than trimmed, since the token is sent to it."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not (0 < len(value) <= MAX_ADDRESS and value.isascii() and good_host(value)):
        return None
    return value.lower()


def agent_port(value: object) -> int | None:
    if type(value) is not int or not 1 <= value <= 65_535:
        return None
    return value


async def _host(request: Request, raw_id: str) -> store.HostConfig:
    source_id = path_id(raw_id, NO_SUCH_HOST)
    async with request.app.state.engine.connect() as conn:
        host = await store.host_config(conn, source_id)
    if host is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_HOST)
    return host


async def _token(request: Request, source_id: int) -> str | None:
    state = request.app.state
    async with state.engine.connect() as conn:
        try:
            return await get_secret(conn, state.box, store.agent_token_name(source_id))
        except SecretUnreadable:
            return None


def _pending(request: Request) -> PendingCertificates:
    pending: PendingCertificates = request.app.state.pending_certificates
    return pending


def _live(request: Request) -> LiveSources:
    live: LiveSources = request.app.state.live_sources
    return live


@router.post("/api/sources/hosts")
async def add_host(request: Request) -> JSONResponse:
    body = await json_object(request)
    problems: dict[str, str] = {}
    if any(name not in ("name", "port", "network") for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    if "name" not in body:
        problems["name"] = NEEDED
    elif (problem := name_problem(body["name"])) is not None:
        problems["name"] = problem
    port = agent_port(body.get("port", AGENT_PORT))
    if port is None:
        problems["port"] = PORT
    network, network_problem = network_of(body.get("network"))
    if network_problem is not None:
        problems["network"] = network_problem
    if problems or port is None:
        return refused(problems)
    name = str(body["name"]).strip()
    state = request.app.state
    async with state.engine.begin() as conn:
        source_id, token = await store.add_pending_host(
            conn, state.box, name, port, state.clock(), network=network
        )
    # Turned off until it is paired, so there is nothing to open yet; told all the same, as every
    # change is.
    await _live(request).changed(source_id)
    return JSONResponse(
        status_code=201,
        content={"id": source_id, "snippet": agent_snippet(name, port, token, state.image)},
    )


@router.get("/api/sources/hosts/{source_id}/snippet")
async def show_snippet(source_id: str, request: Request) -> JSONResponse:
    host = await _host(request, source_id)
    if host.paired:
        raise HTTPException(status_code=409, detail=PAIRED_ALREADY)
    token = await _token(request, host.id)
    if token is None or host.port is None:
        raise HTTPException(status_code=409, detail=AGENT_UNREADABLE)
    return JSONResponse(
        {"snippet": agent_snippet(host.name, host.port, token, request.app.state.image)}
    )


@router.post("/api/sources/hosts/{source_id}/fingerprint")
async def read_fingerprint(source_id: str, request: Request) -> JSONResponse:
    # Read before the host is looked up, so that the body is always consumed the same way.
    body = await json_object(request)
    host = await _host(request, source_id)
    problems: dict[str, str] = {}
    if any(name != "address" for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    address = agent_address(body.get("address"))
    if address is None:
        problems["address"] = NEEDED if "address" not in body else ADDRESS
    if problems or address is None:
        return refused(problems)
    if host.port is None:
        raise HTTPException(status_code=409, detail=AGENT_UNREADABLE)
    try:
        cert_pem = await read_certificate(address, host.port)
    except SourceUnreachable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    held = _pending(request).hold(host.id, address, cert_pem, request.app.state.clock())
    return JSONResponse({"fingerprint": held})


@router.post("/api/sources/hosts/{source_id}/pin")
async def pin(source_id: str, request: Request) -> JSONResponse:
    # Read before the host is looked up, so that the body is always consumed the same way.
    body = await json_object(request)
    host = await _host(request, source_id)
    problems: dict[str, str] = {}
    if any(name != "fingerprint" and name not in _CONFIRMATION for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    named = body.get("fingerprint")
    if not (isinstance(named, str) and named.startswith("SHA256:")) or len(named) > MAX_FINGERPRINT:
        problems["fingerprint"] = NEEDED if "fingerprint" not in body else FINGERPRINT
    if problems or not isinstance(named, str):
        return refused(problems)
    state = request.app.state
    held = _pending(request).take(host.id, named, state.clock())
    if held is None:
        raise HTTPException(status_code=409, detail=NOT_HELD)
    address, cert_pem = held
    if host.paired and host.address is not None and address != host.address:
        # Pinning sends the host's token to the agent at the new address, so moving a paired host
        # is confirmed as a change to the account is: a stolen session must not be able to name
        # its own address and receive the token.
        await _confirm_move(request, body)
    token = await _token(request, host.id)
    if token is None or host.port is None:
        raise HTTPException(status_code=409, detail=AGENT_UNREADABLE)
    # Before anything is saved, so that a pin the agent would refuse is never kept.
    try:
        greeting = await hello(address, host.port, cert_pem, token)
    except SourceUnreachable as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    now_ms = state.clock()
    async with state.engine.begin() as conn:
        learning_days = (await get_pipeline_settings(conn)).learning_days
        pinned = await store.pin_host(
            conn, host.id, address, cert_pem, now_ms, now_ms + learning_days * _DAY_MS
        )
        # The hello over this pin has just answered, so a changed certificate's sentence is over.
        if pinned:
            await store.mark_reachable(conn, host.id, now_ms)
    if not pinned:
        raise HTTPException(status_code=404, detail=NO_SUCH_HOST)
    _pending(request).forget(host.id)
    if greeting.docker_api is not None:
        state.docker_apis[host.id] = greeting.docker_api
    await _live(request).changed(host.id)
    return await one_source(request, host.id)


async def _confirm_move(request: Request, body: dict[str, object]) -> None:
    given = {name: body[name] for name in _CONFIRMATION if name in body}
    if not given:
        raise HTTPException(status_code=403, detail=CONFIRM_TO_MOVE)
    try:
        confirmation = Confirmation.model_validate(given)
    except ValidationError:
        raise HTTPException(status_code=422, detail=NOT_VALID) from None
    await confirm_owner(
        request, session_of(request), confirmation, with_factor=True, refused=CONFIRM_REFUSED
    )


@router.post("/api/sources/hosts/{source_id}/revoke")
async def revoke_host(source_id: str, request: Request) -> JSONResponse:
    host = await _host(request, source_id)
    told = False
    token = await _token(request, host.id)
    if host.paired and host.address and host.port and host.cert and token:
        # Whatever went wrong, the host is removed, and the page asks the owner to stop the
        # agent's container instead.
        try:
            told = await revoke(host.address, host.port, host.cert, token)
        except Exception as exc:
            logger.warning(
                "Host %d could not be told of its revocation (%s).", host.id, type(exc).__name__
            )
    async with request.app.state.engine.begin() as conn:
        removed = await store.remove_source(conn, host.id)
    if not removed:
        raise HTTPException(status_code=404, detail=NO_SUCH_HOST)
    _pending(request).forget(host.id)
    request.app.state.docker_apis.pop(host.id, None)
    await _live(request).changed(host.id)
    return JSONResponse({"agent_told": told})
