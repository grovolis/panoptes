import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from typing import Any, Literal, cast

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from panoptes.api import auth as auth_routes
from panoptes.api.app import create_app
from panoptes.auth import passwords
from panoptes.auth.sessions import IDLE_MS, LIFETIME_MS
from panoptes.config import Settings
from panoptes.db.schema import account as account_table
from panoptes.store import auth as store_auth
from panoptes.store.auth import get_account, get_failures, recovery_codes_left

WRONG = "a wrong password, long enough"
REFUSED = {"detail": "The user name, password or code is not right."}


async def state(client: AsyncClient) -> dict[str, Any]:
    body: dict[str, Any] = (await client.get("/api/auth/state")).json()
    return body


async def post(client: AsyncClient, path: str, body: object = None) -> Response:
    return await client.post(path, json=body, headers=await csrf_headers(client))


def cookie_header(response: Response, name: str) -> str:
    headers = [h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")]
    assert len(headers) == 1, headers
    return headers[0].lower()


async def test_state_before_setup(client: AsyncClient) -> None:
    r = await client.get("/api/auth/state")
    assert r.json() | {"csrf": None} == {
        "account": False,
        "signed_in": False,
        "setup_complete": False,
        "csrf": None,
        # Served over plain HTTP at a name that is not localhost, so no passkey can work.
        "passkey": False,
        "passkeys_possible": False,
        "via": None,
        "proxy_mismatch": None,
    }
    assert r.json()["csrf"] == r.cookies["panoptes_csrf"]
    header = cookie_header(r, "panoptes_csrf")
    assert "httponly" in header and "samesite=strict" in header and "path=/" in header
    assert "max-age" not in header and "secure" not in header


async def test_state_keeps_the_csrf_cookie_it_set(client: AsyncClient) -> None:
    first = await client.get("/api/auth/state")
    second = await client.get("/api/auth/state")
    assert second.json()["csrf"] == first.json()["csrf"]
    assert "set-cookie" not in second.headers


async def test_sign_in_before_setup_is_refused(client: AsyncClient) -> None:
    r = await post(client, "/api/auth/sign-in", {"username": "a", "password": "b", "code": "c"})
    assert r.status_code == 409 and r.json() == {"detail": "Panoptes is not set up yet."}


async def test_sign_in_with_totp_then_reach_a_protected_route(
    account: Owner, client: AsyncClient
) -> None:
    assert (await post(client, "/api/auth/sign-out")).status_code == 401
    r = await sign_in(client, account)
    assert r.status_code == 200
    assert r.json() == {"csrf": r.json()["csrf"], "recovery_codes_left": 10}
    header = cookie_header(r, "panoptes_session")
    assert "httponly" in header and "samesite=strict" in header and "path=/" in header
    assert f"max-age={LIFETIME_MS // 1000}" in header and "secure" not in header
    assert await state(client) == {
        "account": True,
        "signed_in": True,
        "setup_complete": True,
        "csrf": r.json()["csrf"],
        # Served over plain HTTP at a name that is not localhost, so no passkey can work.
        "passkey": False,
        "passkeys_possible": False,
        "via": "password",
        "proxy_mismatch": None,
    }
    assert (await post(client, "/api/auth/sign-out")).status_code == 204


@pytest.mark.parametrize("username", ["OWNER", "owner ", " Owner\t"])
async def test_user_name_is_compared_without_case(
    account: Owner, client: AsyncClient, username: str
) -> None:
    # Setup strips the name it is given, and a phone keyboard often adds a space after a word.
    assert (await sign_in(client, account, username=username)).status_code == 200


async def test_sign_in_with_a_recovery_code_once(account: Owner, client: AsyncClient) -> None:
    code = account.recovery_codes[0]
    r = await sign_in(client, account, code=code.upper().replace("-", " "))
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9
    again = await sign_in(client, account, code=code)
    assert again.status_code == 401 and again.json() == REFUSED


async def test_a_wrong_password_reads_as_a_code_check_would_and_writes_nothing(
    account: Owner, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    peeked: list[str] = []
    real_peek = store_auth.peek_recovery_code

    async def peek(conn: Any, hashed: str) -> bool:
        peeked.append(hashed)
        return await real_peek(conn, hashed)

    async def never(*_: object) -> bool:
        raise AssertionError("a wrong password wrote a second factor")

    secrets_checked: list[str] = []
    real_verify = auth_routes.verify_code  # type: ignore[attr-defined]

    def verify(secret: str, code: str, **kwargs: Any) -> int | None:
        secrets_checked.append(secret)
        return real_verify(secret, code, **kwargs)

    monkeypatch.setattr(auth_routes, "peek_recovery_code", peek)
    monkeypatch.setattr(auth_routes, "use_recovery_code", never)
    monkeypatch.setattr(auth_routes, "claim_totp_step", never)
    monkeypatch.setattr(auth_routes, "verify_code", verify)
    for code in (account.recovery_codes[1], account.code(), account.wrong_code()):
        r = await sign_in(client, account, password=WRONG, code=code)
        assert r.status_code == 401 and r.json() == REFUSED
    # One read of the same cost each time, whatever the code, and never the account's secret.
    assert len(peeked) == 3 and len(set(peeked)) == 1
    assert len(secrets_checked) == 3 and account.secret not in secrets_checked
    monkeypatch.undo()
    r = await sign_in(client, account, code=account.recovery_codes[1])
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9


async def test_totp_code_cannot_be_replayed(account: Owner, client: AsyncClient) -> None:
    code = account.code()
    assert (await sign_in(client, account, code=code)).status_code == 200
    assert (await sign_in(client, account, code=code)).status_code == 401
    account.clock.advance(30_000)
    assert (await sign_in(client, account)).status_code == 200


async def test_two_sign_ins_racing_with_one_code_let_one_in(
    account: Owner, client: AsyncClient, other_client: AsyncClient
) -> None:
    code = account.code()
    results = await asyncio.gather(
        sign_in(client, account, code=code), sign_in(other_client, account, code=code)
    )
    assert sorted(r.status_code for r in results) == [200, 401]


async def test_two_sign_ins_racing_with_one_recovery_code_let_one_in(
    account: Owner, client: AsyncClient, other_client: AsyncClient
) -> None:
    code = account.recovery_codes[3]
    results = await asyncio.gather(
        sign_in(client, account, code=code), sign_in(other_client, account, code=code)
    )
    assert sorted(r.status_code for r in results) == [200, 401]


@pytest.mark.parametrize("field", ["username", "password", "code", "recovery code"])
async def test_any_wrong_part_gives_the_same_answer(
    account: Owner, client: AsyncClient, field: str
) -> None:
    wrong = {
        "username": {"username": "someone-else"},
        "password": {"password": WRONG},
        "code": {"code": account.wrong_code()},
        "recovery code": {"code": "aaaa-bbbb-cccc"},
    }[field]
    r = await sign_in(client, account, **wrong)
    assert r.status_code == 401 and r.json() == REFUSED
    assert "set-cookie" not in r.headers


async def test_a_wrong_password_does_not_spend_the_code(
    account: Owner, client: AsyncClient
) -> None:
    code = account.code()
    assert (await sign_in(client, account, password=WRONG, code=code)).status_code == 401
    assert (await sign_in(client, account, code=code)).status_code == 200


async def test_sixth_failure_locks_even_correct_details_then_lifts(
    account: Owner, client: AsyncClient, clock: Clock
) -> None:
    for _ in range(5):
        assert (await sign_in(client, account, password=WRONG)).status_code == 401
    # The sixth failure sets a lock of 60 s.
    assert (await sign_in(client, account, password=WRONG)).status_code == 401
    r = await sign_in(client, account)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert r.json() == {
        "detail": (
            "Too many failed attempts. Try again in 1 minute. Attempts before then are not counted."
        )
    }
    clock.advance(59_001)
    r = await sign_in(client, account)
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
    clock.advance(999)
    assert (await sign_in(client, account)).status_code == 200


async def test_a_longer_lock_is_given_in_minutes_rounded_up(
    account: Owner, client: AsyncClient, clock: Clock
) -> None:
    for _ in range(6):
        await sign_in(client, account, password=WRONG)
    clock.advance(60_000)
    await sign_in(client, account, password=WRONG)
    clock.advance(120_000)
    # The eighth failure locks for 240 s.
    assert (await sign_in(client, account, password=WRONG)).status_code == 401
    clock.advance(1_000)
    r = await sign_in(client, account)
    assert r.status_code == 429 and r.headers["retry-after"] == "239"
    assert r.json() == {
        "detail": (
            "Too many failed attempts. Try again in 4 minutes. "
            "Attempts before then are not counted."
        )
    }


async def test_a_two_minute_lock_says_attempts_meanwhile_are_not_counted(
    account: Owner, client: AsyncClient, clock: Clock
) -> None:
    for _ in range(6):
        await sign_in(client, account, password=WRONG)
    clock.advance(60_000)
    # The seventh failure locks for 120 s.
    assert (await sign_in(client, account, password=WRONG)).status_code == 401
    r = await sign_in(client, account)
    assert r.status_code == 429 and r.headers["retry-after"] == "120"
    assert r.json() == {
        "detail": (
            "Too many failed attempts. Try again in 2 minutes. "
            "Attempts before then are not counted."
        )
    }


async def test_a_success_clears_the_failures(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    for _ in range(5):
        await sign_in(client, account, password=WRONG)
    assert (await sign_in(client, account)).status_code == 200
    async with engine.connect() as conn:
        assert await get_failures(conn, "127.0.0.1") is None


class CountingHasher(PasswordHasher):
    calls = 0

    def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
        CountingHasher.calls += 1
        return super().hash(password, salt=salt)

    def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
        CountingHasher.calls += 1
        return super().verify(hash, password)


async def test_locked_attempts_do_not_hash(
    account: Owner,
    client: AsyncClient,
    other_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = CountingHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(passwords, "HASHER", hasher)
    await sign_in(client, account)
    for _ in range(6):
        await sign_in(other_client, account, password=WRONG)
    CountingHasher.calls = 0
    for username in (account.username, "someone-else"):
        assert (await sign_in(other_client, account, username=username)).status_code == 429
    for path, body in (
        ("/api/account/password", {"current_password": WRONG, "new_password": WRONG}),
        ("/api/account/recovery-codes", {"password": WRONG}),
    ):
        assert (await post(client, path, body)).status_code == 429
    assert CountingHasher.calls == 0


def behind_proxy(app: FastAPI, trusted: str) -> ASGIApp:
    """The app as Uvicorn serves it, believing forwarded headers from the trusted addresses."""
    # Uvicorn's ASGI types are narrower than Starlette's and httpx's, for the same calls.
    middleware = ProxyHeadersMiddleware(app, trusted_hosts=trusted)  # type: ignore[arg-type]
    return cast("ASGIApp", middleware)


async def test_lockout_follows_the_forwarded_address_only_from_a_trusted_proxy(
    account: Owner, app: FastAPI, engine: AsyncEngine
) -> None:
    proxy, browser = "192.0.2.1", "198.51.100.7"

    async def fail_through_proxy(trusted: str) -> None:
        transport = ASGITransport(app=behind_proxy(app, trusted), client=(proxy, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            client.headers["X-Forwarded-For"] = browser
            assert (await sign_in(client, account, password=WRONG)).status_code == 401

    async def counts() -> tuple[int, int]:
        async with engine.connect() as conn:
            found = [await get_failures(conn, address) for address in (proxy, browser)]
        return (
            0 if found[0] is None else found[0].count,
            0 if found[1] is None else found[1].count,
        )

    # Trusting no one, or another proxy, the failure is the connecting proxy's.
    await fail_through_proxy("")
    await fail_through_proxy("203.0.113.5")
    assert await counts() == (2, 0)
    await fail_through_proxy(proxy)
    await fail_through_proxy("192.0.2.0/24")
    assert await counts() == (2, 2)


async def test_hub_trusts_no_proxy_by_default(
    account: Owner, settings: Settings, engine: AsyncEngine, clock: Clock
) -> None:
    import uvicorn

    from panoptes.commands import server_options

    # Uvicorn trusts 127.0.0.1 unless told otherwise; the hub tells it to trust no one.
    config = uvicorn.Config(
        create_app(settings, engine, box=BOX, clock=clock), **server_options(settings)
    )
    config.load()
    transport = ASGITransport(app=config.loaded_app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.headers["X-Forwarded-For"] = "198.51.100.7"
        await sign_in(client, account, password=WRONG)
    async with engine.connect() as conn:
        assert await get_failures(conn, "198.51.100.7") is None
        assert await get_failures(conn, "127.0.0.1") is not None


async def test_global_limit(account: Owner, app: FastAPI, clock: Clock) -> None:
    async def attempt(index: int, **details: str) -> Response:
        transport = ASGITransport(app=app, client=(f"192.0.2.{index}", 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, **details)

    for index in range(1, 32):
        assert (await attempt(index, password=WRONG)).status_code == 401
    r = await attempt(100)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    clock.advance(60_000)
    assert (await attempt(100)).status_code == 200


async def test_a_confirmation_takes_a_place_under_the_global_limit(
    account: Owner, app: FastAPI, client: AsyncClient, clock: Clock
) -> None:
    from panoptes.auth.throttle import KnownAddresses

    assert (await sign_in(client, account)).status_code == 200
    # From an address the owner has not signed in from, as through a proxy that names many.
    app.state.known_addresses = KnownAddresses()
    for _ in range(31):
        app.state.confirm_limit.record_failure(clock())
    r = await post(client, "/api/account/recovery-codes", {"password": account.password})
    assert r.status_code == 429
    clock.advance(60_000)
    r = await post(client, "/api/account/recovery-codes", {"password": account.password})
    assert r.status_code == 200


async def test_wrong_confirmations_at_once_on_one_session_still_get_five(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)
    answers = await asyncio.gather(
        *(
            client.post("/api/account/recovery-codes", json={"password": WRONG}, headers=headers)
            for _ in range(8)
        )
    )
    codes = sorted(r.status_code for r in answers)
    # Four refused, the fifth ends the session, and the rest find it ended.
    assert codes == [401, 401, 401, 401, 403, 403, 403, 403]


async def test_five_wrong_confirmations_end_the_session(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    codes = [
        (await post(client, "/api/account/recovery-codes", {"password": WRONG})).status_code
        for _ in range(5)
    ]
    assert codes == [403, 403, 403, 403, 401]
    r = await post(client, "/api/account/recovery-codes", {"password": account.password})
    assert r.status_code == 401


async def test_secure_cookie_only_under_https(account: Owner, app: FastAPI) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="https://test") as client:
        assert "secure" in cookie_header(await client.get("/api/auth/state"), "panoptes_csrf")
        r = await sign_in(client, account)
        assert "secure" in cookie_header(r, "panoptes_session")
        out = await post(client, "/api/auth/sign-out")
        assert "secure" in cookie_header(out, "panoptes_session")


async def test_secure_cookie_behind_a_trusted_proxy_that_says_https(
    account: Owner, app: FastAPI
) -> None:
    transport = ASGITransport(app=behind_proxy(app, "192.0.2.1"), client=("192.0.2.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.headers["X-Forwarded-Proto"] = "https"
        r = await client.get("/api/auth/state")
        assert "secure" in cookie_header(r, "panoptes_csrf")
        token = r.json()["csrf"]
        # The browser sends the secure cookie over https to the proxy; this client, speaking
        # plain http to the hub, has to be given it. The origin is the one the browser sees.
        headers = {
            "Cookie": f"panoptes_csrf={token}",
            "X-CSRF-Token": token,
            "Origin": "https://test",
        }
        body = {"username": account.username, "password": account.password, "code": account.code()}
        r = await client.post("/api/auth/sign-in", json=body, headers=headers)
        assert r.status_code == 200 and "secure" in cookie_header(r, "panoptes_session")


async def test_session_expires_when_idle(account: Owner, client: AsyncClient, clock: Clock) -> None:
    await sign_in(client, account)
    clock.advance(IDLE_MS - 1)
    # A request touches the session, so that it stays while in use.
    assert (await state(client))["signed_in"] is True
    clock.advance(IDLE_MS - 1)
    assert (await state(client))["signed_in"] is True
    clock.advance(IDLE_MS)
    assert (await state(client))["signed_in"] is False


async def test_session_is_touched_at_most_once_a_minute(
    account: Owner, client: AsyncClient, clock: Clock
) -> None:
    await sign_in(client, account)
    clock.advance(30_000)
    await state(client)
    # Not touched 30 s in, so it is idle from the sign-in.
    clock.advance(IDLE_MS - 30_000)
    assert (await state(client))["signed_in"] is False


async def test_session_ends_at_its_lifetime(
    account: Owner, client: AsyncClient, clock: Clock
) -> None:
    await sign_in(client, account)
    for _ in range(30):
        clock.advance(86_400_000 - 1)
        await state(client)
    clock.advance(30)
    assert (await state(client))["signed_in"] is False


async def test_sign_out_and_sign_out_everywhere(
    account: Owner, client: AsyncClient, other_client: AsyncClient, clock: Clock
) -> None:
    await sign_in(client, account)
    clock.advance(30_000)
    await sign_in(other_client, account)
    r = await post(client, "/api/auth/sign-out")
    assert r.status_code == 204 and 'panoptes_session=""' in cookie_header(r, "panoptes_session")
    assert (await state(client))["signed_in"] is False
    assert (await state(other_client))["signed_in"] is True

    clock.advance(30_000)
    await sign_in(client, account)
    r = await post(other_client, "/api/auth/sign-out-everywhere")
    assert r.status_code == 204 and "max-age=0" in cookie_header(r, "panoptes_session")
    assert (await state(client))["signed_in"] is False
    assert (await state(other_client))["signed_in"] is False


async def test_signing_in_again_ends_the_previous_session(
    account: Owner, client: AsyncClient, other_client: AsyncClient, clock: Clock
) -> None:
    await sign_in(client, account)
    previous = client.cookies["panoptes_session"]
    clock.advance(30_000)
    await sign_in(client, account)
    other_client.cookies.set("panoptes_session", previous)
    assert (await state(other_client))["signed_in"] is False
    assert (await state(client))["signed_in"] is True


async def test_password_change_signs_out_other_sessions(
    account: Owner, client: AsyncClient, other_client: AsyncClient, clock: Clock
) -> None:
    await sign_in(client, account)
    clock.advance(30_000)
    await sign_in(other_client, account)
    new = "another synthetic passphrase"
    body = {"current_password": account.password, "new_password": new}
    assert (await post(client, "/api/account/password", body)).status_code == 204
    assert (await state(client))["signed_in"] is True
    assert (await state(other_client))["signed_in"] is False
    clock.advance(30_000)
    assert (await sign_in(other_client, account)).status_code == 401
    assert (await sign_in(other_client, account, password=new)).status_code == 200


async def test_password_change_with_a_wrong_current_password_is_a_failure(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    await sign_in(client, account)
    body = {"current_password": WRONG, "new_password": "another synthetic passphrase"}
    r = await post(client, "/api/account/password", body)
    assert r.status_code == 403 and r.json() == {"detail": "The current password is not right."}
    async with engine.connect() as conn:
        failures = await get_failures(conn, "127.0.0.1")
    assert failures is not None and failures.count == 1


async def test_password_change_is_refused_while_locked(
    account: Owner, client: AsyncClient, other_client: AsyncClient
) -> None:
    await sign_in(client, account)
    for _ in range(6):
        await sign_in(other_client, account, password=WRONG)
    body = {"current_password": account.password, "new_password": "another synthetic passphrase"}
    r = await post(client, "/api/account/password", body)
    assert r.status_code == 429 and r.headers["retry-after"] == "60"


@pytest.mark.parametrize(
    ("new", "detail"),
    [
        ("too short", "Use at least 12 characters."),
        ("owner's long passphrase", "The password must not contain the user name."),
    ],
)
async def test_password_change_follows_the_password_rules(
    account: Owner, client: AsyncClient, new: str, detail: str
) -> None:
    await sign_in(client, account)
    body = {"current_password": account.password, "new_password": new}
    r = await post(client, "/api/account/password", body)
    assert r.status_code == 422 and r.json() == {"detail": detail}


async def test_new_recovery_codes_replace_the_old(
    account: Owner, client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    await sign_in(client, account, code=account.recovery_codes[0])
    wrong = await post(client, "/api/account/recovery-codes", {"password": WRONG})
    assert wrong.status_code == 403
    assert wrong.json() == {"detail": "The current password is not right."}
    r = await post(client, "/api/account/recovery-codes", {"password": account.password})
    assert r.status_code == 200
    codes = r.json()["recovery_codes"]
    assert len(set(codes)) == 10 and not set(codes) & set(account.recovery_codes)
    async with engine.connect() as conn:
        assert await recovery_codes_left(conn) == 10
    assert (await sign_in(client, account, code=account.recovery_codes[1])).status_code == 401
    assert (await sign_in(client, account, code=codes[0])).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"username": "owner", "password": "x" * 1025, "code": "123456"},
        {"username": "o" * 65, "password": "a password", "code": "123456"},
        {"username": "owner", "password": "a password", "code": "1" * 65},
        {"username": "owner", "password": "a password"},
        {"username": "owner", "password": ["a password"], "code": "123456"},
    ],
)
async def test_a_malformed_sign_in_is_refused_without_echoing_it(
    account: Owner, client: AsyncClient, body: dict[str, object]
) -> None:
    r = await post(client, "/api/auth/sign-in", body)
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}


async def test_a_body_that_is_not_json_is_refused(account: Owner, client: AsyncClient) -> None:
    headers = await csrf_headers(client) | {"Content-Type": "application/json"}
    r = await client.post("/api/auth/sign-in", content=b"{not json", headers=headers)
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}


@pytest.fixture
async def logs(caplog: pytest.LogCaptureFixture) -> AsyncIterator[pytest.LogCaptureFixture]:
    with caplog.at_level(logging.DEBUG):
        yield caplog


async def test_no_secret_in_logs_or_errors(
    account: Owner, client: AsyncClient, clock: Clock, logs: pytest.LogCaptureFixture
) -> None:
    responses = [
        await sign_in(client, account, password=WRONG),
        await sign_in(client, account, code=account.wrong_code()),
        await sign_in(client, account, code=account.recovery_codes[5][:-1] + "z"),
        await post(client, "/api/auth/sign-in", {"username": "owner", "password": "p" * 1025}),
    ]
    code = account.code()
    responses.append(await sign_in(client, account, code=code))
    responses.append(await sign_in(client, account, code=code))
    responses.append(
        await post(
            client,
            "/api/account/password",
            {"current_password": WRONG, "new_password": "a new synthetic passphrase"},
        )
    )
    responses.append(await post(client, "/api/account/recovery-codes", {"password": WRONG}))
    secrets = [
        account.password,
        WRONG,
        "p" * 1025,
        code,
        account.wrong_code(),
        account.secret,
        *account.recovery_codes,
        "a new synthetic passphrase",
        client.cookies["panoptes_session"],
    ]
    for response in responses:
        for secret in secrets:
            assert secret not in response.text
    for secret in [*secrets, client.cookies["panoptes_csrf"]]:
        assert secret not in logs.text


async def test_sign_in_rehashes_a_password_hashed_with_old_parameters(
    account: Owner, client: AsyncClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        passwords, "HASHER", PasswordHasher(time_cost=2, memory_cost=8, parallelism=1)
    )
    assert (await sign_in(client, account)).status_code == 200
    async with engine.connect() as conn:
        stored = await get_account(conn, BOX)
    assert stored is not None and ",t=2," in stored.password_hash
    assert not passwords.needs_rehash(stored.password_hash)


async def test_a_code_that_cannot_be_spent_is_refused(
    account: Owner,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    logs: pytest.LogCaptureFixture,
) -> None:
    async def busy(*_args: object) -> bool:
        raise OperationalError("UPDATE account", {}, sqlite3.OperationalError("database is locked"))

    # A database too busy to record the code as used must not let it be used again later.
    monkeypatch.setattr(auth_routes, "claim_totp_step", busy)
    r = await sign_in(client, account)
    assert r.status_code == 401 and r.json() == REFUSED
    assert "A second-factor code could not be checked (OperationalError)." in logs.text


async def test_account_routes_need_the_account(
    account: Owner, client: AsyncClient, engine: AsyncEngine
) -> None:
    await sign_in(client, account)
    # As if the account were removed from the command line while a session was open.
    async with engine.begin() as conn:
        await conn.execute(delete(account_table))
    r = await post(client, "/api/account/recovery-codes", {"password": account.password})
    assert r.status_code == 409 and r.json() == {"detail": "Panoptes is not set up yet."}


async def test_a_burst_from_one_address_is_checked_one_at_a_time(
    account: Owner, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    hasher = CountingHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(passwords, "HASHER", hasher)
    CountingHasher.calls = 0
    headers = await csrf_headers(client)
    body = {"username": account.username, "password": WRONG, "code": account.code()}
    results = await asyncio.gather(
        *(client.post("/api/auth/sign-in", json=body, headers=headers) for _ in range(10))
    )
    # Five failures are free and the sixth locks, so only six can have been looked at.
    assert CountingHasher.calls == 6
    assert sorted(r.status_code for r in results) == [401] * 6 + [429] * 4


async def test_a_burst_across_addresses_does_not_overshoot_the_global_limit(
    account: Owner, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    hasher = CountingHasher(time_cost=1, memory_cost=8, parallelism=1)
    monkeypatch.setattr(passwords, "HASHER", hasher)

    async def attempt(index: int) -> Response:
        transport = ASGITransport(app=app, client=(f"192.0.2.{index}", 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, password=WRONG)

    CountingHasher.calls = 0
    results = await asyncio.gather(*(attempt(index) for index in range(1, 41)))
    assert CountingHasher.calls == 31
    assert sorted(r.status_code for r in results) == [401] * 31 + [429] * 9


async def test_an_address_that_signed_in_before_passes_the_global_limit(
    account: Owner, app: FastAPI, clock: Clock
) -> None:
    async def attempt(address: str, **details: str) -> Response:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, **details)

    owner = "203.0.113.9"
    assert (await attempt(owner)).status_code == 200
    clock.advance(30_000)
    for index in range(1, 32):
        assert (await attempt(f"192.0.2.{index}", password=WRONG)).status_code == 401
    assert (await attempt("198.51.100.7")).status_code == 429
    assert (await attempt(owner)).status_code == 200
    # Still under its own lockout, like any other address.
    clock.advance(30_000)
    for _ in range(6):
        assert (await attempt(owner, password=WRONG)).status_code == 401
    assert (await attempt(owner)).status_code == 429


async def test_sign_ins_from_two_addresses_hash_side_by_side(
    account: Owner, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    running, most = 0, 0
    guard = threading.Lock()

    class SlowHasher(PasswordHasher):
        def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
            nonlocal running, most
            with guard:
                running += 1
                most = max(most, running)
            time.sleep(0.05)
            with guard:
                running -= 1
            return super().verify(hash, password)

    monkeypatch.setattr(passwords, "HASHER", SlowHasher(time_cost=1, memory_cost=8, parallelism=1))

    async def attempt(address: str) -> Response:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, password=WRONG)

    await asyncio.gather(attempt("192.0.2.1"), attempt("192.0.2.2"))
    # The limit on all addresses is decided before the hash, not held across it.
    assert most == 2


async def test_a_rehash_on_sign_in_is_not_a_password_change(
    account: Owner, client: AsyncClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with engine.connect() as conn:
        before = (await conn.execute(select(account_table.c.password_changed_ms))).scalar_one()
    monkeypatch.setattr(
        passwords, "HASHER", PasswordHasher(time_cost=2, memory_cost=8, parallelism=1)
    )
    account.clock.advance(60_000)
    assert (await sign_in(client, account)).status_code == 200
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                select(account_table.c.password_hash, account_table.c.password_changed_ms)
            )
        ).one()
    assert ",t=2," in row.password_hash and row.password_changed_ms == before


async def test_two_addresses_in_one_ipv6_network_share_a_lockout(
    account: Owner, app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    async def attempt(address: str, **details: str) -> Response:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, **details)

    first, second = "2001:db8:1:2::1", "2001:db8:1:2:aaaa:bbbb:cccc:dddd"
    for address in (first, second, first):
        assert (await attempt(address, password=WRONG)).status_code == 401
    for address in (second, first, second):
        assert (await attempt(address, password=WRONG)).status_code == 401
    # The sixth failure, however the addresses alternated, locks the whole /64.
    assert (await attempt(first)).status_code == 429
    assert (await attempt(second)).status_code == 429
    async with engine.connect() as conn:
        failures = await get_failures(conn, "2001:db8:1:2::/64")
    assert failures is not None and failures.count == 6
    # Another network is not affected, and neither is an IPv4 client.
    assert (await attempt("2001:db8:1:3::1")).status_code == 200
    # A code is accepted once, so the next sign-in waits for the next one.
    clock.advance(30_000)
    assert (await attempt("192.0.2.7")).status_code == 200


async def test_an_ipv4_mapped_address_is_locked_out_as_its_ipv4_address(
    account: Owner, app: FastAPI
) -> None:
    async def attempt(address: str, **details: str) -> Response:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, **details)

    for address in ("192.0.2.9", "::ffff:192.0.2.9") * 3:
        assert (await attempt(address, password=WRONG)).status_code == 401
    assert (await attempt("192.0.2.9")).status_code == 429


async def test_a_known_ipv6_client_spares_its_whole_network_from_the_global_limit(
    account: Owner, app: FastAPI, clock: Clock
) -> None:
    async def attempt(address: str, **details: str) -> Response:
        transport = ASGITransport(app=app, client=(address, 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await sign_in(client, account, **details)

    assert (await attempt("2001:db8:9:9::1")).status_code == 200
    clock.advance(30_000)
    for index in range(1, 32):
        assert (await attempt(f"192.0.2.{index}", password=WRONG)).status_code == 401
    assert (await attempt("198.51.100.7")).status_code == 429
    # Privacy extensions rotate the low 64 bits; the owner is still the same network.
    assert (await attempt("2001:db8:9:9:1234:5678:9abc:def0")).status_code == 200
