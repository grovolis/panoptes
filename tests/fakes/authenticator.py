"""A software passkey, as a browser and a platform authenticator would answer the hub together.

It makes ES256 credentials, builds the authenticator data and the `none` attestation by hand
and answers in the shape of `PublicKeyCredential.toJSON()`, so that a test drives the hub's
ceremonies as a browser would. Its origin and whether it verifies the user can be changed between
calls, and a counting one can be told to send a lower count.
"""

import base64
import hashlib
import json
import secrets
import struct
from dataclasses import dataclass
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ES256 = -7
_UP = 0x01
_UV = 0x04
_AT = 0x40
# A `none` attestation carries no authenticator model, so the AAGUID is all zeros.
_AAGUID = bytes(16)


def b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def from_b64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@dataclass
class _Credential:
    key: ec.EllipticCurvePrivateKey
    rp_id: str
    user_handle: bytes


class SoftAuthenticator:
    def __init__(self, origin: str, *, user_verified: bool = True, counts: bool = False) -> None:
        self.origin = origin
        self.user_verified = user_verified
        self.counts = counts
        self.credentials: dict[bytes, _Credential] = {}
        # One counter for every credential, as some security keys keep.
        self._count = 0

    def rewind(self) -> None:
        self._count = max(self._count - 2, -1)

    def create(self, options: dict[str, Any]) -> dict[str, Any]:
        rp_id = options["rp"]["id"]
        key = ec.generate_private_key(ec.SECP256R1())
        credential_id = secrets.token_bytes(16)
        self.credentials[credential_id] = _Credential(
            key=key, rp_id=rp_id, user_handle=from_b64url(options["user"]["id"])
        )
        public = key.public_key().public_numbers()
        cose_key = cbor2.dumps(
            {
                1: 2,
                3: ES256,
                -1: 1,
                -2: public.x.to_bytes(32, "big"),
                -3: public.y.to_bytes(32, "big"),
            }
        )
        attested = _AAGUID + struct.pack(">H", len(credential_id)) + credential_id + cose_key
        auth_data = self._auth_data(rp_id, _AT, self._count if self.counts else 0) + attested
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        spki = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return {
            "id": b64url(credential_id),
            "rawId": b64url(credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(self._client_data("webauthn.create", options)),
                "attestationObject": b64url(attestation),
                "authenticatorData": b64url(auth_data),
                "transports": ["internal"],
                "publicKey": b64url(spki),
                "publicKeyAlgorithm": ES256,
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }

    def get(self, options: dict[str, Any]) -> dict[str, Any]:
        rp_id = options["rpId"]
        allowed = {from_b64url(entry["id"]) for entry in options.get("allowCredentials", [])}
        found = [
            (credential_id, credential)
            for credential_id, credential in self.credentials.items()
            if credential.rp_id == rp_id and (not allowed or credential_id in allowed)
        ]
        if not found:
            raise LookupError("no credential for this relying party")
        credential_id, credential = found[-1]
        if self.counts:
            self._count += 1
        auth_data = self._auth_data(rp_id, 0, max(self._count, 0) if self.counts else 0)
        client_data = self._client_data("webauthn.get", options)
        signature = credential.key.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": b64url(credential_id),
            "rawId": b64url(credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "authenticatorData": b64url(auth_data),
                "signature": b64url(signature),
                "userHandle": b64url(credential.user_handle),
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }

    def _auth_data(self, rp_id: str, extra_flags: int, count: int) -> bytes:
        flags = _UP | extra_flags | (_UV if self.user_verified else 0)
        rp_id_hash = hashlib.sha256(rp_id.encode()).digest()
        return rp_id_hash + bytes([flags]) + struct.pack(">I", count)

    def _client_data(self, kind: str, options: dict[str, Any]) -> bytes:
        return json.dumps(
            {
                "type": kind,
                "challenge": options["challenge"],
                "origin": self.origin,
                "crossOrigin": False,
            },
            separators=(",", ":"),
        ).encode()
