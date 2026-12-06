"""Reading a client's registration request (RFC 7591) into what the hub will keep, or the error
RFC 7591 names for why not.

The hub registers public clients with PKCE and nothing else: the authorisation code with refresh,
`code` as the only response type, no secret. What a client leaves out is registered as the hub
offers it and said so in the answer, as RFC 7591 allows. Keys and a software statement, which a
server would have to fetch or trust, are refused; everything else the hub does not use, the
addresses of a logo or of pages among it and grant types beyond the two, is dropped, never kept,
shown or fetched, since desktop clients send them as a matter of course.
"""

import json
import unicodedata
from dataclasses import dataclass
from typing import Any

from panoptes.oauth.clients import registered_callback
from panoptes.oauth.provider import Refusal
from panoptes.pipeline.redaction.text import IGNORABLE
from panoptes.store.grants import grant_name

GRANT_TYPES = ("authorization_code", "refresh_token")
RESPONSE_TYPES = ("code",)
# Room for a client's web and loopback callbacks; more is not a client the owner is connecting.
MAX_REDIRECTS = 10
# Shown on the consent page when a client gives no name of its own.
UNNAMED = "An unnamed program"
# Keys a server would fetch or trust to check what the client signs, which a public client with
# PKCE has no use for: a client sending them expects them used, so it is refused, not misled.
REFUSED_FIELDS = frozenset({"jwks_uri", "jwks"})


@dataclass(frozen=True)
class Registration:
    name: str
    redirect_uris: tuple[str, ...]


BAD_REDIRECT = Refusal(
    "invalid_redirect_uri",
    "Each redirect URI must be an https address of a host by name with a path, or http to "
    "127.0.0.1 or localhost with a path; at most ten, and none another client's.",
)
NOT_JSON = Refusal("invalid_client_metadata", "The request must be one JSON object.")
REFUSED = Refusal(
    "invalid_client_metadata", "Keys are not registered: clients here are public, with PKCE."
)
STATEMENT = Refusal("unapproved_software_statement", "This hub takes no software statement.")
PUBLIC_ONLY = Refusal(
    "invalid_client_metadata",
    "Only public clients are registered: token_endpoint_auth_method none, with PKCE.",
)
GRANTS = Refusal(
    "invalid_client_metadata",
    "Only the grant types authorization_code and refresh_token, and the response type code.",
)
BAD_NAME = Refusal(
    "invalid_client_metadata",
    "client_name must be 1 to 60 characters with a letter or a digit, and hold no token or "
    "password.",
)


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError
    return found


def _constant(_name: str) -> None:
    raise ValueError


def read_request(content_type: str, body: bytes) -> dict[str, Any] | Refusal:
    """The request's members, or a refusal for anything but one JSON object of UTF-8 text with
    each member given once."""
    if content_type.split(";")[0].strip().lower() != "application/json":
        return NOT_JSON
    try:
        found = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except UnicodeDecodeError, ValueError, RecursionError:
        return NOT_JSON
    return found if isinstance(found, dict) else NOT_JSON


def _legible(name: str) -> bool:
    """Whether a name shows at least one letter or digit, so that one drawn as nothing, or as
    punctuation alone, cannot stand beside a client id looking blank."""
    seen = IGNORABLE.sub("", name)
    return any(unicodedata.category(c)[0] in "LN" for c in seen)


def _strings(value: object) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return value


def registration(found: dict[str, Any]) -> Registration | Refusal:
    """What the hub will register for this request, or why it will not."""
    if "software_statement" in found:
        return STATEMENT
    if any(key in REFUSED_FIELDS for key in found):
        return REFUSED
    uris = _strings(found.get("redirect_uris"))
    if not uris or len(uris) > MAX_REDIRECTS or not all(map(registered_callback, uris)):
        return BAD_REDIRECT
    if found.get("token_endpoint_auth_method", "none") != "none":
        return PUBLIC_ONLY
    grant_types = _strings(found.get("grant_types", ["authorization_code"]))
    # Any others are dropped, as RFC 7591 lets a server do: the answer says what was registered.
    if not grant_types or "authorization_code" not in grant_types:
        return GRANTS
    if _strings(found.get("response_types", ["code"])) != list(RESPONSE_TYPES):
        return GRANTS
    given = found.get("client_name", UNNAMED)
    # Self-asserted, so held to the rules a token's name is, and shown as text beside the id.
    name = grant_name(given) if isinstance(given, str) else None
    if name is None or not _legible(name):
        return BAD_NAME
    return Registration(name=name, redirect_uris=tuple(dict.fromkeys(uris)))
