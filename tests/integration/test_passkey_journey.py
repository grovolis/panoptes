"""The owner's passkeys from first start to the last one removed, through the HTTP app alone: no
browser, two software authenticators, the app's clock moved by hand, at an HTTPS hostname."""

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pyotp
import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, csrf_headers
from fakes.authenticator import SoftAuthenticator, b64url
from panoptes.api.setup import announce_setup

ORIGIN = "https://hub.example.test"
USERNAME = "owner"
PASSWORD = "a synthetic passphrase for the journey"  # noqa: S105  (made up for the test)
CONFIRM_REFUSED = "The password, code or passkey is not right."


@dataclass
class Journey:
    client: AsyncClient
    clock: Clock
    totp: pyotp.TOTP | None = None
    # Everything the hub answered, each with the path it answered, so that the options (which
    # carry their own challenge by design) can be told from the rest.
    answers: list[tuple[str, str]] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)

    def code(self) -> str:
        assert self.totp is not None
        code = self.totp.at(self.clock.now_ms // 1000)
        self.codes.append(code)
        return code

    async def post(self, path: str, body: object = None) -> Response:
        return await self.client.post(path, json=body, headers=await csrf_headers(self.client))

    async def patch(self, path: str, body: object) -> Response:
        return await self.client.patch(path, json=body, headers=await csrf_headers(self.client))

    async def state(self) -> dict[str, Any]:
        body: dict[str, Any] = (await self.client.get("/api/auth/state")).json()
        return body

    async def passkeys(self) -> list[dict[str, Any]]:
        r = await self.client.get("/api/account/passkeys")
        assert r.status_code == 200
        listed: list[dict[str, Any]] = r.json()["passkeys"]
        return listed

    async def password_and_code(self) -> Response:
        body = {"username": USERNAME, "password": PASSWORD, "code": self.code()}
        return await self.post("/api/auth/sign-in", body)

    async def ceremony(
        self, authenticator: SoftAuthenticator, purpose: str = "sign-in"
    ) -> dict[str, Any]:
        r = await self.post("/api/auth/passkey/options", {"purpose": purpose})
        assert r.status_code == 200, r.text
        return {
            "challenge_id": r.json()["challenge_id"],
            "credential": authenticator.get(r.json()["options"]),
        }

    async def add(self, authenticator: SoftAuthenticator, name: str) -> dict[str, Any]:
        r = await self.post("/api/account/passkeys/options", {"password": PASSWORD})
        assert r.status_code == 200, r.text
        credential = authenticator.create(r.json()["options"])
        body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": name}
        r = await self.post("/api/account/passkeys", body)
        assert r.status_code == 200, r.text
        added: dict[str, Any] = r.json()
        return added

    async def remove(self, passkey_id: int, **second_factor: object) -> Response:
        body = {"password": PASSWORD, **second_factor}
        return await self.post(f"/api/account/passkeys/{passkey_id}/remove", body)

    async def sign_out(self) -> None:
        assert (await self.post("/api/auth/sign-out")).status_code == 204


@pytest.fixture
async def journey(
    app: FastAPI, clock: Clock, caplog: pytest.LogCaptureFixture
) -> AsyncIterator[Journey]:
    caplog.set_level(logging.DEBUG)
    answers: list[tuple[str, str]] = []

    async def record(response: Response) -> None:
        await response.aread()
        answers.append((response.request.url.path, response.text))

    # A browser sends its page's origin with every request that changes something.
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 50000)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
        event_hooks={"response": [record]},
    ) as client:
        yield Journey(client, clock, answers=answers)


def word(value: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![0-9A-Za-z_-]){re.escape(value)}(?![0-9A-Za-z_-])")


async def test_passkeys_from_first_sign_in_to_the_last_removed(
    journey: Journey, app: FastAPI, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    j = journey
    phone = SoftAuthenticator(ORIGIN)
    laptop = SoftAuthenticator(ORIGIN)

    # 1. A hub that has just started, served over HTTPS at a hostname: passkeys can work here,
    # and none exists.
    now = await j.state()
    assert now["account"] is False and now["passkeys_possible"] is True
    assert now["passkey"] is False and now["via"] is None

    # 2. The wizard's account step, which asks for no passkey, and the owner is signed in.
    await announce_setup(engine, app.state.setup_code)
    [line] = [r.getMessage() for r in caplog.records if "setup code" in r.getMessage()]
    match = re.search(r"setup code (\S+)\.$", line)
    assert match is not None
    r = await j.post(
        "/api/setup/account",
        {"setup_code": match.group(1), "username": USERNAME, "password": PASSWORD},
    )
    assert r.status_code == 200
    j.totp = pyotp.TOTP(r.json()["secret"])
    assert (await j.post("/api/setup/second-factor", {"code": j.code()})).status_code == 200
    assert (await j.state())["via"] == "password"
    assert await j.passkeys() == []

    # 3. Adding a passkey asks for the password, and a wrong one adds nothing.
    r = await j.post("/api/account/passkeys/options", {"password": "not the passphrase, but long"})
    assert r.status_code == 403
    a = await j.add(phone, "Phone")
    b = await j.add(laptop, "Laptop")
    assert [p["name"] for p in await j.passkeys()] == ["Phone", "Laptop"]
    assert a["here"] is True and b["here"] is True
    assert (await j.state())["passkey"] is True

    # 4. Signed out, the page can lead with a passkey, and one signs in alone.
    await j.sign_out()
    assert (await j.state())["passkey"] is True
    j.clock.advance(30_000)
    r = await j.post("/api/auth/passkey/sign-in", await j.ceremony(phone))
    assert r.status_code == 200 and set(r.json()) == {"csrf", "recovery_codes_left"}
    assert (await j.state())["via"] == "passkey"
    assert (await j.client.get("/api/settings/pipeline")).status_code == 200

    # 5. Renamed with nothing more asked, and last used is shown.
    r = await j.patch(f"/api/account/passkeys/{a['id']}", {"name": "Work phone"})
    assert r.status_code == 200 and r.json()["name"] == "Work phone"
    used = {p["id"]: p["last_used_ms"] for p in await j.passkeys()}
    assert used == {a["id"]: j.clock.now_ms, b["id"]: None}

    # 6. The password, then the other passkey in place of the code.
    await j.sign_out()
    j.clock.advance(30_000)
    passkey = await j.ceremony(laptop)
    body = {"username": USERNAME, "password": PASSWORD, "passkey": passkey}
    assert (await j.post("/api/auth/sign-in", body)).status_code == 200
    assert (await j.state())["via"] == "passkey"

    # 7. Removing one asks for the password and a code or another passkey: the passkey itself
    # does not count, since it may be the one that was lost.
    r = await j.remove(a["id"])
    assert r.status_code == 422
    own = await j.ceremony(phone, "confirm")
    r = await j.remove(a["id"], passkey=own)
    assert (r.status_code, r.json()) == (403, {"detail": CONFIRM_REFUSED})
    other = await j.ceremony(laptop, "confirm")
    r = await j.remove(a["id"], passkey=other)
    assert r.status_code == 200 and r.json() == {"left": 1}
    assert [p["name"] for p in await j.passkeys()] == ["Laptop"]

    # 8. The last one goes with the password and a code, and leaves the way in as it was.
    j.clock.advance(30_000)
    r = await j.remove(b["id"], code=j.code())
    assert r.status_code == 200 and r.json() == {"left": 0}
    assert await j.passkeys() == []
    await j.sign_out()
    assert (await j.state())["passkey"] is False
    j.clock.advance(30_000)
    assert (await j.password_and_code()).status_code == 200
    assert (await j.state())["via"] == "password"
    # The passkey that was removed no longer signs in.
    await j.sign_out()
    r = await j.post("/api/auth/passkey/sign-in", await j.ceremony(laptop))
    assert r.status_code == 401

    # 9. No credential id, public key, challenge, password or code in what the hub answered,
    # and none in the log at DEBUG. The options carry their own challenge and the credential ids
    # the browser is to exclude or allow, by design, and nothing else of these.
    credential_ids = {b64url(c) for who in (phone, laptop) for c in who.credentials}
    public_keys = {
        b64url(
            credential.key.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
        for who in (phone, laptop)
        for credential in who.credentials.values()
    }
    challenges = {
        c for path, text in j.answers if path.endswith("/options") for c in _challenges(text)
    }
    assert credential_ids and public_keys and challenges
    options = [text for path, text in j.answers if path.endswith("/options")]
    others = [text for path, text in j.answers if not path.endswith("/options")]
    logged = caplog.text
    for secret in credential_ids | challenges | public_keys:
        assert all(secret not in text for text in others), secret
        assert secret not in logged, secret
    for secret in public_keys | {PASSWORD}:
        assert all(secret not in text for text in options + others), secret
        assert secret not in logged, secret
    assert j.codes
    for code in j.codes:
        pattern = word(code)
        assert not any(pattern.search(text) for _, text in j.answers), code
        assert not pattern.search(logged), code


def _challenges(text: str) -> list[str]:
    options = json.loads(text).get("options", {})
    return [options["challenge"]] if "challenge" in options else []
