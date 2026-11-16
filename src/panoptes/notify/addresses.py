"""A channel's address as Apprise reads it: made from the plain email and Pushover forms, or
given as an Apprise URL, and checked without sending anything.

An address holds credentials, so nothing here puts one in an exception, a log or a sentence.
"""

import ipaddress
import re
from typing import Annotated, Literal
from urllib.parse import quote

import apprise
from apprise import AppriseAsset, PersistentStoreMode
from pydantic import ConfigDict, Field, StrictInt, StrictStr, ValidationInfo, field_validator
from pydantic.dataclasses import dataclass
from pydantic_core import PydanticCustomError

import panoptes.notify  # noqa: F401  (silences Apprise's logger before it is used)
from panoptes.pipeline.redact import Redactor

ADDRESS = "The channel's address is not one Panoptes can use."
MAX_URL = 2_000
MAX_USERNAME = 200
MAX_PASSWORD = 500
MAX_EMAIL = 254
MAX_PUSHOVER = 100
MAX_SENDER_NAME = 60
# Without `%` or `+`, Apprise's double unquoting and its trim of a trailing `+` change nothing.
_SENDER_NAME_PUNCTUATION = frozenset(".,-_()&!/")

# Kept in memory: the root filesystem is read-only, and nothing is written outside /data.
ASSET = AppriseAsset(storage_mode=PersistentStoreMode.MEMORY)
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"{_LABEL}(?:\.{_LABEL})*\.?")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+")
_SECURITY_MODE = {"starttls": "starttls", "ssl": "ssl", "none": "insecure"}
# The fields are strict on their own; a strict dataclass would refuse a plain object.
_FORMS = ConfigDict(extra="forbid")


def _printable(value: str) -> bool:
    return all(ch.isprintable() for ch in value)


def _token(value: str, kind: str) -> str:
    # A key, a token or a device name: what a paste from the provider's page holds.
    if not (0 < len(value) <= MAX_PUSHOVER and value.isascii()) or any(
        ch.isspace() or not ch.isprintable() or ch in "/?#@" for ch in value
    ):
        raise PydanticCustomError(kind, "Not valid.")
    return value


@dataclass(frozen=True, config=_FORMS)
class EmailForm:
    host: StrictStr
    port: Annotated[StrictInt, Field(ge=1, le=65_535)]
    security: Literal["starttls", "ssl", "none"]
    # Both empty for a server that takes mail without signing in; a password alone is refused,
    # since an address cannot carry one without a user name.
    username: StrictStr
    password: StrictStr
    sender: StrictStr
    recipient: StrictStr
    # Empty sends from the bare address. It travels inside the sealed address, so a channel
    # added before it has none until its address is replaced.
    sender_name: StrictStr = ""

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        if len(value) <= 253 and _HOSTNAME.fullmatch(value):
            return value
        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise PydanticCustomError("host", "Not a host.") from None
        return value

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        if len(value) > MAX_USERNAME or not _printable(value):
            raise PydanticCustomError("username", "Not a user name.")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: str, info: ValidationInfo) -> str:
        if len(value) > MAX_PASSWORD or not _printable(value):
            raise PydanticCustomError("password", "Not a password.")
        # Only when the user name itself passed, so that one mistake is reported once.
        if value and info.data.get("username") == "":
            raise PydanticCustomError("password_without_username", "No user name.")
        return value

    @field_validator("sender", "recipient")
    @classmethod
    def _email(cls, value: str) -> str:
        if len(value) > MAX_EMAIL or not _printable(value) or not _EMAIL.fullmatch(value):
            raise PydanticCustomError("email", "Not an email address.")
        return value

    @field_validator("sender_name")
    @classmethod
    def _sender_name(cls, value: str) -> str:
        if (
            len(value) > MAX_SENDER_NAME
            or value != value.strip(" ")
            or "  " in value
            or not all(ch.isalnum() or ch == " " or ch in _SENDER_NAME_PUNCTUATION for ch in value)
            # The name is shown in the mail client, so what looks like a secret is refused as it
            # is in a channel's name.
            or Redactor().redact(value) != value
        ):
            raise PydanticCustomError("sender_name", "Not a sender name.")
        return value


@dataclass(frozen=True, config=_FORMS)
class PushoverForm:
    user_key: StrictStr
    app_token: StrictStr
    device: StrictStr | None
    priority: Annotated[StrictInt, Field(ge=-2, le=2)]

    @field_validator("user_key", "app_token", "device")
    @classmethod
    def _plain(cls, value: str | None) -> str | None:
        return None if value is None else _token(value, "token")


def _q(part: str) -> str:
    return quote(part, safe="")


def email_url(form: EmailForm) -> str:
    host = form.host
    if ":" in host:
        host = f"[{host}]"
    login = ""
    if form.username:
        login = _q(form.username)
        if form.password:
            login += ":" + _q(form.password)
        login += "@"
    scheme = "mailto" if form.security == "none" else "mailtos"
    # `smtp` names the server as typed, since Apprise otherwise swaps a well-known provider's
    # domain for its own idea of that provider's server and user.
    query = "&".join(
        f"{name}={_q(value)}"
        for name, value in (
            ("smtp", form.host),
            ("mode", _SECURITY_MODE[form.security]),
            ("from", f"{form.sender_name} <{form.sender}>" if form.sender_name else form.sender),
            ("to", form.recipient),
        )
    )
    return f"{scheme}://{login}{host}:{form.port}/?{query}"


def pushover_url(form: PushoverForm) -> str:
    device = "" if form.device is None else _q(form.device)
    return f"pover://{_q(form.user_key)}@{_q(form.app_token)}/{device}?priority={form.priority}"


def check_url(url: str) -> str | None:
    """None when Apprise can use the address, else the sentence that says it cannot."""
    if not 0 < len(url) <= MAX_URL or any(ch.isspace() or not ch.isprintable() for ch in url):
        return ADDRESS
    try:
        found = apprise.Apprise.instantiate(url, asset=ASSET)
    except Exception:
        # Whatever it was, its text may quote the address.
        return ADDRESS
    return None if found is not None else ADDRESS
