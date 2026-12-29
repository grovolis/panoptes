"""The owner's choice of model provider for triage and the digest, in one `settings` row.

Provider keys are not part of it: they are sealed secrets, named by `key_name`.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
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
from sqlalchemy import Integer, Text, cast, delete, func, insert, select, union_all, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.db.schema import model_calls, settings, spend_months
from panoptes.db.schema import spend_events as spend_events_table
from panoptes.model.base import Effort
from panoptes.model.presets import PRESETS, Capability, Price
from panoptes.pipeline.redact import Redactor
from panoptes.store.secrets import delete_secret, get_secret, has_secret
from panoptes.store.settings import InvalidSettings, lock_settings, set_setting, warn_once

ROW = "model"
# The kind of the last failure that made a pass go on without the model, and when.
LAST_ERROR = "model.last_error"

MAX_ABOUT_SETUP = 2_000
MAX_MODEL_NAME = 200
MAX_BASE_URL = 500
MIN_TIMEOUT, MAX_TIMEOUT = 5, 300
# Dollars, far above any bill or price, so that arithmetic on them stays small.
_MAX_MONEY = Decimal(1_000_000_000)
MIN_CAP_USD, MAX_CAP_USD = Decimal("0.01"), Decimal(100_000)
MIN_TOKEN_CAP, MAX_TOKEN_CAP = 1_000, 10_000_000_000
_MAX_NAME_ECHOED = 80
MIN_DIGEST_TOKENS, MAX_DIGEST_TOKENS = 512, 8_192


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
# At most six decimals, since spend is counted in whole micro-dollars.
CapUsd = Annotated[
    Decimal,
    BeforeValidator(_not_bool),
    Field(ge=MIN_CAP_USD, le=MAX_CAP_USD, decimal_places=6, allow_inf_nan=False),
]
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
    monthly_cap_usd: CapUsd | None = None
    monthly_token_cap: StrictInt | None = Field(default=None, ge=MIN_TOKEN_CAP, le=MAX_TOKEN_CAP)
    # The digest is one request a day that summarises, so it may think longer than triage, which
    # keeps a low effort and a token limit by the size of its request.
    digest_effort: Effort = "medium"
    digest_max_tokens: StrictInt = Field(default=2_048, ge=MIN_DIGEST_TOKENS, le=MAX_DIGEST_TOKENS)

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
    "monthly_cap_usd": (
        f"Must be an amount of dollars from {MIN_CAP_USD} to {MAX_CAP_USD}, or null."
    ),
    "monthly_token_cap": (
        f"Must be a whole number from {MIN_TOKEN_CAP} to {MAX_TOKEN_CAP}, or null."
    ),
    "digest_effort": "Must be low, medium or high.",
    "digest_max_tokens": (
        f"Must be a whole number from {MIN_DIGEST_TOKENS} to {MAX_DIGEST_TOKENS}."
    ),
    "triage": "Must be an object.",
    "digest": "Must be an object.",
}
_NEEDS_ADDRESS = "Needed for this preset, which has no address of its own."
_FIXED_ADDRESS = "This preset uses its own address, so leave this empty."
_NEEDS_HTTPS = "Must be an https address for this preset."
_NOT_A_SETTING = "Not a setting."
_MODEL_HOLDS_A_KEY = (
    "This looks like a key or a secret, so it was not saved. Enter the model's name."
)
_NOTES_HOLD_A_KEY = (
    "These notes hold what looks like a key or a secret, so they were not saved. Remove it first."
)
# A stored key shorter than this is a placeholder some servers take, such as `none`, and
# searching for it would refuse ordinary words.
_MIN_KEY_SEARCHED = 8


def _problems(error: ValidationError, *, echo_unknown: bool = True) -> dict[str, str]:
    """One sentence for each field the error names. Pydantic's own messages are never used, since
    they may carry the value. A field the model does not have is named only when `echo_unknown`,
    and otherwise its place is the object that holds it."""
    found: dict[str, str] = {}
    for item in error.errors():
        path = [str(part)[:_MAX_NAME_ECHOED] for part in item["loc"]]
        if item["type"] == "extra_forbidden" and not echo_unknown:
            found[".".join(path[:-1]) or "."] = _NOT_A_SETTING
            continue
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


async def _stored_keys(conn: AsyncConnection, box: SecretBox) -> list[str]:
    found = []
    for preset_id in PRESETS:
        try:
            key = await get_secret(conn, box, key_name(preset_id))
        except SecretUnreadable:
            continue
        if key is not None and len(key) >= _MIN_KEY_SEARCHED:
            found.append(key)
    return found


def _unsafe_texts(checked: ModelSettings) -> dict[str, str]:
    """The model names and notes are stored unsealed, shown on pages and sent to providers, so one
    the redactor would change, which is what a key or a token pasted into it looks like, is
    refused. The sentence is for the field, never the value."""
    texts = {
        "triage.model": (checked.triage.model, _MODEL_HOLDS_A_KEY),
        "digest.model": (checked.digest.model, _MODEL_HOLDS_A_KEY),
        "about_setup": (checked.about_setup, _NOTES_HOLD_A_KEY),
    }
    redactor = Redactor()
    return {
        name: sentence
        for name, (text, sentence) in texts.items()
        if text and redactor.redact(text) != text
    }


async def holds_stored_key(conn: AsyncConnection, box: SecretBox, text: str | None) -> bool:
    """Whether the text holds a key stored for a preset, which no pattern can tell from a word."""
    if not text:
        return False
    return any(key in text for key in await _stored_keys(conn, box))


async def _keys_in_the_wrong_place(
    conn: AsyncConnection, box: SecretBox, checked: ModelSettings
) -> dict[str, str]:
    """The model names and notes may also hold a key stored for a preset, so each is searched for
    the stored ones."""
    found = _unsafe_texts(checked)
    texts = {
        "triage.model": (checked.triage.model, _MODEL_HOLDS_A_KEY),
        "digest.model": (checked.digest.model, _MODEL_HOLDS_A_KEY),
        "about_setup": (checked.about_setup, _NOTES_HOLD_A_KEY),
    }
    for name, (text, sentence) in texts.items():
        if name not in found and await holds_stored_key(conn, box, text):
            found[name] = sentence
    return found


def model_problems(values: Mapping[str, object]) -> dict[str, str]:
    """What is wrong with a whole model row, as the settings page would say it, without the
    database: a sentence for each place, never the value, and never the name of a field that is
    not one, since a configuration file may carry a secret as a key. The stored keys, which only
    the database can search for, are left to `set_model_settings`."""
    try:
        checked = ModelSettings.model_validate(values)
    except ValidationError as error:
        return _problems(error, echo_unknown=False)
    return _unsafe_texts(checked)


async def set_model_settings(
    conn: AsyncConnection, changes: Mapping[str, object], *, box: SecretBox
) -> ModelSettings:
    """Change some of the settings, all or none. A job changes field by field; naming a different
    preset for it starts the job again from that preset, since its model, address and price
    belonged to the old one. `box` opens the stored keys, which no other field may hold."""
    await lock_settings(conn)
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
    misplaced = await _keys_in_the_wrong_place(conn, box, checked)
    if misplaced:
        raise InvalidSettings(misplaced)
    before = await get_model_settings(conn)
    await set_setting(conn, ROW, checked.model_dump(mode="json"))
    await _forget_moved_keys(conn, before, checked)
    return checked


# The address each owner-addressed preset's key was given for. A key is never stored without one,
# so that no later change of address can adopt it.
KEY_ADDRESSES = "model.key_addresses"
ADDRESS_FIRST = "Type the provider's address first: its key is kept for that address alone."
TWO_ADDRESSES = (
    "Triage and the digest use this provider at two addresses, and one key cannot go to both. "
    "Give them one address first."
)
OTHER_ADDRESS = "The key is for another address than the one saved. Save the address first."


def _owner_addressed(preset_id: str) -> bool:
    preset = PRESETS[preset_id]
    return preset.local or preset.id == "custom" or preset.base_url is None


async def _key_addresses(conn: AsyncConnection) -> dict[str, str]:
    raw = (
        await conn.execute(
            select(cast(settings.c.value, Text)).where(settings.c.key == KEY_ADDRESSES)
        )
    ).scalar()
    try:
        found = json.loads(raw) if raw is not None else {}
    except ValueError, RecursionError:
        return {}
    if not isinstance(found, dict):
        return {}
    return {k: v for k, v in found.items() if isinstance(k, str) and isinstance(v, str)}


def _addresses_of(settings_: ModelSettings, preset_id: str) -> set[str]:
    return {
        job.base_url.rstrip("/")
        for job in (settings_.triage, settings_.digest)
        if job.preset == preset_id and job.base_url is not None
    }


async def bind_key(conn: AsyncConnection, preset_id: str, address: str | None) -> str | None:
    """Remember the address a key about to be stored is for, or say why it cannot be stored.

    For a preset whose address is the owner's, that is the one address its jobs use, or, when no
    job uses it yet (the setup wizard asks for the key first), the address the key came with."""
    # The jobs' addresses are read as well as the keys', so neither may change before the write.
    await lock_settings(conn)
    held = await _key_addresses(conn)
    if not _owner_addressed(preset_id):
        if held.pop(preset_id, None) is not None:
            await set_setting(conn, KEY_ADDRESSES, held)
        return None
    given = None if address is None else address.rstrip("/")
    in_use = _addresses_of(await get_model_settings(conn), preset_id)
    if len(in_use) > 1:
        return TWO_ADDRESSES
    if in_use:
        [bound] = in_use
        if given is not None and given != bound:
            return OTHER_ADDRESS
    elif given is None:
        return ADDRESS_FIRST
    else:
        bound = given
    held[preset_id] = bound
    await set_setting(conn, KEY_ADDRESSES, held)
    return None


async def key_address(conn: AsyncConnection, preset_id: str) -> str | None:
    """The one address a preset's stored key may be sent to, or None when there is none: the
    preset's own, or for one whose address is the owner's, the address the key was given for."""
    preset = PRESETS[preset_id]
    if not _owner_addressed(preset_id):
        # Its jobs cannot be given another address, so its key goes nowhere else.
        return preset.base_url
    bound = (await _key_addresses(conn)).get(preset_id)
    if bound:
        return bound
    # A key stored before its address was kept goes where its jobs send it, when that is one place.
    in_use = _addresses_of(await get_model_settings(conn), preset_id)
    return next(iter(in_use)) if len(in_use) == 1 else None


def saved_address(settings_: ModelSettings, preset_id: str) -> str | None:
    """Where the saved jobs send a preset, when that is one place, else its own address."""
    in_use = _addresses_of(settings_, preset_id)
    if len(in_use) == 1:
        return next(iter(in_use))
    return PRESETS[preset_id].base_url


async def forget_key(conn: AsyncConnection, preset_id: str) -> None:
    # Deleting first takes the write lock, so the addresses are read under it.
    await delete_secret(conn, key_name(preset_id))
    held = await _key_addresses(conn)
    if held.pop(preset_id, None) is not None:
        await set_setting(conn, KEY_ADDRESSES, held)


async def _forget_moved_keys(
    conn: AsyncConnection, before: ModelSettings, after: ModelSettings
) -> None:
    """Delete a key that would now go to an address it was not given for.

    A key is kept per preset, and a preset whose address is the owner's (a custom server, Azure,
    a local one) can be pointed anywhere, so a job sent to a new address forgets the key, as a
    Home Assistant source refuses a new address without its token."""
    held = await _key_addresses(conn)
    changed = False
    for job in (after.triage, after.digest):
        preset_id = job.preset
        if preset_id is None or job.base_url is None or not _owner_addressed(preset_id):
            continue
        if not await has_secret(conn, key_name(preset_id)):
            continue
        address = job.base_url.rstrip("/")
        bound = held.get(preset_id) or None
        if bound is None:
            # A key stored before its address was kept is taken as given for the address its
            # preset had then.
            before_addresses = {
                j.base_url.rstrip("/")
                for j in (before.triage, before.digest)
                if j.preset == preset_id and j.base_url is not None
            }
            bound = address if address in before_addresses else None
        if bound == address:
            changed = changed or held.get(preset_id) != address
            held[preset_id] = address
            continue
        await delete_secret(conn, key_name(preset_id))
        held.pop(preset_id, None)
        changed = True
    if changed:
        await set_setting(conn, KEY_ADDRESSES, held)


def usd_text(micro: int) -> str:
    """Micro-dollars as dollars with all six decimals, as every body gives them."""
    return f"{Decimal(micro).scaleb(-6):.6f}"


def month_of(now_ms: int) -> str:
    """The UTC calendar month a time falls in, as `2026-11`, which is the month a cap covers."""
    return datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y-%m")


def _month_range(now_ms: int) -> tuple[int, int]:
    moment = datetime.fromtimestamp(now_ms / 1000, UTC)
    start = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


@dataclass(frozen=True)
class SpendEvent:
    id: int
    month: str
    # `warning` and `cap` for the cap in dollars, `token_warning` and `token_cap` for tokens.
    kind: str
    # The cap the event is for, in micro-dollars or in tokens.
    cap_micro: int
    at_ms: int
    spent_micro: int


async def insert_call(
    conn: AsyncConnection,
    *,
    at_ms: int,
    job: str,
    preset: str,
    model: str,
    run_id: int | None,
    stream_id: int | None,
    estimated_tokens: tuple[int, int],
    reserved_micro: int,
) -> int:
    result = await conn.execute(
        insert(model_calls)
        .returning(model_calls.c.id)
        .values(
            at_ms=at_ms,
            job=job,
            preset=preset,
            model=model,
            run_id=run_id,
            stream_id=stream_id,
            outcome="reserved",
            input_tokens=estimated_tokens[0],
            output_tokens=estimated_tokens[1],
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost_micro=reserved_micro,
            cost_source="reservation",
        )
    )
    return int(result.scalar_one())


async def finish_call(
    conn: AsyncConnection,
    call_id: int,
    *,
    outcome: str,
    tokens: tuple[int, int, int, int] | None,
    cost: tuple[int, str] | None,
    body: str | None,
) -> None:
    """Record how a call ended. Without tokens or a cost the reservation's figures stay."""
    values: dict[str, object] = {"outcome": outcome, "request_body": body}
    if tokens is not None:
        values |= dict(
            zip(
                ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"),
                tokens,
                strict=True,
            )
        )
    if cost is not None:
        values |= {"cost_micro": cost[0], "cost_source": cost[1]}
    await conn.execute(update(model_calls).where(model_calls.c.id == call_id).values(**values))


async def month_spend(conn: AsyncConnection, now_ms: int) -> tuple[int, int]:
    """What this UTC month's calls cost in micro-dollars, and their tokens, reservations
    included."""
    start, end = _month_range(now_ms)
    c = model_calls.c
    tokens = call_tokens()
    row = (
        await conn.execute(
            select(func.coalesce(func.sum(c.cost_micro), 0), func.coalesce(func.sum(tokens), 0))
            .where(c.at_ms >= start)
            .where(c.at_ms < end)
        )
    ).one()
    return int(row[0]), int(row[1])


UNPRICED = "unpriced"


def call_tokens() -> Any:
    """A call's tokens, every kind counted, as a cap in tokens counts them."""
    c = model_calls.c
    return c.input_tokens + c.output_tokens + c.cache_read_tokens + c.cache_write_tokens


@dataclass(frozen=True)
class MonthSpend:
    month: str
    cost_usd: str
    cost_known: bool
    tokens: int


async def month_history(conn: AsyncConnection, now_ms: int, limit: int = 24) -> list[MonthSpend]:
    """The months before the current one that have any spend, newest first: what housekeeping
    summed in `spend_months` when it pruned their calls, and what `model_calls` still holds."""
    start, _ = _month_range(now_ms)
    c = model_calls.c
    month = func.strftime("%Y-%m", c.at_ms / 1000, "unixepoch")
    held = (
        select(
            month.label("month"),
            func.sum(c.cost_micro).label("cost_micro"),
            func.sum(call_tokens()).label("tokens"),
            func.max(c.cost_source == UNPRICED).label("unpriced"),
        )
        .where(c.at_ms < start)
        .group_by(month)
    )
    m = spend_months.c
    summed = select(
        m.month, m.cost_micro, m.tokens, m.unpriced.cast(Integer).label("unpriced")
    ).where(m.month < month_of(now_ms))
    both = union_all(held, summed).subquery()
    rows = await conn.execute(
        select(
            both.c.month,
            func.sum(both.c.cost_micro),
            func.sum(both.c.tokens),
            func.max(both.c.unpriced),
        )
        .group_by(both.c.month)
        .order_by(both.c.month.desc())
        .limit(limit)
    )
    return [
        MonthSpend(month, usd_text(int(cost)), not unpriced, int(tokens))
        for month, cost, tokens, unpriced in rows
    ]


@dataclass(frozen=True)
class DaySpend:
    day: str
    cost_usd: str
    cost_known: bool
    tokens: int


async def month_days(conn: AsyncConnection, now_ms: int) -> list[DaySpend]:
    """What the calls of each UTC day of this month cost, oldest first, a day with no call left
    out. Housekeeping never prunes a call of the current month, so `model_calls` holds them all
    and the days sum to `month_spend`."""
    start, end = _month_range(now_ms)
    c = model_calls.c
    day = func.strftime("%Y-%m-%d", c.at_ms / 1000, "unixepoch")
    rows = await conn.execute(
        select(
            day,
            func.sum(c.cost_micro),
            func.sum(call_tokens()),
            func.max(c.cost_source == UNPRICED),
        )
        .where(c.at_ms >= start)
        .where(c.at_ms < end)
        .group_by(day)
        .order_by(day)
    )
    return [
        DaySpend(name, usd_text(int(cost)), not unpriced, int(tokens))
        for name, cost, tokens, unpriced in rows
    ]


def unpriced_call(*where: Any) -> Any:
    """Whether a call matching `where` was recorded at nothing because its cost is not known, so
    that a sum over it is not taken for a bill of that amount."""
    c = model_calls.c
    return select(c.id).where(c.cost_source == UNPRICED, *where).exists()


async def month_cost_known(conn: AsyncConnection, now_ms: int) -> bool:
    start, end = _month_range(now_ms)
    c = model_calls.c
    unpriced = unpriced_call(c.at_ms >= start, c.at_ms < end)
    return not (await conn.execute(select(unpriced))).scalar_one()


async def record_spend_event(
    conn: AsyncConnection, *, month: str, kind: str, cap: int, at_ms: int, spent: int
) -> None:
    """Once for each month, kind and cap; a second time is ignored."""
    await conn.execute(
        sqlite_insert(spend_events_table)
        .values(month=month, kind=kind, cap_micro=cap, at_ms=at_ms, spent_micro=spent)
        .on_conflict_do_nothing()
    )


async def spend_events(conn: AsyncConnection, since_ms: int) -> list[SpendEvent]:
    e = spend_events_table.c
    rows = await conn.execute(
        select(e.id, e.month, e.kind, e.cap_micro, e.at_ms, e.spent_micro)
        .where(e.at_ms >= since_ms)
        .order_by(e.id)
    )
    return [SpendEvent(*row) for row in rows]


async def link_calls(conn: AsyncConnection, call_ids: Sequence[int], run_id: int) -> None:
    """Name the run that made these calls, once its row exists."""
    for start in range(0, len(call_ids), 500):
        chunk = list(call_ids[start : start + 500])
        await conn.execute(
            update(model_calls).where(model_calls.c.id.in_(chunk)).values(run_id=run_id)
        )


@dataclass(frozen=True)
class LastError:
    kind: str
    at_ms: int


async def read_last_error(conn: AsyncConnection) -> LastError | None:
    """None when there is none, or when the row is not one Panoptes wrote."""
    # As text, as the model settings are read, so that a row which is not JSON reads as none.
    raw = (
        await conn.execute(select(cast(settings.c.value, Text)).where(settings.c.key == LAST_ERROR))
    ).scalar()
    try:
        value = None if raw is None else json.loads(raw)
    except ValueError, RecursionError:
        return None
    if not isinstance(value, dict) or set(value) != {"kind", "at_ms"}:
        return None
    kind, at_ms = value["kind"], value["at_ms"]
    # A bool is an int to Python, but not a time.
    if not isinstance(kind, str) or type(at_ms) is not int:
        return None
    return LastError(kind, at_ms)


async def clear_last_error(conn: AsyncConnection) -> None:
    await conn.execute(delete(settings).where(settings.c.key == LAST_ERROR))
