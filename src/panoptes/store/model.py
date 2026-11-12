"""The owner's choice of model provider for triage and the digest, in one `settings` row.

Provider keys are not part of it: they are sealed secrets, named by `key_name`.
"""

import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import settings
from panoptes.model.presets import PRESETS, Capability, Price
from panoptes.store.settings import InvalidSettings, set_setting, warn_once

ROW = "model"

MAX_ABOUT_SETUP = 2_000
MAX_MODEL_NAME = 200
MAX_BASE_URL = 500
MIN_TIMEOUT, MAX_TIMEOUT = 5, 300
# Dollars, far above any bill or price, so that arithmetic on them stays small.
_MAX_MONEY = Decimal(1_000_000_000)
_MAX_TOKENS = 10**15
_MAX_NAME_ECHOED = 80


def key_name(preset_id: str) -> str:
    return f"provider_key.{preset_id}"


def _not_bool(value: object) -> object:
    # JSON `true` must not pass for 1.
    if isinstance(value, bool):
        raise PydanticCustomError("money", "Not an amount.")
    return value


Money = Annotated[
    Decimal,
    BeforeValidator(_not_bool),
    Field(ge=0, le=_MAX_MONEY, decimal_places=6, allow_inf_nan=False),
]
_MONEY: TypeAdapter[Decimal] = TypeAdapter(Money)
_PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")


def _price(value: object) -> Price | None:
    if value is None or isinstance(value, Price):
        return value
    # A key it does not know would otherwise be dropped without a word.
    if not isinstance(value, dict) or not set(value) <= set(_PRICE_FIELDS):
        raise PydanticCustomError("price", "Not a price.")
    if value.get("input") is None or value.get("output") is None:
        raise PydanticCustomError("price", "Not a price.")

    def amount(name: str) -> Decimal:
        return _MONEY.validate_python(value[name])

    def optional(name: str) -> Decimal | None:
        return None if value.get(name) is None else amount(name)

    try:
        return Price(
            amount("input"), amount("output"), optional("cache_read"), optional("cache_write")
        )
    except ValidationError:
        raise PydanticCustomError("price", "Not a price.") from None


def _plain(text: str) -> bool:
    return not any(ch.isspace() or not ch.isprintable() for ch in text)


class JobSettings(BaseModel):
    """What one job, triage or the digest, talks to. None leaves the choice to the preset."""

    model_config = ConfigDict(extra="forbid")

    preset: StrictStr | None = None
    model: StrictStr | None = None
    base_url: StrictStr | None = None
    capability: Capability | None = None
    price: Price | None = None

    @field_validator("preset")
    @classmethod
    def _known_preset(cls, value: str | None) -> str | None:
        if value is not None and value not in PRESETS:
            raise PydanticCustomError("preset", "Not a preset.")
        return value

    @field_validator("model")
    @classmethod
    def _model_name(cls, value: str | None) -> str | None:
        if value is not None and not (0 < len(value) <= MAX_MODEL_NAME and _plain(value)):
            raise PydanticCustomError("model", "Not a model name.")
        return value

    @field_validator("base_url")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # Anything that could pass for a credential, a second address or a header is refused
        # rather than trimmed, since the value is sent to other places and shown in others.
        if not (0 < len(value) <= MAX_BASE_URL and value.isascii() and _plain(value)):
            raise PydanticCustomError("base_url", "Not an address.")
        try:
            parts = urlsplit(value)
            # Reading the port is what raises for one that is not a port.
            _ = parts.port
        except ValueError:
            raise PydanticCustomError("base_url", "Not an address.") from None
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
            or "?" in value
            or "#" in value
        ):
            raise PydanticCustomError("base_url", "Not an address.")
        return value

    @field_validator("price", mode="before")
    @classmethod
    def _price_of_the_model(cls, value: object) -> Price | None:
        return _price(value)

    @model_validator(mode="after")
    def _address_fits_the_preset(self) -> JobSettings:
        if self.preset is None:
            return self
        preset = PRESETS[self.preset]
        if self.base_url is None:
            if preset.base_url is None:
                raise PydanticCustomError("base_url_required", "Needs an address.")
            return self
        # The preset's key is sent to this address, so a provider with a fixed address cannot be
        # pointed elsewhere: that would hand its key to whoever runs the other server. Only a
        # server of the owner's own (a local one, a custom one, their Azure resource) has an
        # address of theirs.
        owner_addressed = preset.local or preset.id == "custom"
        if preset.base_url is not None and not owner_addressed:
            if self.base_url.rstrip("/") != preset.base_url.rstrip("/"):
                raise PydanticCustomError("base_url_fixed", "The preset has its own address.")
        elif not owner_addressed and not self.base_url.startswith("https://"):
            raise PydanticCustomError("base_url_https", "Needs an https address.")
        return self


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    triage: JobSettings = Field(default_factory=JobSettings)
    digest: JobSettings = Field(default_factory=JobSettings)
    privacy: Literal["standard", "strict"] = "standard"
    about_setup: StrictStr = ""
    dry_run: StrictBool = False
    keep_request_bodies: StrictBool = False
    timeout_seconds: StrictInt = Field(default=60, ge=MIN_TIMEOUT, le=MAX_TIMEOUT)
    # Simple bounds for now; the spending cap adds the rules it needs.
    monthly_cap_usd: Money | None = None
    monthly_token_cap: StrictInt | None = Field(default=None, ge=0, le=_MAX_TOKENS)

    @field_validator("about_setup")
    @classmethod
    def _notes(cls, value: str) -> str:
        # Line breaks and tabs are text; other control characters are not.
        if len(value) > MAX_ABOUT_SETUP or any(
            not ch.isprintable() and ch not in "\n\r\t" for ch in value
        ):
            raise PydanticCustomError("about_setup", "Not valid notes.")
        return value


_SENTENCES = {
    "preset": "Must be one of the presets.",
    "model": f"Must be a model name of 1 to {MAX_MODEL_NAME} characters, without spaces.",
    "base_url": (
        f"Must be an http or https address of at most {MAX_BASE_URL} characters, with no user "
        "name, password, query or fragment."
    ),
    "capability": "Must be json_schema, json_object or prompt_only.",
    "price": (
        "Must be a price per million tokens, with input and output and optionally cache_read "
        "and cache_write, each from 0 to 1000000000."
    ),
    "privacy": "Must be standard or strict.",
    "about_setup": f"Must be text of at most {MAX_ABOUT_SETUP} characters.",
    "dry_run": "Must be true or false.",
    "keep_request_bodies": "Must be true or false.",
    "timeout_seconds": f"Must be a whole number from {MIN_TIMEOUT} to {MAX_TIMEOUT}.",
    "monthly_cap_usd": "Must be an amount of dollars from 0 to 1000000000, or null.",
    "monthly_token_cap": f"Must be a whole number from 0 to {_MAX_TOKENS}, or null.",
    "triage": "Must be an object.",
    "digest": "Must be an object.",
}
_NEEDS_ADDRESS = "Needed for this preset, which has no address of its own."
_FIXED_ADDRESS = "This preset uses its own address, so leave this empty."
_NEEDS_HTTPS = "Must be an https address for this preset."
_NOT_A_SETTING = "Not a setting."


def _problems(error: ValidationError) -> dict[str, str]:
    """One sentence for each field the error names. Pydantic's own messages are never used, since
    they may carry the value."""
    found: dict[str, str] = {}
    for item in error.errors():
        path = [str(part)[:_MAX_NAME_ECHOED] for part in item["loc"]]
        if item["type"] == "base_url_required":
            found[".".join([*path, "base_url"])] = _NEEDS_ADDRESS
        elif item["type"] == "base_url_fixed":
            found[".".join([*path, "base_url"])] = _FIXED_ADDRESS
        elif item["type"] == "base_url_https":
            found[".".join([*path, "base_url"])] = _NEEDS_HTTPS
        elif item["type"] == "extra_forbidden":
            found[".".join(path)] = _NOT_A_SETTING
        else:
            found[".".join(path)] = _SENTENCES.get(path[-1], "Not valid.")
    return found


async def get_model_settings(conn: AsyncConnection) -> ModelSettings:
    # As text, so that a row which is not JSON is ignored like any other bad row.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == ROW))
    ).scalar()
    if raw is None:
        return ModelSettings()
    try:
        return ModelSettings.model_validate(json.loads(raw))
    except ValueError, RecursionError:
        # A ValidationError is a ValueError. Only the key is named, never the value.
        warn_once(ROW, "whose value is not valid for it")
        return ModelSettings()


async def set_model_settings(conn: AsyncConnection, changes: Mapping[str, object]) -> ModelSettings:
    """Change some of the settings, all or none. A job changes field by field; naming a different
    preset for it starts the job again from that preset, since its model, address and price
    belonged to the old one."""
    merged: dict[str, Any] = (await get_model_settings(conn)).model_dump(mode="json")
    problems: dict[str, str] = {}
    for name, value in changes.items():
        if name not in ModelSettings.model_fields:
            problems[name[:_MAX_NAME_ECHOED]] = _NOT_A_SETTING
        elif name in ("triage", "digest"):
            if not isinstance(value, dict):
                problems[name] = _SENTENCES[name]
                continue
            unknown = [field for field in value if field not in JobSettings.model_fields]
            for field in unknown:
                problems[f"{name}.{str(field)[:_MAX_NAME_ECHOED]}"] = _NOT_A_SETTING
            if "preset" in value and value["preset"] != merged[name]["preset"]:
                merged[name] = JobSettings().model_dump(mode="json")
            merged[name].update({k: v for k, v in value.items() if k not in unknown})
        else:
            merged[name] = value
    if problems:
        raise InvalidSettings(problems)
    try:
        checked = ModelSettings.model_validate(merged)
    except ValidationError as error:
        raise InvalidSettings(_problems(error)) from None
    await set_setting(conn, ROW, checked.model_dump(mode="json"))
    return checked
