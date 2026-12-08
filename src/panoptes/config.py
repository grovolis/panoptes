import ipaddress
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BeforeValidator, SecretStr, ValidationError
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from panoptes.errors import StartupError, blank_setting, invalid_setting
from panoptes.ports import DEFAULT_PORT, RULE, parse_port

_PREFIX = "PANOPTES_"

_DOCKER_HOST_RULE = (
    "unix:// followed by the path of a socket, tcp:// followed by a host and port, or none"
)


def _parse_docker_host(value: object) -> object:
    if not isinstance(value, str):
        return value
    if value.lower() == "none":
        return None
    for scheme in ("unix://", "tcp://"):
        if value.startswith(scheme) and len(value) > len(scheme):
            return value
    raise ValueError(_DOCKER_HOST_RULE)


_TRUSTED_PROXIES_RULE = (
    "IP addresses or networks separated by commas, such as 172.18.0.2 or 172.18.0.0/16, "
    "but not networks that individually or together cover every address"
)


def _parse_trusted_proxies(value: object) -> object:
    # An entry that is not an address would trust no one, so a typing mistake would go unnoticed
    # without this check. "*" and a network of every address (0.0.0.0/0, ::/0, and
    # ::ffff:0.0.0.0/96, which is read as every IPv4 address) are refused: every client could
    # then name its own address and step around the lockout. So are entries that add up to one,
    # such as 0.0.0.0/1 with 128.0.0.0/1, with an IPv4-mapped network counted as IPv4 since that
    # is how the peer is compared.
    if not isinstance(value, str) or not value:
        return value
    entries = [entry.strip() for entry in value.split(",")]
    v4: list[ipaddress.IPv4Network] = []
    v6: list[ipaddress.IPv6Network] = []
    for entry in entries:
        try:
            if "/" in entry:
                network = ipaddress.ip_network(entry)
                mapped = isinstance(network, ipaddress.IPv6Network) and (
                    network.network_address.ipv4_mapped is not None
                )
                if network.prefixlen == 0 or (mapped and network.prefixlen <= 96):
                    raise ValueError(entry)
            else:
                network = ipaddress.ip_network(ipaddress.ip_address(entry))
            if isinstance(network, ipaddress.IPv6Network):
                mapped_address = network.network_address.ipv4_mapped
                if mapped_address is not None and network.prefixlen >= 96:
                    v4.append(ipaddress.IPv4Network((mapped_address, network.prefixlen - 96)))
                else:
                    v6.append(network)
            else:
                v4.append(network)
        except ValueError:
            raise ValueError(_TRUSTED_PROXIES_RULE) from None
    if any(n.prefixlen == 0 for n in ipaddress.collapse_addresses(v4)) or any(
        n.prefixlen == 0 for n in ipaddress.collapse_addresses(v6)
    ):
        raise ValueError(_TRUSTED_PROXIES_RULE)
    return ",".join(entries)


_IMAGE_RULE = (
    "an image reference of letters, digits and . _ / : @ -, starting with a letter or digit, "
    "at most 255 characters"
)
# The reference goes into the snippet's YAML unquoted, so nothing that could end the line, start a
# comment or open a quoted string is let in.
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}")


def _check_image(value: object) -> object:
    if isinstance(value, str) and not _IMAGE.fullmatch(value):
        raise ValueError(_IMAGE_RULE)
    return value


_KEY_LENGTH_RULE = "at least 32 characters long"
_SECRET_KEY_LENGTH = 32


def _check_secret_key(value: object) -> object:
    if isinstance(value, str) and len(value) < _SECRET_KEY_LENGTH:
        raise ValueError(_KEY_LENGTH_RULE)
    return value


_ORIGIN_RULE = "an https:// address with no path, such as https://panoptes.example.test"
_LAN_ORIGIN_RULE = (
    "an https:// address with no path, such as https://hub.example.test, or http:// for this "
    "machine only"
)
_DEFAULT_PORTS = {"https": 443, "http": 80}
# A host name or address as a browser writes it in an origin, without anything a URL parser
# might read another way.
_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_HOST = re.compile(rf"(?:{_LABEL}\.)*{_LABEL}|\[[0-9a-f:.]*[0-9a-f][0-9a-f:.]*\]")


def _origin(value: str, *, http_on_loopback: bool) -> str:
    """The address as the origin a browser sends for it: scheme, host and a port other than the
    scheme's own, in lower case. OAuth's issuer and the resource are these, and a request's
    Origin is compared with them, so anything a browser would not put in an origin is refused
    rather than dropped."""
    if (
        any(mark in value for mark in "?#@\\ ")
        or not value.isascii()
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)
    ):
        raise ValueError(value)
    parts = urlsplit(value.lower())
    host = parts.netloc.rsplit(":", 1)[0] if not parts.netloc.endswith("]") else parts.netloc
    if not _HOST.fullmatch(host) or parts.path not in ("", "/"):
        raise ValueError(value)
    port = parts.port  # raises ValueError for one out of range
    if port == 0:
        raise ValueError(value)
    loopback = (parts.hostname or "") in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme != "https" and not (parts.scheme == "http" and http_on_loopback and loopback):
        raise ValueError(value)
    shown_port = "" if port is None or port == _DEFAULT_PORTS[parts.scheme] else f":{port}"
    return f"{parts.scheme}://{host}{shown_port}"


def _optional_port(value: object) -> object:
    # Settings check their defaults too, and this one is None.
    return None if value is None else parse_port(value)


def _check_public_url(value: object) -> object:
    return _origin(value, http_on_loopback=False) if isinstance(value, str) else value


def _check_lan_url(value: object) -> object:
    return _origin(value, http_on_loopback=True) if isinstance(value, str) else value


def _check_push_relay(value: object) -> object:
    # An origin, https only: the relay is reached over the internet.
    return _origin(value, http_on_loopback=False) if isinstance(value, str) else value


# Plain-language rules for the message shown when a value is rejected. Pydantic's own wording
# names types and parsing internals, which means nothing to someone editing a compose file.
_RULES = {
    "port": RULE,
    "log_level": "one of debug, info, warning or error",
    "trusted_proxies": _TRUSTED_PROXIES_RULE,
    "image": _IMAGE_RULE,
    "public_port": RULE,
}

# Addresses can carry a user name and password, so a refused one is never repeated.
_UNREPEATED = {
    "public_url": _ORIGIN_RULE,
    "lan_url": _LAN_ORIGIN_RULE,
    "push_relay": _ORIGIN_RULE,
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=_PREFIX)

    data_dir: Path = Path("/data")
    # A container has to listen on every interface for its published port to reach it.
    host: str = "0.0.0.0"  # noqa: S104
    port: Annotated[int, BeforeValidator(parse_port)] = DEFAULT_PORT
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    web_dir: Path | None = None
    # None turns the local Docker source off.
    docker_host: Annotated[str | None, BeforeValidator(_parse_docker_host)] = (
        "unix:///var/run/docker.sock"
    )
    # The hub (`api/forwarded.py`) takes the client address and scheme from X-Forwarded-For and
    # X-Forwarded-Proto only on connections from these. Empty trusts no one.
    trusted_proxies: Annotated[str, BeforeValidator(_parse_trusted_proxies)] = ""
    # Seals the secrets the database holds. None keeps a generated key in the data directory.
    secret_key: Annotated[SecretStr | None, BeforeValidator(_check_secret_key)] = None
    # Sign-in through an authenticating proxy needs all three of these and `trusted_proxies`.
    # Neither is checked here: a half-set pair turns it off with a warning, and does not stop
    # the hub, so that the way in the proxy was meant to replace still works (`auth/proxy.py`).
    proxy_user_header: str = ""
    proxy_secret: SecretStr | None = None
    # The host names the hub answers to, separated by commas; empty answers to any. Loopback
    # names are always answered, for the container's own health check (`api/headers.py`).
    allowed_hosts: str = ""
    # What an agent's snippet runs. The image sets it to its own reference, so that a host runs
    # the hub's version; a hub run from the source names the latest build of main.
    image: Annotated[str, BeforeValidator(_check_image)] = "ghcr.io/grovolis/panoptes:edge"
    # A second port that serves only what a connector from outside needs (`api/public_app.py`),
    # for a reverse proxy to publish. None leaves it closed.
    public_port: Annotated[int | None, BeforeValidator(_optional_port)] = None
    # Where the reverse proxy publishes the public port, and where the hub's own port is reached:
    # each is the audience of the grants made for its listener and the issuer OAuth names there,
    # never taken from a request's Host. OAuth is offered on a listener only when its address is
    # set.
    public_url: Annotated[str | None, BeforeValidator(_check_public_url)] = None
    lan_url: Annotated[str | None, BeforeValidator(_check_lan_url)] = None
    # Where alerts for a phone the owner's app paired go (`notify/push.py`): the project's relay,
    # which sees only the phone's token and a sealed blob. Unset, a phone can pair but hears
    # nothing, and Settings, Diagnostics says so.
    push_relay: Annotated[str | None, BeforeValidator(_check_push_relay)] = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "panoptes.db"

    @property
    def docker_socket(self) -> Path | None:
        if self.docker_host is None or not self.docker_host.startswith("unix://"):
            return None
        return Path(self.docker_host.removeprefix("unix://"))


class _MappingSettings(Settings):
    """Settings that read only the values passed in, never the process environment."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    source = os.environ if env is None else env
    values: dict[str, Any] = {}
    for name in Settings.model_fields:
        variable = _PREFIX + name.upper()
        if variable not in source:
            continue
        value = source[variable].strip()
        if not value:
            raise blank_setting(variable, source[variable])
        values[name] = value
    try:
        settings = _MappingSettings(**values)
    except ValidationError as error:
        problem = error.errors()[0]
        name = str(problem["loc"][0])
        if name == "docker_host":
            # The value is not repeated: an address can hold a user name and password.
            raise StartupError(f"{_PREFIX}DOCKER_HOST must be {_DOCKER_HOST_RULE}.") from None
        if name == "secret_key":
            raise StartupError(f"{_PREFIX}SECRET_KEY must be {_KEY_LENGTH_RULE}.") from None
        if name in _UNREPEATED:
            raise StartupError(f"{_PREFIX}{name.upper()} must be {_UNREPEATED[name]}.") from None
        rule = _RULES.get(name, problem["msg"].removeprefix("Input should be "))
        raise invalid_setting(_PREFIX + name.upper(), rule, problem["input"]) from None
    if settings.public_port is not None and settings.public_url is None:
        raise StartupError(
            f"{_PREFIX}PUBLIC_PORT needs {_PREFIX}PUBLIC_URL, the https:// address your reverse "
            "proxy publishes it at: without it, connectors could not find how to sign in."
        )
    if settings.public_port == settings.port:
        raise StartupError(
            f"{_PREFIX}PUBLIC_PORT must differ from {_PREFIX}PORT ({settings.port}): the public "
            "listener serves less than the hub's own port, so it needs a port of its own."
        )
    return settings
