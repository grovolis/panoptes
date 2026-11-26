import re
from dataclasses import dataclass, field

from panoptes.config import Settings

SECRET_HEADER = "x-panoptes-proxy-secret"  # noqa: S105  (a header name)
MIN_SECRET_LENGTH = 32

# Headers the hub already reads for something else. A proxy user header that shared one would let
# a client's own value, or the hub's own reading of it, stand in for the user name.
RESERVED = frozenset(
    {
        "host",
        "cookie",
        "origin",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-forwarded-host",
        "x-csrf-token",
        SECRET_HEADER,
        "authorization",
        "content-type",
        "content-length",
    }
)

FORWARDED_PREFIX = "x-forwarded-"
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
_USER_HEADER = "PANOPTES_PROXY_USER_HEADER"
_SECRET = "PANOPTES_PROXY_SECRET"  # noqa: S105  (a variable name)
_TRUSTED = "PANOPTES_TRUSTED_PROXIES"
HALF_SET_UP = "Sign-in through a proxy is half set up: "


@dataclass(frozen=True)
class ProxySettings:
    header: str
    # Held as bytes for a constant-time comparison, and out of the repr so that a log line or a
    # traceback that shows the settings never shows it.
    secret: bytes = field(repr=False)
    trusted: str


def _secret_flaw(secret: str) -> str | None:
    if not (secret.isascii() and secret.isprintable()):
        # A proxy may send a non-ASCII value in another encoding, and it would never match.
        return f"{_SECRET} must be printable ASCII characters only"
    if len(secret) < MIN_SECRET_LENGTH:
        return f"{_SECRET} must be {MIN_SECRET_LENGTH} characters or more"
    return None


def proxy_secret(settings: Settings) -> bytes | None:
    """The proxy's secret when it is valid on its own terms, whether or not the rest is set.

    The forwarded headers are believed only from a proxy that sends it, so a secret that is set
    protects them even while header sign-in is half set up.
    """
    secret = settings.proxy_secret.get_secret_value() if settings.proxy_secret else ""
    if not secret or _secret_flaw(secret) is not None:
        return None
    return secret.encode()


def proxy_settings(settings: Settings) -> tuple[ProxySettings | None, str | None]:
    """The settings for sign-in through a proxy when all three are set and valid.

    Anything less turns it off rather than stopping the hub, with a sentence that names the
    variables and never a value. The trusted proxies alone are not a start, and neither are they
    with a valid secret and no header: forwarded headers use them without it, gated by the secret.
    """
    header = settings.proxy_user_header
    secret = settings.proxy_secret.get_secret_value() if settings.proxy_secret else ""
    trusted = settings.trusted_proxies
    if not header and not secret:
        return None, None
    if not header and trusted:
        # Without a header, only a flaw in the secret is worth saying: it would gate nothing.
        flaw = _secret_flaw(secret)
        return None, None if flaw is None else f"{HALF_SET_UP}{flaw}."
    problems = []
    if not header:
        problems.append(f"{_USER_HEADER} is not set")
    elif not _HEADER_NAME.fullmatch(header):
        problems.append(
            f"{_USER_HEADER} must be a header name of letters, digits and hyphens, "
            "at most 64 characters"
        )
    elif header.lower() in RESERVED or header.lower().startswith(FORWARDED_PREFIX):
        problems.append(f"{_USER_HEADER} must not name a header Panoptes uses itself")
    if not secret:
        problems.append(f"{_SECRET} is not set")
    elif (flaw := _secret_flaw(secret)) is not None:
        problems.append(flaw)
    if not trusted:
        problems.append(f"{_TRUSTED} is not set")
    if problems:
        return None, f"{HALF_SET_UP}{'; '.join(problems)}."
    return ProxySettings(header, secret.encode(), trusted), None
