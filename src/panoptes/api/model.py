"""The model provider's settings, the presets to choose from and the write-only provider keys."""

import dataclasses
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from panoptes.api.answers import remembered
from panoptes.api.settings import (
    INVALID_REQUEST,
    INVALID_SETTINGS,
    MAX_FIELDS,
    MAX_KEY_ECHOED,
    read_body,
)
from panoptes.model.presets import PRESETS, Preset, Price
from panoptes.model.spend import record_cap_events, spend_state, triage_gate, usd_text
from panoptes.model.status import status_of
from panoptes.store.model import (
    JobSettings,
    ModelSettings,
    bind_key,
    forget_key,
    get_model_settings,
    key_name,
    month_cost_known,
    month_days,
    month_history,
    read_last_error,
    set_model_settings,
)
from panoptes.store.secrets import has_secret, put_secret
from panoptes.store.settings import InvalidSettings

NO_SUCH_PRESET = "No such preset."
NO_KEY_USED = "This preset does not use a key."
KEY_REQUIREMENT = "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces."
MAX_KEY_CHARACTERS = 500
ADDRESS_REQUIREMENT = "Must be an address this provider can be reached at."

router = APIRouter()


def _price(price: Price) -> dict[str, str | None]:
    def text(amount: object) -> str | None:
        return None if amount is None else str(amount)

    return {
        "input": text(price.input),
        "output": text(price.output),
        "cache_read": text(price.cache_read),
        "cache_write": text(price.cache_write),
    }


def _preset(preset: Preset) -> dict[str, Any]:
    return {
        "id": preset.id,
        "name": preset.name,
        "adapter": preset.adapter,
        "base_url": preset.base_url,
        "auth": preset.auth,
        "key_required": preset.key_required,
        "triage_model": preset.triage_model,
        "digest_model": preset.digest_model,
        "capability": preset.capability,
        # A local model costs nothing, so there is no price to show for it.
        "prices": {} if preset.local else {m: _price(p) for m, p in preset.prices.items()},
        "local": preset.local,
        "tested": preset.tested,
    }


async def _settings_body(request: Request, current: ModelSettings | None = None) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        settings = current or await get_model_settings(conn)
        body = settings.model_dump(mode="json")
        for job in ("triage", "digest"):
            preset = body[job]["preset"]
            # Whether a key is stored, never the key.
            body[job]["key_set"] = preset is not None and await has_secret(conn, key_name(preset))
    return JSONResponse(body)


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        parsed: Any = json.loads(await read_body(request))
    except ValueError, RecursionError:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST) from None
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    return parsed


def _known_preset(preset_id: str) -> Preset:
    found = PRESETS.get(preset_id)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_PRESET)
    return found


@router.get("/api/settings/presets")
async def read_presets() -> JSONResponse:
    return JSONResponse({"presets": [_preset(preset) for preset in PRESETS.values()]})


@router.get("/api/settings/model")
@remembered(None)
async def read_model(request: Request) -> JSONResponse:
    return await _settings_body(request)


@router.patch("/api/settings/model")
async def change_model(request: Request) -> JSONResponse:
    changes = await _json_object(request)
    if len(changes) > MAX_FIELDS:
        raise HTTPException(status_code=422, detail=INVALID_REQUEST)
    try:
        async with request.app.state.engine.begin() as conn:
            changed = await set_model_settings(conn, changes, box=request.app.state.box)
            # A cap lowered to what the month has spent is reached now, with no call to count
            # it, so its events are recorded here for the notices.
            await record_cap_events(conn, changed, request.app.state.clock())
    except InvalidSettings as error:
        # The names are the caller's own, so they are echoed cut short.
        fields = {name[:MAX_KEY_ECHOED]: reason for name, reason in error.fields.items()}
        return JSONResponse(status_code=422, content={"detail": INVALID_SETTINGS, "fields": fields})
    return await _settings_body(request, changed)


@router.get("/api/settings/spend")
async def read_spend(request: Request) -> JSONResponse:
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        gate = await triage_gate(conn, request.app.state.box, now_ms)
        # The settings the gate read, so that the caps and the state agree.
        settings = gate.settings
        spend = await spend_state(conn, settings, now_ms)
        spent_known = await month_cost_known(conn, now_ms)
        status = status_of(gate, await read_last_error(conn))
        months = await month_history(conn, now_ms)
        days = await month_days(conn, now_ms)
    cap = settings.monthly_cap_usd
    return JSONResponse(
        {
            "cap_usd": None if cap is None else str(cap),
            "token_cap": settings.monthly_token_cap,
            "spent_usd": usd_text(spend.spent_micro),
            "spent_known": spent_known,
            "tokens": spend.tokens,
            "month": spend.month,
            "state": spend.state,
            "gate": gate.reason,
            "priced": gate.price is not None,
            "model": dataclasses.asdict(status),
            "months": [dataclasses.asdict(month) for month in months],
            "days": [dataclasses.asdict(day) for day in days],
        }
    )


def _checked_key(body: dict[str, Any]) -> str | None:
    """The key, trimmed of what a paste leaves around it, or None when it is not one. A key goes
    into a header, so it is printable ASCII without spaces."""
    value = body.get("key")
    if not set(body) <= {"key", "base_url"} or not isinstance(value, str):
        return None
    value = value.strip()
    if not 0 < len(value) <= MAX_KEY_CHARACTERS:
        return None
    if not (value.isascii() and value.isprintable() and " " not in value):
        return None
    return value


@router.put("/api/settings/model/keys/{preset_id}")
async def set_key(preset_id: str, request: Request) -> JSONResponse:
    preset = _known_preset(preset_id)
    # Read before the preset is judged, so that the body is always consumed the same way.
    body = await _json_object(request)
    if preset.auth == "none":
        raise HTTPException(status_code=422, detail=NO_KEY_USED)
    key = _checked_key(body)
    if key is None:
        # Never the value, which may be a real key typed into the wrong place.
        return JSONResponse(
            status_code=422,
            content={"detail": INVALID_SETTINGS, "fields": {"key": KEY_REQUIREMENT}},
        )
    address: str | None = None
    if body.get("base_url") is not None:
        try:
            job = JobSettings.model_validate({"preset": preset.id, "base_url": body["base_url"]})
        except ValidationError:
            # Never the value, as for the key.
            return JSONResponse(
                status_code=422,
                content={"detail": INVALID_SETTINGS, "fields": {"base_url": ADDRESS_REQUIREMENT}},
            )
        address = job.base_url
    async with request.app.state.engine.begin() as conn:
        problem = await bind_key(conn, preset.id, address)
        if problem is not None:
            raise HTTPException(status_code=409, detail=problem)
        await put_secret(
            conn, request.app.state.box, key_name(preset.id), key, request.app.state.clock()
        )
    return JSONResponse({"key_set": True})


@router.delete("/api/settings/model/keys/{preset_id}")
async def delete_key(preset_id: str, request: Request) -> JSONResponse:
    preset = _known_preset(preset_id)
    async with request.app.state.engine.begin() as conn:
        await forget_key(conn, preset.id)
    return JSONResponse({"key_set": False})
