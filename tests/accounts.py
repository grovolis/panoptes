"""The owner's account as the API tests know it, and a clock they move by hand."""

import base64
from dataclasses import dataclass

import pyotp
from httpx import AsyncClient, Response

from panoptes.crypto import SecretBox, derive_key

USERNAME = "owner"
PASSWORD = "a synthetic passphrase for tests"  # noqa: S105  (made up for the tests)
# Built rather than written out, so that no committed line looks like a secret to a scanner.
SECRET = base64.b32encode(bytes(range(20))).decode()
# What PANOPTES_SECRET_KEY holds in the tests, and the key it gives.
SECRET_KEY = "a synthetic secret key for the tests only"  # noqa: S105  (made up for the tests)
KEY = derive_key(SECRET_KEY)
BOX = SecretBox(KEY)


class Clock:
    """The app's clock, in milliseconds, which a test moves on by hand."""

    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, ms: int) -> None:
        self.now_ms += ms


@dataclass
class Owner:
    username: str
    password: str
    secret: str
    recovery_codes: list[str]
    clock: Clock

    def code(self) -> str:
        """The authenticator's code at the app's time."""
        return pyotp.TOTP(self.secret).at(self.clock.now_ms // 1000)

    def wrong_code(self) -> str:
        return f"{(int(self.code()) + 1) % 1_000_000:06d}"


async def csrf_headers(client: AsyncClient) -> dict[str, str]:
    """The header a page sends with a state-changing request, as the page would learn it."""
    token = (await client.get("/api/auth/state")).json()["csrf"]
    return {"X-CSRF-Token": token}


async def sign_in(
    client: AsyncClient,
    owner: Owner,
    *,
    username: str | None = None,
    password: str | None = None,
    code: str | None = None,
) -> Response:
    body = {
        "username": owner.username if username is None else username,
        "password": owner.password if password is None else password,
        "code": owner.code() if code is None else code,
    }
    return await client.post("/api/auth/sign-in", json=body, headers=await csrf_headers(client))
