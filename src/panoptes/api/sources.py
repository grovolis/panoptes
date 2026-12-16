"""The sources Panoptes reads: the local Docker host, and the Home Assistant instances the owner
adds, each tested before it is added.

A Home Assistant token is write-only: it is sealed when it is given and never returned, and the
routes that take one read their own body, so that a refusal never repeats any part of it. A change
to a source applies to the open sources without a restart (see LiveSources).
"""

import ipaddress
import json
import re
from collections.abc import Hashable, Mapping
from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.datastructures import State

from panoptes.agent.keys import fingerprint
from panoptes.api.answers import remembered
from panoptes.api.params import choice, path_id, whole_number
from panoptes.api.settings import INVALID_REQUEST, INVALID_SETTINGS, MAX_FIELDS, read_body
from panoptes.crypto import SecretUnreadable
from panoptes.pipeline.redact import Redactor
from panoptes.sources.ha_client import check_connection
from panoptes.sources.local import TOKEN_UNREADABLE, URL_UNUSABLE, LiveSources
from panoptes.store import pipeline as store
from panoptes.store.lanes import MAX_LANE_HOURS
from panoptes.store.reach import read_reach
from panoptes.store.secrets import get_secret, has_secret
from panoptes.store.views import (
    SourceState,
    host_changes,
    picker_sources,
    read_lanes,
    source_states,
)

MAX_NAME = 60
MAX_NETWORK = 60
MAX_URL = 300
MAX_TOKEN = 1000
DEFAULT_NAME = "Home Assistant"

NO_SUCH_SOURCE = "No such source."
NAME = f"Must be 1 to {MAX_NAME} printable characters."
NAME_LOOKS_PRIVATE = (
    "This looks like an address or a secret, so it was not saved. Enter a name for the source."
)
NETWORK = f"Must be at most {MAX_NETWORK} printable characters, or empty for none."
URL = (
    f"Must be an http or https address of at most {MAX_URL} characters, with no user name, "
    "password, path, query or fragment."
)
TOKEN = f"Must be 1 to {MAX_TOKEN} ASCII letters, digits or symbols, with no spaces."
SWITCH = "Must be true or false."
HOURS = f"hours must be a whole number from 1 to {MAX_LANE_HOURS}."
_DAY_MS = 86_400_000
# The 30 days the hosts page can show, and a day more for a page whose midnight 29 days back is
# further than 30 days ago. What the hub keeps of them is bounded by `keep_runs_days`.
REACH_DAYS = 31
REACH_FROM = f"from_ms must be within the last {REACH_DAYS} days."
RATES = "rates must be 0 or 1."
NEEDED = "Needed."
NOT_USED_HERE = "Holds a field that is not used here."
# The key a refusal names for fields a route does not take, which are never named themselves,
# since a token pasted in the wrong place could arrive as a key.
UNKNOWN = "unknown"
LOCAL_FIXED = "Not used for the local Docker host, which is named after the host."
LOCAL_KEPT = (
    "The local Docker host is set by the hub's configuration, so it can be turned off but not "
    "removed."
)
REVOKE_INSTEAD = "Revoke this host instead, so that its agent refuses the token."
HOST_FIXED = "Not used for a Docker host; check its fingerprint again to change its address."
# A restored Home Assistant comes with no token.
TYPE_TOKEN = "Type its token to turn it on."  # noqa: S105  (a sentence)
WAITING = "This host is waiting for pairing, so it can be turned on only once it is paired."
NO_TOKEN = "Only a Home Assistant source has a token."  # noqa: S105  (a sentence)
NO_TEST = "Only a Home Assistant source has a connection test."
ALREADY_ADDED = "Home Assistant is already added. Change it on the Hosts page."
NAME_TAKEN = "Another host has this name."
URL_WATCHED = "Home Assistant at this address is already watched."
# Said of the token field.
ADDRESS_WITHOUT_IT = (
    "Needed with a new address: the token is sent only to the address it was entered for, and "
    "the two are tested together before they are saved."
)
WITHOUT_AN_ADDRESS = "Taken here only with a new address; replace the token on its own instead."

# A name or an IPv4 address, label by label; an IPv6 address comes in brackets and is checked on
# its own.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*", flags=re.ASCII)

router = APIRouter()


def refused(fields: dict[str, str]) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": INVALID_SETTINGS, "fields": fields})


async def json_object(request: Request) -> dict[str, Any]:
    try:
        parsed: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(parsed, dict) or len(parsed) > MAX_FIELDS:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return parsed


def _plain(text: str) -> bool:
    return not any(ch.isspace() or not ch.isprintable() for ch in text)


def ha_url(value: object) -> str | None:
    """The address as it is stored, in lower case and without a trailing slash, or None when it
    is not a base address. Anything that could carry a credential or a second address is refused
    rather than trimmed, since the token is sent to it."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    value = value.removesuffix("/")
    if not (0 < len(value) <= MAX_URL and value.isascii() and _plain(value)):
        return None
    try:
        parts = urlsplit(value)
        # Reading the port is what raises for one that is not a port.
        _ = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or "@" in parts.netloc
        or parts.path
        or "?" in value
        or "#" in value
        or not good_host(parts.netloc.rpartition(":")[0] if parts.port else parts.netloc)
    ):
        return None
    # The scheme decides whether the WebSocket, which carries the token, is encrypted.
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def good_host(host: str) -> bool:
    if host.startswith("[") and host.endswith("]"):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return False
        return True
    return _HOST.fullmatch(host) is not None


def _token(value: object) -> str | None:
    """The token, trimmed of what a paste leaves around it, or None when it is not one. It goes
    into a header, so it is printable ASCII without spaces."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not 0 < len(value) <= MAX_TOKEN:
        return None
    if not (value.isascii() and value.isprintable() and " " not in value):
        return None
    return value


def name_problem(value: object) -> str | None:
    if not isinstance(value, str):
        return NAME
    name = value.strip()
    if not (0 < len(name) <= MAX_NAME and name.isprintable()):
        return NAME
    # The name is stored unsealed and shown, so a token or an address pasted into it is refused.
    if Redactor().redact(name) != name:
        return NAME_LOOKS_PRIVATE
    return None


def network_of(value: object) -> tuple[str | None, str | None]:
    """The label as it is stored, or None for none, and the sentence for a value that is not one.
    Empty or null clears it."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, NETWORK
    network = value.strip()
    if not network:
        return None, None
    if len(network) > MAX_NETWORK or not network.isprintable():
        return None, NETWORK
    # Stored unsealed and shown beside the host, as a name is, so the same check holds.
    if Redactor().redact(network) != network:
        return None, NAME_LOOKS_PRIVATE
    return network, None


def _source_id(raw: str) -> int:
    return path_id(raw, NO_SUCH_SOURCE)


def _live(request: Request) -> LiveSources:
    live: LiveSources = request.app.state.live_sources
    return live


def _body(
    state: SourceState, url: object, token_set: bool, host: dict[str, Any] | None
) -> dict[str, Any]:
    home_assistant = state.kind == store.HA_KIND
    return {
        "id": state.id,
        "kind": state.kind,
        "name": state.name,
        "network": state.network,
        "enabled": state.enabled,
        "url": url if home_assistant and isinstance(url, str) else None,
        # Whether a token is stored, never the token.
        "token_set": token_set if home_assistant else None,
        "state": state.state,
        "error": state.error,
        "first_read_ms": state.first_read_ms,
        "host": host,
    }


def _host_body(host: store.HostConfig, docker_api: str | None) -> dict[str, Any]:
    """Where a Docker host's agent is and who it is: never its token."""
    if not host.paired:
        return {
            "state": "waiting",
            "address": None,
            "port": host.port,
            "fingerprint": None,
            "docker_api": None,
        }
    try:
        found = fingerprint(host.cert) if host.cert is not None else None
    except ValueError:
        found = None
    return {
        "state": "paired",
        "address": host.address,
        "port": host.port,
        "fingerprint": found,
        "docker_api": docker_api,
    }


async def _bodies(
    conn: AsyncConnection,
    now_ms: int,
    docker_apis: Mapping[int, str],
    only: int | None = None,
) -> list[Any]:
    urls = await store.ha_source_urls(conn)
    found = []
    for state in await source_states(conn, now_ms=now_ms, only=only):
        token_set = state.kind == store.HA_KIND and await has_secret(
            conn, store.ha_token_name(state.id)
        )
        host = None
        if state.kind == store.AGENT_KIND:
            config = await store.host_config(conn, state.id)
            if config is not None:
                host = _host_body(config, docker_apis.get(state.id))
        found.append(_body(state, urls.get(state.id), token_set, host))
    return found


async def one_source(request: Request, source_id: int, status_code: int = 200) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await _bodies(
            conn, request.app.state.clock(), request.app.state.docker_apis, source_id
        )
    if not found:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    return JSONResponse(status_code=status_code, content=found[0])


def docker_apis(state: State) -> Hashable:
    """Docker's API version each agent last gave, which the hub holds in memory alone."""
    found: Mapping[int, str] = state.docker_apis
    return tuple(sorted(found.items()))


@router.get("/api/sources")
@remembered(30, varies=docker_apis)
async def list_sources(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await _bodies(conn, request.app.state.clock(), request.app.state.docker_apis)
    return JSONResponse({"sources": found})


# Registered before the routes under /api/sources/{source_id}, which would otherwise take the path
# and answer that GET is not allowed.
@router.get("/api/sources/streams")
@remembered(30)
async def source_streams(request: Request) -> JSONResponse:
    """Every source with its streams, as the pages' pickers name them; with `rates=1`, each
    stream with its lines in the last hour too."""
    rates = choice(request, "rates", ("0", "1"), RATES) == "1"
    async with request.app.state.engine.connect() as conn:
        found = await picker_sources(conn, request.app.state.clock() if rates else None)
    return JSONResponse({"sources": [asdict(source) for source in found]})


@router.get("/api/sources/lanes")
@remembered(30)
async def source_lanes(request: Request) -> JSONResponse:
    hours = whole_number(request, "hours", 1, MAX_LANE_HOURS, HOURS)
    async with request.app.state.engine.connect() as conn:
        found = await read_lanes(
            conn,
            now_ms=request.app.state.clock(),
            hours=MAX_LANE_HOURS if hours is None else hours,
        )
    return JSONResponse(asdict(found))


@router.get("/api/sources/reach")
@remembered(30)
async def source_reach(request: Request) -> JSONResponse:
    """Each host's periods out of reach and its windows of maintenance since `from_ms`, which the
    page sends as its own midnight of the first day it shows, the last seven days unless sent."""
    now_ms: int = request.app.state.clock()
    from_ms = whole_number(request, "from_ms", now_ms - REACH_DAYS * _DAY_MS, now_ms, REACH_FROM)
    if from_ms is None:
        from_ms = now_ms - 7 * _DAY_MS
    async with request.app.state.engine.connect() as conn:
        found = await read_reach(conn, from_ms=from_ms, now_ms=now_ms)
    return JSONResponse(
        {"from_ms": from_ms, "now_ms": now_ms, "hosts": [asdict(host) for host in found]}
    )


def _address_and_token(
    body: dict[str, Any], problems: dict[str, str]
) -> tuple[str | None, str | None]:
    url = ha_url(body.get("url"))
    if url is None:
        problems["url"] = NEEDED if "url" not in body else URL
    token = _token(body.get("token"))
    if token is None:
        problems["token"] = NEEDED if "token" not in body else TOKEN
    return url, token


def _failed(part: str, sentence: str) -> JSONResponse:
    return JSONResponse({"outcome": "failed", "part": part, "sentence": sentence})


_PASSED = {"outcome": "passed", "part": None, "sentence": None}


@router.get("/api/sources/{source_id}/changes")
async def source_changes(source_id: str, request: Request) -> JSONResponse:
    """What changed in what the host runs over the last seven days, from the stored changes,
    and the services that went in them."""
    found_id = _source_id(source_id)
    async with request.app.state.engine.connect() as conn:
        found = await host_changes(conn, found_id, now_ms=request.app.state.clock())
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    return JSONResponse(
        {
            "changes": [
                {
                    "at_ms": c.at_ms,
                    "kind": c.kind,
                    "first": c.first,
                    "stream": asdict(c.stream),
                    "image": c.image,
                    "from": c.from_,
                    "to": c.to,
                }
                for c in found
            ]
        }
    )


@router.post("/api/sources/home-assistant/test")
async def try_home_assistant(request: Request) -> JSONResponse:
    """Test an address and a token as the owner types them, saving nothing."""
    body = await json_object(request)
    problems: dict[str, str] = {}
    if any(name not in ("url", "token") for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    url, token = _address_and_token(body, problems)
    if problems or url is None or token is None:
        return refused(problems)
    failure = await check_connection(url, token)
    if failure is not None:
        return _failed(failure.part, failure.sentence)
    return JSONResponse(_PASSED)


async def add_home_assistant(request: Request, *, sole: bool) -> JSONResponse:
    """Test the connection the body gives and, when it passes, add the source. With `sole`, as in
    the setup wizard, only while there is no Home Assistant source yet."""
    body = await json_object(request)
    problems: dict[str, str] = {}
    # The setup wizard does not ask for a network; it is set on the Hosts page.
    taken = ("name", "url", "token") if sole else ("name", "url", "token", "network")
    if any(name not in taken for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    raw_name = body.get("name", DEFAULT_NAME)
    if (problem := name_problem(raw_name)) is not None:
        problems["name"] = problem
    network, network_problem = network_of(body.get("network"))
    if network_problem is not None:
        problems["network"] = network_problem
    url, token = _address_and_token(body, problems)
    if problems or url is None or token is None:
        return refused(problems)
    state = request.app.state
    name = str(raw_name).strip()
    # Before the test, which can take a while, so that the answer is not long in coming.
    async with state.engine.connect() as conn:
        held = await _taken(conn, name=name, url=url)
        # After the address, so that a source another request adds between the two reads is
        # found here as well: the wizard is told that one is already added, whenever it came.
        if sole and await store.ha_source_urls(conn):
            raise HTTPException(status_code=409, detail=ALREADY_ADDED)
        if held:
            return refused(held)
    failure = await check_connection(url, token)
    if failure is not None:
        return JSONResponse(
            status_code=422, content={"detail": failure.sentence, "part": failure.part}
        )
    try:
        async with state.engine.begin() as conn:
            if sole:
                source_id = await store.add_sole_home_assistant_source(
                    conn, state.box, name=name, url=url, token=token, now_ms=state.clock()
                )
            else:
                source_id = await store.add_home_assistant_source(
                    conn,
                    state.box,
                    name=name,
                    url=url,
                    token=token,
                    now_ms=state.clock(),
                    network=network,
                    unique=True,
                )
    except store.NameTaken:
        return refused({"name": NAME_TAKEN})
    except store.AddressTaken:
        return refused({"url": URL_WATCHED})
    if source_id is None:
        raise HTTPException(status_code=409, detail=ALREADY_ADDED)
    await _live(request).changed(source_id)
    return await one_source(request, source_id, status_code=201)


async def _taken(
    conn: AsyncConnection, *, name: str | None, url: str | None, other_than: int | None = None
) -> dict[str, str]:
    """The fields another source already holds, checked again where each is written."""
    taken: dict[str, str] = {}
    if name is not None and await store.name_taken(conn, name, other_than=other_than):
        taken["name"] = NAME_TAKEN
    if url is not None and await store.ha_url_taken(conn, url, other_than=other_than):
        taken["url"] = URL_WATCHED
    return taken


@router.post("/api/sources/home-assistant")
async def create_home_assistant(request: Request) -> JSONResponse:
    # Any number of instances; the setup wizard's own route adds the first.
    return await add_home_assistant(request, sole=False)


@router.patch("/api/sources/{source_id}")
async def change_source(source_id: str, request: Request) -> JSONResponse:
    found_id = _source_id(source_id)
    changes = await json_object(request)
    async with request.app.state.engine.connect() as conn:
        found = await store.get_source(conn, found_id)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    local = found.kind == store.LOCAL_KIND
    agent = found.kind == store.AGENT_KIND
    problems: dict[str, str] = {}
    url: str | None = None
    token: str | None = None
    network: str | None = None
    for name, value in changes.items():
        if name not in ("name", "enabled", "network", "url", "token"):
            problems[UNKNOWN] = NOT_USED_HERE
        elif name == "enabled":
            if not isinstance(value, bool):
                problems[name] = SWITCH
        elif name == "network":
            network, problem = network_of(value)
            if problem is not None:
                problems[name] = problem
        elif local:
            problems[name] = LOCAL_FIXED
        elif name == "name":
            if (problem := name_problem(value)) is not None:
                problems[name] = problem
        elif agent:
            problems[name] = HOST_FIXED
        elif name == "url":
            if (url := ha_url(value)) is None:
                problems[name] = URL
        elif (token := _token(value)) is None:
            problems[name] = TOKEN
    if not (local or agent) and "token" not in problems:
        # The stored token never goes to an address it was not entered for.
        if "url" in changes and "token" not in changes:
            problems["token"] = ADDRESS_WITHOUT_IT
        elif "token" in changes and "url" not in changes:
            problems["token"] = WITHOUT_AN_ADDRESS
    if problems:
        return refused(problems)
    if agent and changes.get("enabled") is True:
        async with request.app.state.engine.connect() as conn:
            host = await store.host_config(conn, found_id)
        if host is None or not host.paired:
            # Turned on, it would be opened without an agent to read, or a certificate to trust.
            raise HTTPException(status_code=409, detail=WAITING)
    if found.kind == store.HA_KIND and not found.enabled and changes.get("enabled") is True:
        async with request.app.state.engine.connect() as conn:
            token_set = await has_secret(conn, store.ha_token_name(found_id))
        if not token_set and token is None:
            # Turned on, it would be opened only to fail for want of a token.
            raise HTTPException(status_code=409, detail=TYPE_TOKEN)
    state = request.app.state
    new_name = changes["name"].strip() if "name" in changes else None
    async with state.engine.connect() as conn:
        if held := await _taken(conn, name=new_name, url=url, other_than=found_id):
            return refused(held)
    if url is not None and token is not None:
        failure = await check_connection(url, token)
        if failure is not None:
            return JSONResponse(
                status_code=422, content={"detail": failure.sentence, "part": failure.part}
            )
    try:
        async with state.engine.begin() as conn:
            if new_name is not None:
                await store.rename_source(conn, found_id, new_name, unique=True)
            if "network" in changes:
                await store.set_source_network(conn, found_id, network)
            if url is not None and token is not None:
                await store.set_ha_url(conn, found_id, url, unique=True)
                await store.replace_ha_token(conn, state.box, found_id, token, state.clock())
            # After the token, which turns a restored source on as the file had it, so that what
            # the owner asks for in the same request wins.
            if "enabled" in changes:
                await store.set_source_enabled(conn, found_id, changes["enabled"], state.clock())
    except store.NameTaken:
        return refused({"name": NAME_TAKEN})
    except store.AddressTaken:
        return refused({"url": URL_WATCHED})
    if "enabled" in changes or url is not None:
        await _live(request).changed(found_id)
    return await one_source(request, found_id)


@router.put("/api/sources/{source_id}/token")
async def set_token(source_id: str, request: Request) -> JSONResponse:
    found_id = _source_id(source_id)
    # Read before the source is looked up, so that the body is always consumed the same way.
    body = await json_object(request)
    async with request.app.state.engine.connect() as conn:
        found = await store.get_source(conn, found_id)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    if found.kind != store.HA_KIND:
        raise HTTPException(status_code=422, detail=NO_TOKEN)
    token = _token(body.get("token"))
    if set(body) != {"token"} or token is None:
        # Never the value, which may be a real token typed into the wrong place.
        problems = {UNKNOWN: NOT_USED_HERE} if set(body) - {"token"} else {}
        if token is None:
            problems["token"] = NEEDED if "token" not in body else TOKEN
        return refused(problems)
    state = request.app.state
    async with state.engine.begin() as conn:
        replaced = await store.replace_ha_token(conn, state.box, found_id, token, state.clock())
    if not replaced:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    await _live(request).changed(found_id)
    return JSONResponse({"token_set": True})


@router.post("/api/sources/{source_id}/test")
async def test_source(source_id: str, request: Request) -> JSONResponse:
    # Only ever the stored pair: an address and a token are changed together, tested first.
    found_id = _source_id(source_id)
    state = request.app.state
    async with state.engine.connect() as conn:
        found = await store.get_source(conn, found_id)
        if found is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
        if found.kind != store.HA_KIND:
            raise HTTPException(status_code=422, detail=NO_TEST)
        try:
            token = await get_secret(conn, state.box, store.ha_token_name(found_id))
        except SecretUnreadable:
            token = None
    if token is None:
        return _failed("token", TOKEN_UNREADABLE)
    url = ha_url(found.url)
    if url is None:
        return _failed("url", URL_UNUSABLE)
    failure = await check_connection(url, token)
    if failure is not None:
        return _failed(failure.part, failure.sentence)
    return JSONResponse(_PASSED)


@router.delete("/api/sources/{source_id}")
async def delete_source(source_id: str, request: Request) -> Response:
    found_id = _source_id(source_id)
    state = request.app.state
    try:
        async with state.engine.begin() as conn:
            host = await store.host_config(conn, found_id)
            # Only revoking tells a paired host's agent to refuse the token from now on.
            if host is not None and host.paired:
                raise HTTPException(status_code=409, detail=REVOKE_INSTEAD)
            removed = await store.remove_source(conn, found_id)
    except store.SourceKept:
        raise HTTPException(status_code=409, detail=LOCAL_KEPT) from None
    if not removed:
        raise HTTPException(status_code=404, detail=NO_SUCH_SOURCE)
    if host is not None:
        state.pending_certificates.forget(found_id)
        state.docker_apis.pop(found_id, None)
    await _live(request).changed(found_id)
    return Response(status_code=204)
