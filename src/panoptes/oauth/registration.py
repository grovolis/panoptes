"""Reading a client's registration request (RFC 7591) into what the hub will keep, or the error
RFC 7591 names for why not.

The hub registers public clients with PKCE and nothing else: the authorisation code with refresh,
`code` as the only response type, no secret. What a client leaves out is registered as the hub
offers it and said so in the answer, as RFC 7591 allows. Metadata whose use would need the hub to
fetch something, or to show or run what a stranger supplied (keys, logos, pages, a software
statement), is refused rather than stored; anything else the hub does not understand is passed
over, kept nowhere.
"""

import json
from dataclasses import dataclass
from typing import Any

from panoptes.oauth.clients import registered_callback
from panoptes.oauth.provider import Refusal
from panoptes.store.grants import grant_name

GRANT_TYPES = ("authorization_code", "refresh_token")
RESPONSE_TYPES = ("code",)
# Room for a web callback and a few loopback ones; more is not a client the owner is connecting.
MAX_REDIRECTS = 5
# Shown on the consent page when a client gives no name of its own.
UNNAMED = "An unnamed program"
# Each would have the hub fetch an address, or show or trust what a stranger supplied, so a client
# that sends one is refused rather than registered without it. Localised forms (`logo_uri#ja`)
# count as the field they translate.
REFUSED_FIELDS = frozenset({"jwks_uri", "jwks", "logo_uri", "client_uri", "policy_uri", "tos_uri"})


@dataclass(frozen=True)
class Registration:
    name: str
    redirect_uris: tuple[str, ...]


BAD_REDIRECT = Refusal(
    "invalid_redirect_uri",
    "Each redirect URI must be an https address of a host by name with a path, or http to "
    "127.0.0.1 or localhost with a port and a path; at most five.",
)
NOT_JSON = Refusal("invalid_client_metadata", "The request must be one JSON object.")
REFUSED = Refusal(
    "invalid_client_metadata",
    "Keys, logos and the addresses of pages are not registered: this hub fetches nothing.",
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
    "client_name must be 1 to 60 characters, and hold no token or password.",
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


def _strings(value: object) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return value


def registration(found: dict[str, Any]) -> Registration | Refusal:
    """What the hub will register for this request, or why it will not."""
    if "software_statement" in found:
        return STATEMENT
    if any(key.split("#", 1)[0] in REFUSED_FIELDS for key in found):
        return REFUSED
    uris = _strings(found.get("redirect_uris"))
    if not uris or len(uris) > MAX_REDIRECTS or not all(map(registered_callback, uris)):
        return BAD_REDIRECT
    if found.get("token_endpoint_auth_method", "none") != "none":
        return PUBLIC_ONLY
    grant_types = _strings(found.get("grant_types", ["authorization_code"]))
    if not grant_types or "authorization_code" not in grant_types:
        return GRANTS
    if not set(grant_types) <= set(GRANT_TYPES):
        return GRANTS
    if _strings(found.get("response_types", ["code"])) != list(RESPONSE_TYPES):
        return GRANTS
    given = found.get("client_name", UNNAMED)
    # Self-asserted, so held to the rules a token's name is, and shown as text beside the id.
    name = grant_name(given) if isinstance(given, str) else None
    if name is None:
        return BAD_NAME
    return Registration(name=name, redirect_uris=tuple(dict.fromkeys(uris)))
