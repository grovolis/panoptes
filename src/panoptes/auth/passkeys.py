import hmac
import ipaddress
import json
import logging
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.parse_registration_credential_json import (
    parse_registration_credential_json,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialCreationOptions,
    PublicKeyCredentialDescriptor,
    PublicKeyCredentialRequestOptions,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from panoptes.store.passkeys import StoredPasskey

logger = logging.getLogger(__name__)

RP_NAME = "Panoptes"
# The hub has one account, so every passkey belongs to the same user, and a fixed handle keeps
# the owner's name out of the user id the authenticator stores.
USER_ID = b"panoptes"
ALGORITHMS = [
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]
CHALLENGE_MS = 5 * 60 * 1000
# For each purpose, so that sign-in attempts from anyone cannot push out a signed-in owner's
# register or confirm challenge.
MAX_CHALLENGES = 100
# For each address or session: one asking again and again pushes out its own oldest, so that a
# flood from one address cannot push out the owner's challenge while they are at the
# authenticator.
MAX_PER_BINDING = 5
CHALLENGE_BYTES = 32
PURPOSES = frozenset({"sign-in", "register", "confirm"})

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PORT = re.compile(r"[0-9]{1,5}")
_DEFAULT_PORT = {"http": 80, "https": 443}


class PasskeyRefused(Exception):
    """A passkey's answer did not verify. It has no message, so nothing from the answer leaks."""


@dataclass(frozen=True)
class Party:
    rp_id: str
    origin: str


@dataclass(frozen=True)
class NewPasskey:
    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: tuple[str, ...]


def _hostname(host: str) -> str | None:
    # A browser keeps a trailing dot in the origin, which then no rp_id we could give matches, so
    # passkeys are not offered there.
    if host.endswith("."):
        return None
    host = host.lower()
    if not host or len(host) > 253:
        return None
    labels = host.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels):
        return None
    # A browser reads a name whose last label is a number as an IPv4 address, `10.1` included,
    # and an address can never be a relying party ID.
    if labels[-1].isdigit():
        return None
    return host


def party_of(scheme: str, host_header: str) -> Party | None:
    """The relying party for a request, or None where passkeys cannot work."""
    if scheme not in _DEFAULT_PORT:
        return None
    if host_header.startswith("["):
        return None
    name, colon, port_text = host_header.partition(":")
    port: int | None = None
    if colon:
        if not _PORT.fullmatch(port_text) or not 0 < int(port_text) < 65536:
            return None
        port = int(port_text)
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return None
    hostname = _hostname(name)
    if hostname is None:
        return None
    # A browser treats only https and localhost as a secure context, and offers passkeys nowhere
    # else.
    if scheme == "http" and hostname != "localhost":
        return None
    origin = f"{scheme}://{hostname}"
    if port is not None and port != _DEFAULT_PORT[scheme]:
        origin += f":{port}"
    return Party(rp_id=hostname, origin=origin)


@dataclass(frozen=True)
class _Held:
    purpose: str
    bound: str
    challenge: bytes
    issued_ms: int


class Challenges:
    """The challenges given out and not yet answered, each good for one answer.

    Held in memory, since the hub is one process; a restart drops them and costs a retry. Every
    caller is on the one event loop, so no lock is needed.
    """

    def __init__(self, clock: Callable[[], int]) -> None:
        self._clock = clock
        self._held: dict[str, _Held] = {}

    def __len__(self) -> int:
        return len(self._held)

    def issue(self, purpose: str, *, bound: str) -> tuple[str, bytes]:
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose {purpose!r}")
        now_ms = self._clock()
        self._held = {
            key: held for key, held in self._held.items() if not self._expired(held, now_ms)
        }
        # Dicts keep their insertion order, so the first of a purpose is its oldest.
        mine = [
            key
            for key, held in self._held.items()
            if held.purpose == purpose and held.bound == bound
        ]
        for key in mine[: max(len(mine) - MAX_PER_BINDING + 1, 0)]:
            del self._held[key]
        same = [key for key, held in self._held.items() if held.purpose == purpose]
        for key in same[: max(len(same) - MAX_CHALLENGES + 1, 0)]:
            del self._held[key]
        challenge_id = secrets.token_urlsafe(24)
        challenge = secrets.token_bytes(CHALLENGE_BYTES)
        self._held[challenge_id] = _Held(purpose, bound, challenge, now_ms)
        return challenge_id, challenge

    def take(self, challenge_id: str, purpose: str, *, bound: str) -> bytes | None:
        # Taken out whatever follows, so that a wrong guess at the purpose or binding spends it.
        held = self._held.pop(challenge_id, None)
        if held is None or self._expired(held, self._clock()):
            return None
        if held.purpose != purpose or not hmac.compare_digest(held.bound.encode(), bound.encode()):
            return None
        return held.challenge

    @staticmethod
    def _expired(held: _Held, now_ms: int) -> bool:
        return now_ms - held.issued_ms >= CHALLENGE_MS


def _descriptors(credential_ids: Sequence[bytes]) -> list[PublicKeyCredentialDescriptor]:
    return [PublicKeyCredentialDescriptor(id=credential_id) for credential_id in credential_ids]


def _json_ready(
    options: PublicKeyCredentialCreationOptions | PublicKeyCredentialRequestOptions,
) -> dict[str, object]:
    return cast(dict[str, object], json.loads(options_to_json(options)))


def registration_options(
    party: Party, *, user_name: str, challenge: bytes, exclude: Sequence[bytes]
) -> dict[str, object]:
    options = generate_registration_options(
        rp_id=party.rp_id,
        rp_name=RP_NAME,
        user_name=user_name,
        user_id=USER_ID,
        challenge=challenge,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_descriptors(exclude),
        supported_pub_key_algs=ALGORITHMS,
    )
    return _json_ready(options)


def authentication_options(
    party: Party, *, challenge: bytes, allow: Sequence[bytes] = ()
) -> dict[str, object]:
    options = generate_authentication_options(
        rp_id=party.rp_id,
        challenge=challenge,
        allow_credentials=_descriptors(allow),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return _json_ready(options)


def credential_id_of(credential: Mapping[str, object]) -> bytes | None:
    raw_id = credential.get("rawId")
    if not isinstance(raw_id, str) or not raw_id:
        return None
    try:
        return base64url_to_bytes(raw_id) or None
    except ValueError:
        return None


# The answers come from the browser and are hostile input: the library raises its own errors
# for most faults but lets others through (bad base64, a malformed key), and every one of them
# is a refusal. Its messages quote the answer, so none of them is kept.


def verify_registration(
    party: Party, credential: Mapping[str, object], challenge: bytes
) -> NewPasskey:
    try:
        parsed = parse_registration_credential_json(dict(credential))
        verified = verify_registration_response(
            credential=parsed,
            expected_challenge=challenge,
            expected_rp_id=party.rp_id,
            expected_origin=party.origin,
            require_user_verification=True,
            supported_pub_key_algs=ALGORITHMS,
        )
    except Exception:
        raise PasskeyRefused() from None
    transports = tuple(transport.value for transport in parsed.response.transports or ())
    return NewPasskey(
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        transports=transports,
    )


def verify_assertion(
    party: Party, credential: Mapping[str, object], challenge: bytes, stored: StoredPasskey
) -> int:
    """The passkey's new signature count, once its answer verifies."""
    credential_id = credential_id_of(credential)
    if (
        credential_id is None
        or not hmac.compare_digest(credential_id, stored.credential_id)
        or stored.rp_id != party.rp_id
    ):
        raise PasskeyRefused()
    try:
        verified = verify_authentication_response(
            credential=dict(credential),
            expected_challenge=challenge,
            expected_rp_id=party.rp_id,
            expected_origin=party.origin,
            credential_public_key=stored.public_key,
            # The count is checked below, once the signature holds, so that a count going
            # backwards is told apart from any other fault and logged.
            credential_current_sign_count=0,
            require_user_verification=True,
        )
    except Exception:
        raise PasskeyRefused() from None
    count = verified.new_sign_count
    # Most passkeys always report zero and are not counted. One that counts must move forward,
    # or the passkey may have been copied.
    if (count > 0 or stored.sign_count > 0) and count <= stored.sign_count:
        logger.warning(
            "Passkey %d was refused: its signature count did not go up, which can mean it was "
            "copied.",
            stored.id,
        )
        raise PasskeyRefused()
    return count
