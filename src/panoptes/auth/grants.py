"""What a program is let do, and the tokens that carry it.

Each token is opaque, typed by its prefix so that one pasted in the wrong place, or found in a
log, says what it is; the redaction rules know the four prefixes. Only the hash of a token is
stored, as `sessions.token_hash` makes it.
"""

import re
import secrets
from enum import StrEnum
from typing import Literal

# The listener a grant was made for: the hub's own port, or the public one a proxy points at.
Audience = Literal["lan", "public"]
Privacy = Literal["standard", "strict"]

OWNER_PREFIX = "pno_"
ACCESS_PREFIX = "pna_"
REFRESH_PREFIX = "pnr_"
CODE_PREFIX = "pnc_"

# Any of the four, as `_token` makes them: the prefix and `secrets.token_urlsafe(32)`'s 43
# characters. The redaction rule in `pipeline/redaction/shapes.py` is the same shape.
_TOKEN = re.compile(r"pn[oarc]_[A-Za-z0-9_-]{43}")


class Scope(StrEnum):
    READ = "read"
    LOGS = "logs"
    ACT = "act"
    # The owner's own app: what the owner does in the web app, but change settings, sources,
    # channels and sign-in. Never given to any client but that app (`oauth/clients.py`).
    OWNER = "owner"


class UnknownScope(ValueError):
    """A scope that is none of Panoptes's own."""


def parse_scopes(text: str) -> frozenset[Scope]:
    """The scopes a space-separated list names, with `read`, which every grant holds."""
    try:
        return frozenset({Scope.READ, *(Scope(word) for word in text.split())})
    except ValueError:
        raise UnknownScope from None


def _token(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def carries_token(text: str) -> bool:
    """Whether a Panoptes token appears anywhere in the text."""
    return _TOKEN.search(text) is not None


def new_owner_token() -> str:
    return _token(OWNER_PREFIX)


def new_access_token() -> str:
    return _token(ACCESS_PREFIX)


def new_refresh_token() -> str:
    return _token(REFRESH_PREFIX)


def new_code() -> str:
    return _token(CODE_PREFIX)
