"""The notification settings and the channels notifications go to.

A channel's address is write-only: it is sealed when it is given and never returned, and the
routes that take one read their own body, so that a refusal never repeats any part of it.
"""

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError

from panoptes.api.params import path_id
from panoptes.api.settings import (
    INVALID_REQUEST,
    INVALID_SETTINGS,
    MAX_FIELDS,
    MAX_KEY_ECHOED,
    read_body,
)
from panoptes.crypto import SecretUnreadable
from panoptes.notify import webpush
from panoptes.notify.addresses import (
    ADDRESS,
    MAX_EMAIL,
    MAX_PASSWORD,
    MAX_PUSHOVER,
    MAX_SENDER_NAME,
    MAX_USERNAME,
    EmailForm,
    PushoverForm,
    check_url,
    email_url,
    pushover_url,
)
from panoptes.notify.courier import send_test
from panoptes.store.model import get_model_settings
from panoptes.store.notify import (
    KIND,
    KINDS,
    MAX_NAME,
    NAME,
    SWITCH,
    WEBPUSH,
    Assignment,
    Channel,
    DeliveryRow,
    NotificationSettings,
    add_browser,
    add_channel,
    channel_problems,
    channel_url,
    channels_with_address,
    get_channel,
    get_notification_settings,
    list_channels,
    recent_deliveries,
    remove_channel,
    replace_address,
    secret_name,
    server_key,
    set_notification_settings,
    update_channel,
)
from panoptes.store.secrets import has_secret
from panoptes.store.settings import InvalidSettings

NO_SUCH_CHANNEL = "No such channel."
# A restored channel comes with no address.
TYPE_ADDRESS = "Type its address to turn it on."
BROWSER_ADDRESS = (
    "A browser's address comes from the browser. Turn notifications on again on that device."
)
BROWSER_NAME = f"Must be 1 to {MAX_NAME} printable characters, or left out."
# The contact a push service is given where the page that subscribed was not served over https,
# which only a browser on the hub's own machine can do.
LOCAL_SUBJECT = "mailto:owner@panoptes.invalid"
NEEDED = "Needed for this kind of channel."
NOT_USED = "Not used for this kind of channel."
AN_OBJECT = "Must be an object."
NOT_IN_THE_FORM = "Holds a field that is not part of the form."
# The key a refusal names for fields a route does not take, which are never named themselves,
# since an address pasted in the wrong place could arrive as a key.
UNKNOWN = "unknown"
NOT_USED_HERE = "Holds a field that is not used here."
PASSWORD_WITHOUT_USERNAME = "A password needs a user name."  # noqa: S105  (a sentence)
# The field that carries each kind's address.
ADDRESS_FIELD = {"email": "email", "pushover": "pushover", "apprise": "url"}
_REQUIRED = {"name": NAME, "kind": KIND, "alerts": SWITCH, "digest": SWITCH, "notices": SWITCH}
_OPTIONAL = ("enabled",)
_TOKEN = f"Must be 1 to {MAX_PUSHOVER} letters, digits or symbols, with no spaces."
_FORM_SENTENCES = {
    "email": {
        "host": "Must be a host name or an IP address.",
        "port": "Must be a whole number from 1 to 65535.",
        "security": "Must be starttls, ssl or none.",
        "username": f"Must be at most {MAX_USERNAME} printable characters.",
        "password": f"Must be at most {MAX_PASSWORD} printable characters.",
        "sender": f"Must be an email address of at most {MAX_EMAIL} characters.",
        "recipient": f"Must be an email address of at most {MAX_EMAIL} characters.",
        "sender_name": (
            f"Must be at most {MAX_SENDER_NAME} letters, digits, spaces and . , - _ ( ) & ! /, "
            "with no space at the start or end or two in a row, and nothing that looks like a "
            "secret."
        ),
    },
    "pushover": {
        "user_key": _TOKEN,
        "app_token": _TOKEN,
        "device": f"{_TOKEN[:-1]}, or null.",
        "priority": "Must be a whole number from -2 to 2.",
    },
}
_FORMS: dict[str, TypeAdapter[Any]] = {
    "email": TypeAdapter(EmailForm),
    "pushover": TypeAdapter(PushoverForm),
}

router = APIRouter()


def _refused(fields: dict[str, str]) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": INVALID_SETTINGS, "fields": fields})


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        parsed: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(parsed, dict) or len(parsed) > MAX_FIELDS:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return parsed


def _channel_id(raw: str) -> int:
    return path_id(raw, NO_SUCH_CHANNEL)


def _channel(channel: Channel, address_set: bool) -> dict[str, Any]:
    return {
        "id": channel.id,
        "name": channel.name,
        "kind": channel.kind,
        "alerts": channel.alerts,
        "digest": channel.digest,
        "notices": channel.notices,
        "enabled": channel.enabled,
        # Whether an address is stored, never the address.
        "address_set": address_set,
    }


async def _body(request: Request, current: NotificationSettings | None = None) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = current or await get_notification_settings(conn)
        stored = await channels_with_address(conn)
        listed = [_channel(c, c.id in stored) for c in await list_channels(conn)]
        dry_run = (await get_model_settings(conn)).dry_run
    return JSONResponse({"settings": found.model_dump(), "channels": listed, "dry_run": dry_run})


def _form_problems(field: str, error: ValidationError) -> dict[str, str]:
    """A sentence for each field of the form the error names. Neither Pydantic's messages nor an
    unknown field's name is repeated, since either may carry part of the address."""
    found: dict[str, str] = {}
    for item in error.errors():
        name = str(item["loc"][0]) if item["loc"] else ""
        if item["type"] == "extra_forbidden" or name not in _FORM_SENTENCES[field]:
            found[field] = NOT_IN_THE_FORM
        elif item["type"] == "password_without_username":
            found[f"{field}.{name}"] = PASSWORD_WITHOUT_USERNAME
        else:
            found[f"{field}.{name}"] = _FORM_SENTENCES[field][name]
    return found


async def _address(body: dict[str, Any], kind: str) -> tuple[str | None, dict[str, str]]:
    """The Apprise URL the body gives for a channel of this kind, or the problems with it."""
    wanted = ADDRESS_FIELD[kind]
    problems = {
        field: NOT_USED for field in ADDRESS_FIELD.values() if field in body and field != wanted
    }
    if wanted not in body:
        problems[wanted] = NEEDED
        return None, problems
    value = body[wanted]
    url: str | None = None
    if wanted == "url":
        if isinstance(value, str):
            # What a paste leaves around it.
            url = value.strip()
        else:
            problems[wanted] = ADDRESS
    elif not isinstance(value, dict):
        problems[wanted] = AN_OBJECT
    else:
        try:
            form = _FORMS[wanted].validate_python(value)
        except ValidationError as error:
            problems.update(_form_problems(wanted, error))
        else:
            url = email_url(form) if wanted == "email" else pushover_url(form)
    if url is not None:
        # Apprise loads its plugins the first time, which is too slow for the event loop.
        refusal = await asyncio.to_thread(check_url, url)
        if refusal is not None:
            problems[wanted] = refusal
            url = None
    return url, problems


@router.get("/api/settings/notifications")
async def read_notifications(request: Request) -> JSONResponse:
    return await _body(request)


@router.patch("/api/settings/notifications")
async def change_notifications(request: Request) -> JSONResponse:
    changes = await _json_object(request)
    try:
        async with request.app.state.engine.begin() as conn:
            changed = await set_notification_settings(conn, changes)
    except InvalidSettings as error:
        # The names are the caller's own, so they are echoed cut short.
        return _refused({name[:MAX_KEY_ECHOED]: reason for name, reason in error.fields.items()})
    return await _body(request, changed)


@router.post("/api/settings/notifications/channels")
async def create_channel(request: Request) -> JSONResponse:
    body = await _json_object(request)
    known = (*_REQUIRED, *_OPTIONAL)
    plain = {name: value for name, value in body.items() if name in known}
    problems = {name: sentence for name, sentence in _REQUIRED.items() if name not in plain}
    if any(name not in known and name not in ADDRESS_FIELD.values() for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    problems |= channel_problems(plain)
    kind = body.get("kind")
    url: str | None = None
    if isinstance(kind, str) and kind in KINDS:
        url, address_problems = await _address(body, kind)
        problems |= address_problems
    if problems or url is None or not isinstance(kind, str):
        return _refused({name[:MAX_KEY_ECHOED]: reason for name, reason in problems.items()})
    try:
        async with request.app.state.engine.begin() as conn:
            created = await add_channel(
                conn,
                request.app.state.box,
                name=plain["name"],
                kind=kind,
                assignment=Assignment(plain["alerts"], plain["digest"], plain["notices"]),
                url=url,
                now_ms=request.app.state.clock(),
                enabled=plain.get("enabled", True),
            )
    except InvalidSettings as error:
        return _refused(error.fields)
    return JSONResponse(status_code=201, content=_channel(created, True))


@router.patch("/api/settings/notifications/channels/{channel_id}")
async def change_channel(channel_id: str, request: Request) -> JSONResponse:
    found_id = _channel_id(channel_id)
    changes = await _json_object(request)
    try:
        async with request.app.state.engine.begin() as conn:
            current = await get_channel(conn, found_id)
            address_set = await has_secret(conn, secret_name(found_id))
            if (
                current is not None
                and not current.enabled
                and changes.get("enabled") is True
                and not address_set
            ):
                # On with nowhere to send, every delivery to it would fail.
                raise HTTPException(status_code=409, detail=TYPE_ADDRESS)
            changed = await update_channel(conn, found_id, changes)
    except InvalidSettings as error:
        return _refused({name[:MAX_KEY_ECHOED]: reason for name, reason in error.fields.items()})
    if changed is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHANNEL)
    return JSONResponse(_channel(changed, address_set))


@router.put("/api/settings/notifications/channels/{channel_id}/address")
async def set_address(channel_id: str, request: Request) -> Response:
    found_id = _channel_id(channel_id)
    # Read before the channel is looked up, so that the body is always consumed the same way.
    body = await _json_object(request)
    async with request.app.state.engine.connect() as conn:
        found = await get_channel(conn, found_id)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHANNEL)
    if found.kind == WEBPUSH:
        # Its address is the browser's subscription, which only the browser can give.
        raise HTTPException(status_code=409, detail=BROWSER_ADDRESS)
    problems: dict[str, str] = {}
    if any(name not in ADDRESS_FIELD.values() for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    url, address_problems = await _address(body, found.kind)
    problems |= address_problems
    if problems or url is None:
        return _refused(problems)
    async with request.app.state.engine.begin() as conn:
        replaced = await replace_address(
            conn, request.app.state.box, found_id, url, request.app.state.clock()
        )
    if not replaced:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHANNEL)
    return Response(status_code=204)


@router.get("/api/settings/notifications/push")
async def read_push_key(request: Request) -> JSONResponse:
    """The key a browser subscribes with, made the first time it is asked for."""
    state = request.app.state
    async with state.engine.begin() as conn:
        stored = await server_key(conn, state.box, state.clock())
    return JSONResponse({"key": webpush.public_key(stored)})


def _subscription(
    body: dict[str, Any], subject: str
) -> tuple[webpush.Subscription | None, dict[str, str]]:
    """The browser's subscription the body gives, or the problems with it, none of which repeat
    any part of it."""
    problems: dict[str, str] = {}
    if any(name not in ("endpoint", "key", "auth", "name") for name in body):
        problems[UNKNOWN] = NOT_USED_HERE
    endpoint = body.get("endpoint")
    if not isinstance(endpoint, str) or webpush.endpoint_problem(endpoint) is not None:
        problems["endpoint"] = webpush.ENDPOINT_REFUSED
    key = _decoded(body.get("key"))
    try:
        webpush.browser_key(key)
    except ValueError:
        problems["key"] = webpush.KEY_REFUSED
    auth = _decoded(body.get("auth"))
    if len(auth) != 16:
        problems["auth"] = webpush.AUTH_REFUSED
    if problems or not isinstance(endpoint, str):
        return None, problems
    return webpush.Subscription(endpoint, key, auth, subject), {}


def _decoded(value: object) -> bytes:
    """A key as the browser gave it, or nothing for anything that is not one."""
    if not isinstance(value, str):
        return b""
    try:
        return webpush.unb64(value)
    except ValueError:
        return b""


def _browser_name(body: dict[str, Any]) -> str | None:
    name = body.get("name", "This browser")
    if not isinstance(name, str):
        return None
    name = name.strip()
    return name if 0 < len(name) <= MAX_NAME and name.isprintable() else None


async def _browser_channel(request: Request, endpoint: str) -> Channel | None:
    """The browser channel already kept for this endpoint, found by opening each one's
    address, since an endpoint is kept only sealed."""
    state = request.app.state
    async with state.engine.connect() as conn:
        for channel in await list_channels(conn):
            if channel.kind != WEBPUSH:
                continue
            try:
                stored = await channel_url(conn, state.box, channel.id)
            except SecretUnreadable:
                continue
            found = None if stored is None else webpush.Subscription.read(stored)
            if found is not None and found.endpoint == endpoint:
                return channel
    return None


@router.post("/api/settings/notifications/push")
async def subscribe_browser(request: Request) -> JSONResponse:
    """Keep the browser that sent this as a channel, or give the one it already is its new
    keys. The guard has checked that the request's Origin is the hub's own."""
    body = await _json_object(request)
    origin = request.headers.get("origin", "").lower()
    subject = origin if origin.startswith("https://") else LOCAL_SUBJECT
    found, problems = _subscription(body, subject)
    name = _browser_name(body)
    if name is None:
        problems["name"] = BROWSER_NAME
    if problems or found is None or name is None:
        return _refused(problems)
    state = request.app.state
    held = await _browser_channel(request, found.endpoint)
    async with state.engine.begin() as conn:
        # The key the browser was handed, made here too for a subscription sent without asking.
        await server_key(conn, state.box, state.clock())
        if held is not None and await replace_address(
            conn, state.box, held.id, found.stored(), state.clock()
        ):
            return JSONResponse(_channel(held, True))
        created = await add_browser(
            conn, state.box, name=name, address=found.stored(), now_ms=state.clock()
        )
    return JSONResponse(status_code=201, content=_channel(created, True))


@router.post("/api/settings/notifications/push/find")
async def find_browser(request: Request) -> JSONResponse:
    """The channel this browser's subscription is, or null. Sent as a body, never in an address,
    since the endpoint is a secret."""
    body = await _json_object(request)
    endpoint = body.get("endpoint")
    if set(body) != {"endpoint"} or not isinstance(endpoint, str):
        return _refused({"endpoint": webpush.ENDPOINT_REFUSED})
    held = await _browser_channel(request, endpoint)
    return JSONResponse({"channel": None if held is None else _channel(held, True)})


@router.delete("/api/settings/notifications/channels/{channel_id}")
async def delete_channel(channel_id: str, request: Request) -> Response:
    found_id = _channel_id(channel_id)
    async with request.app.state.engine.begin() as conn:
        removed = await remove_channel(conn, found_id)
    if not removed:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHANNEL)
    return Response(status_code=204)


@router.post("/api/settings/notifications/channels/{channel_id}/test")
async def test_channel(channel_id: str, request: Request) -> JSONResponse:
    found_id = _channel_id(channel_id)
    state = request.app.state
    outcome = await send_test(state.engine, state.box, found_id, state.clock(), clock=state.clock)
    if outcome is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_CHANNEL)
    return JSONResponse({"outcome": outcome.outcome, "sentence": outcome.sentence})


def delivery_body(row: DeliveryRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "created_ms": row.created_ms,
        "kind": row.kind,
        "title": row.title,
        "channel": row.channel,
        "status": row.status,
        "attempts": row.attempts,
        "sent_ms": row.sent_ms,
        "error": row.error,
    }


@router.get("/api/settings/notifications/deliveries")
async def read_deliveries(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        rows = await recent_deliveries(conn)
    return JSONResponse({"deliveries": [delivery_body(row) for row in rows]})
