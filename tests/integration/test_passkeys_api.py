import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.authenticator import SoftAuthenticator, b64url
from panoptes.auth.throttle import Failures
from panoptes.config import Settings
from panoptes.recovery import reset_second_factor
from panoptes.store.auth import get_failures
from panoptes.store.passkeys import list_passkeys

ORIGIN = "https://hub.example.test"
OTHER_ORIGIN = "https://other.example.test"
WRONG = "a wrong password, long enough"
REFUSED = {"detail": "The user name, password or code is not right."}
NOT_ACCEPTED = {"detail": "That passkey was not accepted. Try again."}
CONFIRM_REFUSED = {"detail": "The password, code or passkey is not right."}
UNAVAILABLE = {
    "detail": (
        "Passkeys need the hub served over HTTPS at a hostname, such as through a reverse proxy."
    )
}
TOO_MANY = {"detail": "You have 10 passkeys, the most Panoptes keeps. Remove one first."}
NAME_RULE = {"detail": "A passkey's name is 1 to 60 characters."}
INVALID = {"detail": "The request is not valid."}
CHALLENGE_GONE = {"detail": "That took too long. Try again."}


def browser(app: FastAPI, origin: str = ORIGIN, address: str = "127.0.0.1") -> AsyncClient:
    # A browser sends its page's origin with every request that changes something.
    return AsyncClient(
        transport=ASGITransport(app=app, client=(address, 50000)),
        base_url=origin,
        headers={"Origin": origin},
    )


@pytest.fixture
async def hub(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with browser(app) as client:
        yield client


@pytest.fixture
def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator(ORIGIN)


@pytest.fixture
async def owner_hub(hub: AsyncClient, account: Owner) -> AsyncClient:
    assert (await sign_in(hub, account)).status_code == 200
    return hub


@pytest.fixture
async def logs(caplog: pytest.LogCaptureFixture) -> AsyncIterator[pytest.LogCaptureFixture]:
    with caplog.at_level(logging.DEBUG):
        yield caplog


async def post(client: AsyncClient, path: str, body: object) -> Response:
    return await client.post(path, json=body, headers=await csrf_headers(client))


async def patch(client: AsyncClient, path: str, body: object) -> Response:
    return await client.patch(path, json=body, headers=await csrf_headers(client))


async def state(client: AsyncClient) -> dict[str, Any]:
    body: dict[str, Any] = (await client.get("/api/auth/state")).json()
    return body


async def add(
    client: AsyncClient, owner: Owner, authenticator: SoftAuthenticator, name: str = "Laptop"
) -> dict[str, Any]:
    r = await post(client, "/api/account/passkeys/options", {"password": owner.password})
    assert r.status_code == 200, r.text
    credential = authenticator.create(r.json()["options"])
    r = await post(
        client,
        "/api/account/passkeys",
        {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": name},
    )
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def answer(
    client: AsyncClient, authenticator: SoftAuthenticator, purpose: str = "sign-in"
) -> dict[str, Any]:
    r = await post(client, "/api/auth/passkey/options", {"purpose": purpose})
    assert r.status_code == 200, r.text
    return {
        "challenge_id": r.json()["challenge_id"],
        "credential": authenticator.get(r.json()["options"]),
    }


async def passkey_sign_in(client: AsyncClient, authenticator: SoftAuthenticator) -> Response:
    return await post(client, "/api/auth/passkey/sign-in", await answer(client, authenticator))


async def password_and_passkey(
    client: AsyncClient,
    owner: Owner,
    authenticator: SoftAuthenticator,
    *,
    password: str | None = None,
) -> Response:
    passkey = await answer(client, authenticator)
    body = {
        "username": owner.username,
        "password": owner.password if password is None else password,
        "passkey": passkey,
    }
    return await post(client, "/api/auth/sign-in", body)


async def sign_out(client: AsyncClient) -> None:
    assert (await post(client, "/api/auth/sign-out", None)).status_code == 204


async def test_passwordless_sign_in_opens_a_passkey_session(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    assert (await state(owner_hub))["via"] == "password"
    row = await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    assert (await state(owner_hub))["passkey"] is True
    r = await passkey_sign_in(owner_hub, authenticator)
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"csrf", "recovery_codes_left"}
    now = await state(owner_hub)
    assert now["signed_in"] is True and now["via"] == "passkey"
    listed = (await owner_hub.get("/api/account/passkeys")).json()["passkeys"]
    assert listed[0]["id"] == row["id"] and listed[0]["last_used_ms"] == account.clock.now_ms


async def test_password_then_passkey_sign_in(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    r = await password_and_passkey(owner_hub, account, authenticator)
    assert r.status_code == 200, r.text
    assert (await state(owner_hub))["via"] == "passkey"


async def test_a_sign_in_takes_a_code_or_a_passkey_never_both_nor_neither(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    passkey = await answer(owner_hub, authenticator)
    base = {"username": account.username, "password": account.password}
    for body in (base, base | {"code": account.code(), "passkey": passkey}):
        r = await post(owner_hub, "/api/auth/sign-in", body)
        assert r.status_code == 422 and r.json() == INVALID


async def test_wrong_password_with_right_passkey_is_refused_alike(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    wrong_code = await sign_in(owner_hub, account, code=account.wrong_code())
    wrong_password = await password_and_passkey(owner_hub, account, authenticator, password=WRONG)
    # A right password with a passkey from an authenticator the hub does not know.
    stranger = SoftAuthenticator(ORIGIN)
    stranger.create(
        {"rp": {"id": "hub.example.test"}, "user": {"id": b64url(b"panoptes")}, "challenge": ""}
    )
    wrong_passkey = await password_and_passkey(owner_hub, account, stranger)
    for r in (wrong_code, wrong_password, wrong_passkey):
        assert (r.status_code, r.json()) == (401, REFUSED)
        assert "set-cookie" not in r.headers


async def test_a_challenge_is_good_for_one_answer(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    passkey = await answer(owner_hub, authenticator)
    assert (await post(owner_hub, "/api/auth/passkey/sign-in", passkey)).status_code == 200
    await sign_out(owner_hub)
    r = await post(owner_hub, "/api/auth/passkey/sign-in", passkey)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)


async def test_a_sign_in_challenge_belongs_to_the_address_that_asked(
    app: FastAPI, owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    passkey = await answer(owner_hub, authenticator)
    async with browser(app, address="192.0.2.5") as elsewhere:
        r = await post(elsewhere, "/api/auth/passkey/sign-in", passkey)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)


async def test_passkey_failures_count_toward_the_lockout(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator, clock: Clock
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    authenticator.user_verified = False
    for _ in range(6):
        r = await passkey_sign_in(owner_hub, authenticator)
        assert (r.status_code, r.json()) == (401, NOT_ACCEPTED)
    authenticator.user_verified = True
    # Locked: a right passkey is refused, and so is a request for a new challenge.
    r = await post(owner_hub, "/api/auth/passkey/options", {"purpose": "sign-in"})
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert (await sign_in(owner_hub, account)).status_code == 429
    clock.advance(60_000)
    assert (await passkey_sign_in(owner_hub, authenticator)).status_code == 200


async def test_issuing_a_challenge_is_not_a_failure(
    hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    for _ in range(10):
        r = await post(hub, "/api/auth/passkey/options", {"purpose": "sign-in"})
        assert r.status_code == 200
    assert (await sign_in(hub, account)).status_code == 200


async def test_passkey_failures_take_a_global_slot(app: FastAPI, account: Owner) -> None:
    unknown = SoftAuthenticator(ORIGIN)
    unknown.create(
        {"rp": {"id": "hub.example.test"}, "user": {"id": b64url(b"panoptes")}, "challenge": ""}
    )
    for index in range(1, 32):
        async with browser(app, address=f"192.0.2.{index}") as client:
            r = await passkey_sign_in(client, unknown)
            assert r.status_code == 401
    async with browser(app, address="198.51.100.7") as client:
        r = await passkey_sign_in(client, unknown)
        assert r.status_code == 429 and r.headers["retry-after"] == "60"
        r = await sign_in(client, account)
        assert r.status_code == 429


async def test_passkey_from_another_hostname_is_refused(
    app: FastAPI, owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    async with browser(app, OTHER_ORIGIN) as other:
        # The authenticator answers for the hostname it was made at, from another page.
        r = await post(other, "/api/auth/passkey/options", {"purpose": "sign-in"})
        options = r.json()["options"] | {"rpId": "hub.example.test"}
        credential = authenticator.get(options)
        r = await post(
            other,
            "/api/auth/passkey/sign-in",
            {"challenge_id": r.json()["challenge_id"], "credential": credential},
        )
        assert (r.status_code, r.json()) == (401, NOT_ACCEPTED)


async def test_state_counts_passkeys_for_this_hostname_only(
    app: FastAPI, owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    assert (await state(owner_hub))["passkey"] is True
    async with browser(app, OTHER_ORIGIN) as other:
        seen = await state(other)
        assert seen["passkey"] is False and seen["passkeys_possible"] is True
        assert seen["via"] is None
        signed = await sign_in(other, account, code=account.recovery_codes[0])
        assert signed.status_code == 200
        listed = (await other.get("/api/account/passkeys")).json()
    assert [row["here"] for row in listed["passkeys"]] == [False]
    assert listed["possible"] is True
    here = (await owner_hub.get("/api/account/passkeys")).json()["passkeys"]
    assert [row["here"] for row in here] == [True]


async def test_plain_http_offers_no_passkeys(app: FastAPI, account: Owner) -> None:
    async with browser(app, "http://192.0.2.5:7266") as plain:
        seen = await state(plain)
        assert seen["passkeys_possible"] is False and seen["passkey"] is False
        r = await post(plain, "/api/auth/passkey/options", {"purpose": "sign-in"})
        assert (r.status_code, r.json()) == (404, UNAVAILABLE)
        assert (await sign_in(plain, account)).status_code == 200
        listed = (await plain.get("/api/account/passkeys")).json()
        assert listed == {"passkeys": [], "possible": False}
        r = await post(plain, "/api/account/passkeys/options", {"password": account.password})
        assert (r.status_code, r.json()) == (404, UNAVAILABLE)


async def test_confirm_options_need_a_session(hub: AsyncClient, account: Owner) -> None:
    r = await post(hub, "/api/auth/passkey/options", {"purpose": "confirm"})
    assert (r.status_code, r.json()) == (401, {"detail": "Sign in first."})
    r = await post(hub, "/api/auth/passkey/options", {"purpose": "register"})
    assert (r.status_code, r.json()) == (422, INVALID)


async def failures_of(engine: AsyncEngine, address: str = "127.0.0.1") -> Failures | None:
    async with engine.connect() as conn:
        return await get_failures(conn, address)


async def flood_sign_in_options(app: FastAPI) -> None:
    # One more than the challenges kept for sign-in, each from an address of its own.
    for index in range(1, 102):
        async with browser(app, address=f"198.51.100.{index}") as stranger:
            r = await post(stranger, "/api/auth/passkey/options", {"purpose": "sign-in"})
            assert r.status_code == 200


async def test_a_challenge_pushed_out_by_a_flood_counts_nothing(
    app: FastAPI,
    owner_hub: AsyncClient,
    account: Owner,
    authenticator: SoftAuthenticator,
    engine: AsyncEngine,
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    alone = await answer(owner_hub, authenticator)
    with_password = await answer(owner_hub, authenticator)
    await flood_sign_in_options(app)
    r = await post(owner_hub, "/api/auth/passkey/sign-in", alone)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    body = {"username": account.username, "password": account.password, "passkey": with_password}
    r = await post(owner_hub, "/api/auth/sign-in", body)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    assert "set-cookie" not in r.headers
    assert await failures_of(engine) is None
    assert (await passkey_sign_in(owner_hub, authenticator)).status_code == 200


async def test_an_expired_or_made_up_challenge_counts_nothing(
    owner_hub: AsyncClient,
    account: Owner,
    authenticator: SoftAuthenticator,
    engine: AsyncEngine,
    clock: Clock,
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    passkey = await answer(owner_hub, authenticator)
    made_up = passkey | {"challenge_id": "made-up"}
    r = await post(owner_hub, "/api/auth/passkey/sign-in", made_up)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    # A wrong password with it is not checked, so that the answer says nothing about it.
    body = {"username": account.username, "password": WRONG, "passkey": made_up}
    r = await post(owner_hub, "/api/auth/sign-in", body)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    clock.advance(5 * 60 * 1000)
    r = await post(owner_hub, "/api/auth/passkey/sign-in", passkey)
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    assert await failures_of(engine) is None


async def test_a_gone_challenge_takes_no_global_slot(app: FastAPI, account: Owner) -> None:
    unknown = SoftAuthenticator(ORIGIN)
    unknown.create(
        {"rp": {"id": "hub.example.test"}, "user": {"id": b64url(b"panoptes")}, "challenge": ""}
    )
    for index in range(1, 41):
        async with browser(app, address=f"192.0.2.{index}") as client:
            passkey = await answer(client, unknown)
            r = await post(
                client, "/api/auth/passkey/sign-in", passkey | {"challenge_id": "made-up"}
            )
            assert r.status_code == 409
    async with browser(app, address="198.51.100.7") as client:
        assert (await sign_in(client, account)).status_code == 200


async def test_a_bad_signature_on_a_live_challenge_still_counts(
    owner_hub: AsyncClient,
    account: Owner,
    authenticator: SoftAuthenticator,
    engine: AsyncEngine,
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)

    def tampered(passkey: dict[str, Any]) -> dict[str, Any]:
        response = passkey["credential"]["response"]
        signature = response["signature"]
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        credential = passkey["credential"] | {"response": response | {"signature": flipped}}
        return passkey | {"credential": credential}

    r = await post(
        owner_hub, "/api/auth/passkey/sign-in", tampered(await answer(owner_hub, authenticator))
    )
    assert (r.status_code, r.json()) == (401, NOT_ACCEPTED)
    first = await failures_of(engine)
    assert first is not None and first.count == 1
    body = {
        "username": account.username,
        "password": account.password,
        "passkey": tampered(await answer(owner_hub, authenticator)),
    }
    r = await post(owner_hub, "/api/auth/sign-in", body)
    assert (r.status_code, r.json()) == (401, REFUSED)
    second = await failures_of(engine)
    assert second is not None and second.count == 2


async def test_confirm_options_can_leave_out_the_passkey_being_removed(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    first = await add(owner_hub, account, authenticator, name="First")
    other = SoftAuthenticator(ORIGIN)
    await add(owner_hub, account, other, name="Second")
    path = "/api/auth/passkey/options"
    r = await post(owner_hub, path, {"purpose": "confirm"})
    assert len(r.json()["options"]["allowCredentials"]) == 2
    r = await post(owner_hub, path, {"purpose": "confirm", "except": first["id"]})
    assert r.status_code == 200
    allowed = [entry["id"] for entry in r.json()["options"]["allowCredentials"]]
    assert allowed == [b64url(credential_id) for credential_id in other.credentials]
    for bad in (0, -1, 2**31, "1", True, 1.5):
        r = await post(owner_hub, path, {"purpose": "confirm", "except": bad})
        assert (r.status_code, r.json()) == (422, INVALID), bad


async def test_add_needs_the_password(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": WRONG})
    assert (r.status_code, r.json()) == (403, {"detail": "The current password is not right."})
    row = await add(owner_hub, account, authenticator, name="  My   phone ")
    assert set(row) == {"id", "name", "created_ms", "last_used_ms", "here"}
    assert row["name"] == "My phone" and row["here"] is True and row["last_used_ms"] is None


async def test_registration_excludes_the_passkeys_already_kept(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    other = SoftAuthenticator(ORIGIN)
    await add(owner_hub, account, authenticator)
    await add(owner_hub, account, other)
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    excluded = {entry["id"] for entry in r.json()["options"]["excludeCredentials"]}
    made = [*authenticator.credentials, *other.credentials]
    assert excluded == {b64url(credential_id) for credential_id in made}


async def test_a_refused_registration_adds_nothing(
    owner_hub: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    careless = SoftAuthenticator(ORIGIN, user_verified=False)
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    challenge_id = r.json()["challenge_id"]
    credential = careless.create(r.json()["options"])
    body = {"challenge_id": challenge_id, "credential": credential, "name": "Key"}
    r = await post(owner_hub, "/api/account/passkeys", body)
    assert (r.status_code, r.json()) == (422, NOT_ACCEPTED)
    # A challenge from another browser's session is not this one's.
    r = await post(owner_hub, "/api/account/passkeys", body | {"challenge_id": "made-up"})
    assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)
    async with engine.connect() as conn:
        assert await list_passkeys(conn) == []


async def test_a_refused_name_keeps_the_challenge(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    credential = authenticator.create(r.json()["options"])
    body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": "x" * 61}
    r = await post(owner_hub, "/api/account/passkeys", body)
    assert (r.status_code, r.json()) == (422, NAME_RULE)
    r = await post(owner_hub, "/api/account/passkeys", body | {"name": "Laptop"})
    assert r.status_code == 200 and r.json()["name"] == "Laptop"


async def test_a_register_challenge_belongs_to_its_session(
    app: FastAPI, owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    challenge_id = r.json()["challenge_id"]
    credential = authenticator.create(r.json()["options"])
    async with browser(app) as second:
        assert (await sign_in(second, account, code=account.recovery_codes[0])).status_code == 200
        body = {"challenge_id": challenge_id, "credential": credential, "name": "Key"}
        r = await post(second, "/api/account/passkeys", body)
        assert (r.status_code, r.json()) == (409, CHALLENGE_GONE)


async def test_eleventh_is_refused_with_too_many(owner_hub: AsyncClient, account: Owner) -> None:
    for index in range(10):
        await add(owner_hub, account, SoftAuthenticator(ORIGIN), name=f"Key {index}")
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    assert (r.status_code, r.json()) == (409, TOO_MANY)


async def test_the_limit_holds_for_a_ceremony_begun_under_it(
    owner_hub: AsyncClient, account: Owner
) -> None:
    for index in range(9):
        await add(owner_hub, account, SoftAuthenticator(ORIGIN), name=f"Key {index}")
    pending = []
    for _ in range(2):
        r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
        assert r.status_code == 200
        credential = SoftAuthenticator(ORIGIN).create(r.json()["options"])
        pending.append({"challenge_id": r.json()["challenge_id"], "credential": credential})
    r = await post(owner_hub, "/api/account/passkeys", pending[0] | {"name": "Tenth"})
    assert r.status_code == 200
    r = await post(owner_hub, "/api/account/passkeys", pending[1] | {"name": "Eleventh"})
    assert (r.status_code, r.json()) == (409, TOO_MANY)


async def test_rename_rules(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    row = await add(owner_hub, account, authenticator)
    path = f"/api/account/passkeys/{row['id']}"
    r = await patch(owner_hub, path, {"name": " Work   laptop "})
    assert r.status_code == 200 and r.json() == row | {"name": "Work laptop"}
    for name in ("", "   ", "x" * 61, "tab\there", "Bearer abcdefghijklmnopqrstuvwxyz0123456789"):
        r = await patch(owner_hub, path, {"name": name})
        assert (r.status_code, r.json()) == (422, NAME_RULE), name
    r = await patch(owner_hub, path, {"name": "y" * 1000})
    assert r.status_code == 422
    for missing in ("/api/account/passkeys/999", "/api/account/passkeys/x"):
        r = await patch(owner_hub, missing, {"name": "Fine"})
        assert r.status_code == 404, missing
    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    credential = SoftAuthenticator(ORIGIN).create(r.json()["options"])
    body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": "x" * 61}
    r = await post(owner_hub, "/api/account/passkeys", body)
    assert (r.status_code, r.json()) == (422, NAME_RULE)


async def test_remove_needs_password_and_code_or_another_passkey(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator, clock: Clock
) -> None:
    first = await add(owner_hub, account, authenticator, name="First")
    other = SoftAuthenticator(ORIGIN)
    second = await add(owner_hub, account, other, name="Second")
    third_key = SoftAuthenticator(ORIGIN)
    third = await add(owner_hub, account, third_key, name="Third")

    def path(row: dict[str, Any]) -> str:
        return f"/api/account/passkeys/{row['id']}/remove"

    refusals = [
        {"password": WRONG, "code": account.code()},
        {"password": account.password, "code": account.wrong_code()},
        {"password": WRONG, "passkey": await answer(owner_hub, other, "confirm")},
        {"password": account.password},
    ]
    for body in refusals[:3]:
        r = await post(owner_hub, path(first), body)
        assert (r.status_code, r.json()) == (403, CONFIRM_REFUSED)
    r = await post(owner_hub, path(first), refusals[3])
    assert (r.status_code, r.json()) == (422, INVALID)
    # A sign-in challenge does not confirm.
    wrong_purpose = await answer(owner_hub, other, "sign-in")
    r = await post(owner_hub, path(first), {"password": account.password, "passkey": wrong_purpose})
    assert (r.status_code, r.json()) == (403, CONFIRM_REFUSED)

    passkey = await answer(owner_hub, other, "confirm")
    r = await post(owner_hub, path(first), {"password": account.password, "passkey": passkey})
    assert r.status_code == 200 and r.json() == {"left": 2}
    # The passkey being removed cannot vouch for its own removal: it may be the one lost.
    passkey = await answer(owner_hub, other, "confirm")
    r = await post(owner_hub, path(second), {"password": account.password, "passkey": passkey})
    assert (r.status_code, r.json()) == (403, CONFIRM_REFUSED)
    passkey = await answer(owner_hub, third_key, "confirm")
    r = await post(owner_hub, path(second), {"password": account.password, "passkey": passkey})
    assert r.status_code == 200 and r.json() == {"left": 1}
    clock.advance(30_000)
    r = await post(owner_hub, path(third), {"password": account.password, "code": account.code()})
    assert r.status_code == 200 and r.json() == {"left": 0}


async def test_a_wrong_confirmation_counts_toward_the_lockout(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    row = await add(owner_hub, account, authenticator)
    path = f"/api/account/passkeys/{row['id']}/remove"
    body = {"password": account.password, "code": account.wrong_code()}
    answers = [(await post(owner_hub, path, body)).status_code for _ in range(5)]
    # The fifth wrong answer also ends the session, whose address keeps its count.
    assert answers == [403, 403, 403, 403, 401]
    r = await sign_in(owner_hub, account, password="not the password")  # noqa: S106
    assert r.status_code == 401
    r = await sign_in(owner_hub, account)
    assert r.status_code == 429


async def test_removing_a_passkey_that_is_gone_is_404(
    owner_hub: AsyncClient, account: Owner
) -> None:
    r = await post(
        owner_hub,
        "/api/account/passkeys/999/remove",
        {"password": account.password, "code": account.code()},
    )
    assert r.status_code == 404
    assert r.json() == {"detail": "No such passkey."}


async def test_removing_the_last_keeps_the_session_and_password_sign_in(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator, clock: Clock
) -> None:
    row = await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    assert (await passkey_sign_in(owner_hub, authenticator)).status_code == 200
    # The code that signed in first is spent; the next one confirms.
    clock.advance(30_000)
    r = await post(
        owner_hub,
        f"/api/account/passkeys/{row['id']}/remove",
        {"password": account.password, "code": account.code()},
    )
    assert r.json() == {"left": 0}
    seen = await state(owner_hub)
    assert seen["signed_in"] is True and seen["passkey"] is False
    await sign_out(owner_hub)
    clock.advance(30_000)
    assert (await sign_in(owner_hub, account)).status_code == 200


async def test_reset_2fa_then_no_passkey_signs_in(
    owner_hub: AsyncClient,
    account: Owner,
    authenticator: SoftAuthenticator,
    engine: AsyncEngine,
    clock: Clock,
    settings: Settings,
) -> None:
    await add(owner_hub, account, authenticator)
    secret = pyotp.random_base32()
    code = pyotp.TOTP(secret).at(clock.now_ms // 1000)
    await reset_second_factor(
        engine, BOX, secret, code, now_ms=clock.now_ms, data_dir=settings.data_dir
    )
    assert (await state(owner_hub))["signed_in"] is False
    assert (await state(owner_hub))["passkey"] is False
    r = await post(owner_hub, "/api/auth/passkey/options", {"purpose": "sign-in"})
    credential = authenticator.get(r.json()["options"])
    r = await post(
        owner_hub,
        "/api/auth/passkey/sign-in",
        {"challenge_id": r.json()["challenge_id"], "credential": credential},
    )
    assert (r.status_code, r.json()) == (401, NOT_ACCEPTED)


async def test_a_credential_over_16_kib_is_refused(
    owner_hub: AsyncClient, account: Owner, authenticator: SoftAuthenticator
) -> None:
    await add(owner_hub, account, authenticator)
    await sign_out(owner_hub)
    passkey = await answer(owner_hub, authenticator)
    padded = passkey["credential"] | {"padding": "x" * 16_384}
    r = await post(
        owner_hub,
        "/api/auth/passkey/sign-in",
        {"challenge_id": passkey["challenge_id"], "credential": padded},
    )
    assert r.status_code in {413, 422}
    assert "x" * 100 not in r.text


async def test_no_credential_or_challenge_in_logs_or_bodies(
    owner_hub: AsyncClient,
    account: Owner,
    authenticator: SoftAuthenticator,
    engine: AsyncEngine,
    logs: pytest.LogCaptureFixture,
) -> None:
    responses: list[Response] = []
    sent: list[str] = [account.password, WRONG]

    def remember(body: dict[str, Any]) -> None:
        sent.append(body["challenge_id"])
        sent.append(json.dumps(body["credential"]))
        sent.extend(v for v in body["credential"]["response"].values() if isinstance(v, str))

    r = await post(owner_hub, "/api/account/passkeys/options", {"password": account.password})
    credential = authenticator.create(r.json()["options"])
    body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": "Key"}
    remember(body)
    responses.append(await post(owner_hub, "/api/account/passkeys", body))
    responses.append(await post(owner_hub, "/api/account/passkeys", body))
    await sign_out(owner_hub)
    for verified in (False, True):
        authenticator.user_verified = verified
        passkey = await answer(owner_hub, authenticator)
        remember(passkey)
        responses.append(await post(owner_hub, "/api/auth/passkey/sign-in", passkey))
    passkey = await answer(owner_hub, authenticator)
    remember(passkey)
    responses.append(
        await post(
            owner_hub,
            "/api/auth/sign-in",
            {"username": account.username, "password": WRONG, "passkey": passkey},
        )
    )
    async with engine.connect() as conn:
        stored = (await list_passkeys(conn))[0]
    sent.extend([b64url(stored.public_key), b64url(stored.credential_id)])
    for response in responses:
        for secret in sent:
            assert secret not in response.text
    for secret in sent:
        assert secret not in logs.text
