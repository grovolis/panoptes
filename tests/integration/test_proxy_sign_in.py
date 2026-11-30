import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from fakes.authenticator import SoftAuthenticator
from panoptes.api import guard
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema

HEADER = "Remote-User"
SECRET = "synthetic-proxy-secret-0123456789abcdefg"  # noqa: S105  (made up for the tests)
TRUSTED = "172.18.0.0/16"
PROXY, STRANGER, BROWSER = "172.18.0.2", "198.51.100.7", "192.0.2.77"
ORIGIN = "https://hub.example.test"
NEW_PASSWORD = "another synthetic passphrase for tests"  # noqa: S105  (made up for the tests)
# A name the proxy might send that is not the owner's, which must never be kept or repeated.
STRANGER_NAME = "synthetic-intruder-7f3a"

IGNORED = (
    "A request carried Remote-User without the proxy's secret, or from an address that is not "
    "a trusted proxy, so it was treated as any other."
)
MISMATCH = (
    "Your proxy signed you in as a user Panoptes does not have. The name in Remote-User must "
    "match the Panoptes account's user name exactly."
)
SIGN_OUT_THERE = {
    "detail": "You're signed in through your proxy. Sign out there to sign out of Panoptes."
}
OUT_OF_DATE = {"detail": "This page is out of date. Reload it and try again."}
INVALID = {"detail": "The request is not valid."}
FACTOR_REFUSED = {"detail": "The code or passkey is not right."}
CURRENT_REFUSED = {"detail": "The current password is not right."}

Headers = list[tuple[str, str]]


def proxying(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "proxy_user_header": HEADER,
            "proxy_secret": SecretStr(SECRET),
            "trusted_proxies": TRUSTED,
        }
    )


@pytest.fixture
def proxy_app(settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    return create_app(proxying(settings), engine, box=box, clock=clock)


def connection(app: FastAPI, peer: str) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, client=(peer, 50000)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    )


@pytest.fixture
async def proxy(proxy_app: FastAPI) -> AsyncIterator[AsyncClient]:
    """A browser reached through the authenticating proxy, which is a trusted address."""
    async with connection(proxy_app, PROXY) as client:
        yield client


@pytest.fixture
async def stranger(proxy_app: FastAPI) -> AsyncIterator[AsyncClient]:
    """A connection from an address that is not a trusted proxy."""
    async with connection(proxy_app, STRANGER) as client:
        yield client


@pytest.fixture
def authenticator() -> SoftAuthenticator:
    return SoftAuthenticator(ORIGIN)


def vouched(user: str | None = "owner", *, secret: str | None = SECRET) -> Headers:
    """What the proxy adds to a request: the client, the scheme, its secret and the user."""
    headers = [("X-Forwarded-For", BROWSER), ("X-Forwarded-Proto", "https")]
    if secret is not None:
        headers.append(("X-Panoptes-Proxy-Secret", secret))
    if user is not None:
        headers.append((HEADER, user))
    return headers


async def state(client: AsyncClient, headers: Headers | None = None) -> dict[str, Any]:
    r = await client.get("/api/auth/state", headers=vouched() if headers is None else headers)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def post(
    client: AsyncClient, path: str, body: object = None, headers: Headers | None = None
) -> Response:
    given = vouched() if headers is None else headers
    token = (await state(client, given))["csrf"]
    return await client.post(path, json=body, headers=[*given, ("X-CSRF-Token", token)])


async def session_vias(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.select(schema.sessions.c.via))).scalars())


async def failure_rows(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        count = sa.select(sa.func.count()).select_from(schema.sign_in_failures)
        return (await conn.execute(count)).scalar_one()


def session_cookie(response: Response) -> str:
    found = [
        h for h in response.headers.get_list("set-cookie") if h.startswith("panoptes_session=")
    ]
    assert len(found) == 1, found
    return found[0].lower()


def ignored_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == IGNORED]


async def test_header_signs_in_and_state_says_proxy(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    r = await proxy.get("/api/auth/state", headers=vouched())
    body = r.json()
    assert body["signed_in"] is True
    assert body["via"] == "proxy"
    assert body["proxy_mismatch"] is None
    cookie = session_cookie(r)
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert await session_vias(engine) == ["proxy"]
    # The same session carries on: the next request opens no other.
    assert (await state(proxy))["csrf"] == body["csrf"]
    assert (await proxy.get("/api/account/passkeys", headers=vouched())).status_code == 200
    assert await session_vias(engine) == ["proxy"]
    # And a change made with the token that state handed over passes the guard.
    r = await post(proxy, "/api/auth/sign-out-everywhere")
    assert r.status_code == 204


async def test_a_first_state_change_without_the_token_is_out_of_date_and_opens_nothing(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    r = await proxy.post("/api/auth/sign-out-everywhere", headers=vouched())
    assert (r.status_code, r.json()) == (403, OUT_OF_DATE)
    assert "panoptes_session" not in r.headers.get("set-cookie", "")
    assert await session_vias(engine) == []
    # The reload reads the state, which opens it.
    assert (await state(proxy))["via"] == "proxy"
    assert await session_vias(engine) == ["proxy"]


async def test_a_protected_read_before_the_state_is_refused_and_opens_nothing(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    r = await proxy.get("/api/account/passkeys", headers=vouched())
    assert (r.status_code, r.json()) == (401, {"detail": "Sign in first."})
    assert "panoptes_session" not in r.headers.get("set-cookie", "")
    assert await session_vias(engine) == []
    assert (await state(proxy))["via"] == "proxy"
    assert (await proxy.get("/api/account/passkeys", headers=vouched())).status_code == 200
    assert await session_vias(engine) == ["proxy"]


@pytest.mark.parametrize("origin", [ORIGIN, "https://elsewhere.example.test"])
async def test_a_proxied_post_with_no_session_writes_no_session(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine, origin: str
) -> None:
    # A page on another site could make the owner's browser send this through the proxy, which
    # would vouch for it; opening a session here would write a row for every such request.
    r = await proxy.post(
        "/api/auth/sign-out-everywhere",
        headers=[*vouched(), ("Origin", origin), ("X-CSRF-Token", "x" * 32)],
    )
    assert r.status_code == 403
    assert "panoptes_session" not in r.headers.get("set-cookie", "")
    assert await session_vias(engine) == []


@pytest.mark.parametrize("with_secret", [True, False])
async def test_the_way_back_through_a_second_hostname_needs_the_secret(
    proxy_app: FastAPI, account: Owner, engine: AsyncEngine, with_secret: bool
) -> None:
    # A second hostname on the proxy that sends the secret but never a user. The connection is
    # plain HTTP, as from a proxy to the hub, so the scheme is https only if the hub believes the
    # proxy's X-Forwarded-Proto, which it does only with the secret.
    headers = vouched(None, secret=SECRET if with_secret else None)
    transport = ASGITransport(app=proxy_app, client=(PROXY, 50000))
    async with AsyncClient(
        transport=transport, base_url="http://hub.example.test", headers={"Origin": ORIGIN}
    ) as client:
        r = await client.get("/api/auth/state", headers=headers)
        assert r.status_code == 200, r.text
        token = r.json()["csrf"]
        # httpx keeps a Secure cookie from an http:// answer but never sends it back over one.
        given = "; ".join(
            f"{name}={value}"
            for name, value in r.cookies.items()
            if name in {"panoptes_csrf", "panoptes_session"}
        )
        r = await client.post(
            "/api/auth/sign-in",
            json={
                "username": account.username,
                "password": account.password,
                "code": account.code(),
            },
            headers=[*headers, ("X-CSRF-Token", token), ("Cookie", given)],
        )
    if with_secret:
        assert r.status_code == 200, r.text
        assert "secure" in session_cookie(r)
        assert await session_vias(engine) == ["password"]
    else:
        assert r.status_code == 403
        assert await session_vias(engine) == []


async def test_untrusted_peer_with_right_secret_is_not_signed_in(
    stranger: AsyncClient, account: Owner, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        body = await state(stranger)
    assert body["signed_in"] is False
    assert body["proxy_mismatch"] is None
    assert await session_vias(engine) == []
    assert len(ignored_warnings(caplog)) == 1


async def test_trusted_peer_without_secret_is_not_signed_in_and_warns_once_a_minute(
    proxy: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        for secret in (None, "w" * 40, SECRET[:-1], None):
            body = await state(proxy, vouched(secret=secret))
            assert body["signed_in"] is False
            assert body["proxy_mismatch"] is None
        assert len(ignored_warnings(caplog)) == 1
        clock.advance(59_999)
        await state(proxy, vouched(secret=None))
        assert len(ignored_warnings(caplog)) == 1
        clock.advance(1)
        await state(proxy, vouched(secret=None))
        assert len(ignored_warnings(caplog)) == 2
    assert await session_vias(engine) == []
    assert ignored_warnings(caplog)[0].levelno == logging.WARNING


async def test_name_differing_in_case_is_a_mismatch(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    for name in ("Owner", "OWNER", "owner2", " owne"):
        body = await state(proxy, vouched(name))
        assert body["signed_in"] is False
        assert body["proxy_mismatch"] == MISMATCH
    assert await session_vias(engine) == []


async def test_surrounding_spaces_are_trimmed(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    body = await state(proxy, vouched("  owner "))
    assert body["signed_in"] is True and body["via"] == "proxy"


@pytest.mark.parametrize("name", ["", "   "])
async def test_empty_or_spaces_name_is_not_signed_in(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine, name: str
) -> None:
    body = await state(proxy, vouched(name))
    assert body["signed_in"] is False
    assert body["proxy_mismatch"] is None
    assert await session_vias(engine) == []


async def test_two_user_headers_are_a_mismatch(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    for second in ("owner", STRANGER_NAME):
        body = await state(proxy, [*vouched(), (HEADER, second)])
        assert body["signed_in"] is False
        assert body["proxy_mismatch"] == MISMATCH
    assert await session_vias(engine) == []


async def test_mismatch_shows_sentence_and_counts_nothing(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    for _ in range(10):
        body = await state(proxy, vouched(STRANGER_NAME))
        assert body["proxy_mismatch"] == MISMATCH
    assert await failure_rows(engine) == 0
    # The password form behind the same proxy still works.
    r = await post(
        proxy,
        "/api/auth/sign-in",
        {"username": account.username, "password": account.password, "code": account.code()},
        vouched(STRANGER_NAME),
    )
    assert r.status_code == 200, r.text


async def test_proxy_session_ends_when_the_header_goes(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await state(proxy))["signed_in"] is True
    r = await proxy.get("/api/auth/state", headers=vouched(None))
    assert r.json()["signed_in"] is False
    assert r.json()["proxy_mismatch"] is None
    assert 'panoptes_session=""' in session_cookie(r)
    assert await session_vias(engine) == []
    assert (await proxy.get("/api/account/passkeys", headers=vouched(None))).status_code == 401


async def test_proxy_session_ends_when_the_secret_goes(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await state(proxy))["signed_in"] is True
    cookie = proxy.cookies.get("panoptes_session")
    assert (await state(proxy, vouched(secret=None)))["signed_in"] is False
    assert await session_vias(engine) == []
    # Even with the cookie given back, the session is gone.
    proxy.cookies.set("panoptes_session", cookie or "", domain="hub.example.test")
    r = await proxy.get("/api/account/passkeys", headers=vouched(secret=None))
    assert r.status_code == 401


async def test_proxy_session_ends_when_the_name_changes(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await state(proxy))["signed_in"] is True
    body = await state(proxy, vouched(STRANGER_NAME))
    assert body["signed_in"] is False
    assert body["proxy_mismatch"] == MISMATCH
    assert await session_vias(engine) == []


async def test_proxy_session_ends_when_header_sign_in_is_turned_off(
    proxy: AsyncClient,
    account: Owner,
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
) -> None:
    assert (await state(proxy))["signed_in"] is True
    cookie = proxy.cookies.get("panoptes_session") or ""
    trusting = settings.model_copy(update={"trusted_proxies": TRUSTED})
    plain = create_app(trusting, engine, box=box, clock=clock)
    async with connection(plain, PROXY) as client:
        client.cookies.set("panoptes_session", cookie, domain="hub.example.test")
        assert (await state(client))["signed_in"] is False
    assert await session_vias(engine) == []


async def test_password_session_is_untouched_by_proxy_checks(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine, clock: Clock
) -> None:
    r = await post(
        proxy,
        "/api/auth/sign-in",
        {"username": account.username, "password": account.password, "code": account.code()},
        vouched(None),
    )
    assert r.status_code == 200, r.text
    for headers in (vouched(), vouched(None), vouched(STRANGER_NAME), vouched(secret=None), []):
        body = await state(proxy, headers)
        assert body["signed_in"] is True and body["via"] == "password", headers
        assert body["proxy_mismatch"] is None
    assert await session_vias(engine) == ["password"]


async def test_direct_request_gets_the_normal_sign_in(
    stranger: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    body = await state(stranger, [])
    assert body["signed_in"] is False and body["proxy_mismatch"] is None
    assert (await stranger.get("/api/account/passkeys")).status_code == 401
    r = await post(
        stranger,
        "/api/auth/sign-in",
        {"username": account.username, "password": account.password, "code": account.code()},
        [],
    )
    assert r.status_code == 200, r.text
    assert (await state(stranger, []))["via"] == "password"


async def test_sign_out_on_proxy_session_is_409(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    r = await post(proxy, "/api/auth/sign-out")
    assert (r.status_code, r.json()) == (409, SIGN_OUT_THERE)
    assert "panoptes_session" not in r.headers.get("set-cookie", "")
    assert await session_vias(engine) == ["proxy"]


async def test_sign_out_everywhere_keeps_the_proxy_session(
    proxy_app: FastAPI, proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    async with connection(proxy_app, STRANGER) as elsewhere:
        assert (await sign_in(elsewhere, account)).status_code == 200
        assert (await state(proxy))["via"] == "proxy"
        r = await post(proxy, "/api/auth/sign-out-everywhere")
        assert r.status_code == 204
        assert "panoptes_session" not in r.headers.get("set-cookie", "")
        assert (await state(elsewhere, []))["signed_in"] is False
    assert (await state(proxy))["signed_in"] is True
    assert await session_vias(engine) == ["proxy"]


async def test_sign_out_everywhere_from_a_password_session_still_ends_it(
    stranger: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await sign_in(stranger, account)).status_code == 200
    r = await post(stranger, "/api/auth/sign-out-everywhere", headers=[])
    assert r.status_code == 204
    assert await session_vias(engine) == []


async def test_change_password_from_proxy_needs_a_code_or_passkey_not_the_password(
    proxy_app: FastAPI,
    proxy: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    authenticator: SoftAuthenticator,
) -> None:
    path = "/api/account/password"
    passkey_id = await add_passkey(proxy, account, authenticator)
    clock.advance(30_000)
    async with connection(proxy_app, STRANGER) as elsewhere:
        assert (await sign_in(elsewhere, account)).status_code == 200
        clock.advance(30_000)
        refused = [
            {"current_password": account.password, "new_password": NEW_PASSWORD},
            {"new_password": NEW_PASSWORD},
            {
                "current_password": account.password,
                "new_password": NEW_PASSWORD,
                "code": account.code(),
            },
            {
                "new_password": NEW_PASSWORD,
                "code": account.code(),
                "passkey": await confirm(proxy, authenticator),
            },
        ]
        for body in refused:
            r = await post(proxy, path, body)
            assert (r.status_code, r.json()) == (422, INVALID), body
        r = await post(proxy, path, {"new_password": NEW_PASSWORD, "code": account.wrong_code()})
        assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
        r = await post(proxy, path, {"new_password": NEW_PASSWORD, "code": account.code()})
        assert r.status_code == 204, r.text
        # The other sessions end, and this one carries on.
        assert (await state(elsewhere, []))["signed_in"] is False
    assert (await state(proxy))["via"] == "proxy"
    passkey = await confirm(proxy, authenticator)
    r = await post(proxy, path, {"new_password": account.password, "passkey": passkey})
    assert r.status_code == 204, r.text
    assert passkey_id > 0


async def test_a_password_session_cannot_skip_the_password(
    stranger: AsyncClient, account: Owner, clock: Clock
) -> None:
    assert (await sign_in(stranger, account)).status_code == 200
    clock.advance(30_000)
    for path, body in (
        ("/api/account/password", {"new_password": NEW_PASSWORD, "code": account.code()}),
        ("/api/account/recovery-codes", {"code": account.code()}),
        ("/api/account/passkeys/options", {"code": account.code()}),
    ):
        r = await post(stranger, path, body, [])
        assert (r.status_code, r.json()) == (422, INVALID), path
    body = {"current_password": "not the password at all", "new_password": NEW_PASSWORD}
    r = await post(stranger, "/api/account/password", body, [])
    assert (r.status_code, r.json()) == (403, CURRENT_REFUSED)


async def test_new_codes_from_proxy_need_a_code_or_passkey_not_the_password(
    proxy: AsyncClient, account: Owner, clock: Clock, authenticator: SoftAuthenticator
) -> None:
    path = "/api/account/recovery-codes"
    await add_passkey(proxy, account, authenticator)
    clock.advance(30_000)
    r = await post(proxy, path, {"password": account.password})
    assert (r.status_code, r.json()) == (422, INVALID)
    r = await post(proxy, path, {"code": account.wrong_code()})
    assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
    r = await post(proxy, path, {"code": account.code()})
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) > 0
    r = await post(proxy, path, {"passkey": await confirm(proxy, authenticator)})
    assert r.status_code == 200, r.text
    # A recovery code confirms too, once.
    code = r.json()["recovery_codes"][0]
    assert (await post(proxy, path, {"code": code})).status_code == 200
    assert (await post(proxy, path, {"code": code})).status_code == 403


async def test_adding_a_passkey_from_proxy_needs_a_code_or_passkey_not_the_password(
    proxy: AsyncClient, account: Owner, clock: Clock, authenticator: SoftAuthenticator
) -> None:
    path = "/api/account/passkeys/options"
    r = await post(proxy, path, {"password": account.password})
    assert (r.status_code, r.json()) == (422, INVALID)
    r = await post(proxy, path, {"code": account.wrong_code()})
    assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
    await add_passkey(proxy, account, authenticator)
    second = SoftAuthenticator(ORIGIN)
    r = await post(proxy, path, {"passkey": await confirm(proxy, authenticator)})
    assert r.status_code == 200, r.text
    credential = second.create(r.json()["options"])
    body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": "Phone"}
    assert (await post(proxy, "/api/account/passkeys", body)).status_code == 200


async def test_removing_a_passkey_from_proxy_needs_a_code_or_another_passkey_alone(
    proxy: AsyncClient, account: Owner, clock: Clock, authenticator: SoftAuthenticator
) -> None:
    first = await add_passkey(proxy, account, authenticator, "First")
    clock.advance(30_000)
    other = SoftAuthenticator(ORIGIN)
    second = await add_passkey(proxy, account, other, "Second")
    clock.advance(30_000)

    def path(passkey_id: int) -> str:
        return f"/api/account/passkeys/{passkey_id}/remove"

    for body in (
        {"password": account.password, "code": account.code()},
        {"password": account.password},
        {},
        {"code": account.code(), "passkey": await confirm(proxy, other)},
    ):
        r = await post(proxy, path(first), body)
        assert (r.status_code, r.json()) == (422, INVALID), body
    r = await post(proxy, path(first), {"code": account.wrong_code()})
    assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
    # The passkey being removed cannot vouch for its own removal.
    r = await post(proxy, path(first), {"passkey": await confirm(proxy, authenticator)})
    assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
    r = await post(proxy, path(first), {"passkey": await confirm(proxy, other)})
    assert r.status_code == 200 and r.json() == {"left": 1}
    r = await post(proxy, path(second), {"code": account.code()})
    assert r.status_code == 200 and r.json() == {"left": 0}


async def test_a_wrong_code_from_proxy_counts_toward_the_lockout(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    path = "/api/account/recovery-codes"
    for _ in range(4):
        assert (await post(proxy, path, {"code": account.wrong_code()})).status_code == 403
    async with engine.connect() as conn:
        counts = (await conn.execute(sa.select(schema.sign_in_failures.c.count))).scalars()
        assert list(counts) == [4]


async def test_secret_and_header_value_in_no_log_body_or_row(
    proxy_app: FastAPI,
    proxy: AsyncClient,
    stranger: AsyncClient,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bodies: list[str] = []

    async def kept(response: Response) -> Response:
        bodies.append(response.text)
        bodies.append(json.dumps(list(response.headers.items())))
        return response

    with caplog.at_level(logging.DEBUG):
        kept_state = await proxy.get("/api/auth/state", headers=vouched(STRANGER_NAME))
        await kept(kept_state)
        await kept(await stranger.get("/api/auth/state", headers=vouched(STRANGER_NAME)))
        wrong = vouched(STRANGER_NAME, secret="w" * 40)
        await kept(await proxy.get("/api/auth/state", headers=wrong))
        await kept(await proxy.get("/api/auth/state", headers=[*vouched(), (HEADER, "x")]))
        await kept(await proxy.get("/api/auth/state", headers=vouched()))
        await kept(await proxy.get("/api/account/passkeys", headers=vouched()))
        await kept(await post(proxy, "/api/auth/sign-out"))
        await kept(await post(proxy, "/api/account/recovery-codes", {"code": "000000"}))
        clock.advance(60_000)
        await kept(await proxy.get("/api/auth/state", headers=vouched(secret=None)))
    assert ignored_warnings(caplog)
    for text in (*bodies, caplog.text, *(r.getMessage() for r in caplog.records)):
        assert SECRET not in text
        assert STRANGER_NAME not in text
    async with engine.connect() as conn:
        for table in schema.metadata.sorted_tables:
            for row in (await conn.execute(sa.select(table))).all():
                assert SECRET not in repr(row), table.name
                assert STRANGER_NAME not in repr(row), table.name


async def add_passkey(
    client: AsyncClient,
    owner: Owner,
    authenticator: SoftAuthenticator,
    name: str = "Laptop",
) -> int:
    r = await post(client, "/api/account/passkeys/options", {"code": owner.code()})
    assert r.status_code == 200, r.text
    credential = authenticator.create(r.json()["options"])
    body = {"challenge_id": r.json()["challenge_id"], "credential": credential, "name": name}
    r = await post(client, "/api/account/passkeys", body)
    assert r.status_code == 200, r.text
    passkey_id: int = r.json()["id"]
    return passkey_id


async def confirm(client: AsyncClient, authenticator: SoftAuthenticator) -> dict[str, Any]:
    r = await post(client, "/api/auth/passkey/options", {"purpose": "confirm"})
    assert r.status_code == 200, r.text
    return {
        "challenge_id": r.json()["challenge_id"],
        "credential": authenticator.get(r.json()["options"]),
    }


async def test_before_setup_the_header_opens_nothing_and_shows_no_mismatch(
    proxy: AsyncClient, engine: AsyncEngine
) -> None:
    body = await state(proxy)
    assert body["account"] is False and body["signed_in"] is False
    assert body["proxy_mismatch"] is None
    assert await session_vias(engine) == []


async def test_an_account_that_cannot_be_read_shows_no_mismatch(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(_conn: object) -> str | None:
        raise OperationalError("SELECT", {}, Exception("unreadable"))

    monkeypatch.setattr(guard, "get_username", unreadable)
    body = await state(proxy)
    assert body["signed_in"] is False
    assert body["proxy_mismatch"] is None
    assert await session_vias(engine) == []


async def test_a_public_route_opens_no_session_but_the_state_does(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    for _ in range(3):
        r = await proxy.get("/api/health", headers=vouched())
        assert r.status_code == 200
        assert "panoptes_session" not in r.headers.get("set-cookie", "")
    assert await session_vias(engine) == []
    assert (await state(proxy))["via"] == "proxy"
    assert await session_vias(engine) == ["proxy"]


async def test_a_public_route_still_ends_a_proxy_session_the_proxy_no_longer_vouches_for(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await state(proxy))["via"] == "proxy"
    r = await proxy.get("/api/health", headers=vouched(None))
    assert 'panoptes_session=""' in session_cookie(r)
    assert await session_vias(engine) == []


async def test_a_proxy_session_confirms_under_the_global_limit_from_any_address(
    proxy_app: FastAPI, proxy: AsyncClient, account: Owner, clock: Clock
) -> None:
    # Opening a proxy session remembers its address as the owner's, which spares sign-in the
    # limit on all addresses; a confirmation through the proxy is never spared, since the proxy
    # names the address and a new session from a new one would give it five more guesses.
    await state(proxy)
    for _ in range(31):
        proxy_app.state.confirm_limit.record_failure(clock())
    r = await post(proxy, "/api/account/recovery-codes", {"code": account.code()})
    assert r.status_code == 429


async def test_a_flood_of_sign_in_failures_never_blocks_a_proxy_confirmation(
    proxy_app: FastAPI, proxy: AsyncClient, account: Owner, clock: Clock
) -> None:
    # Anyone can fail sign-in; only a signed-in session can use up the confirmations' limit.
    await state(proxy)
    for _ in range(100):
        proxy_app.state.global_limit.record_failure(clock())
    r = await post(proxy, "/api/account/recovery-codes", {"code": account.code()})
    assert r.status_code == 200


async def test_a_session_that_keeps_guessing_codes_is_ended_whatever_addresses_it_names(
    proxy: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    # A proxy that holds the secret writes the client's address, so it could name a new one for
    # every guess; the session itself gets five.
    token = (await state(proxy))["csrf"]
    answers = []
    for n in range(1, 6):
        headers = [
            ("X-Forwarded-For", f"192.0.2.{n}"),
            ("X-Forwarded-Proto", "https"),
            ("X-Panoptes-Proxy-Secret", SECRET),
            (HEADER, "owner"),
            ("X-CSRF-Token", token),
        ]
        r = await proxy.post(
            "/api/account/recovery-codes", json={"code": account.wrong_code()}, headers=headers
        )
        answers.append((r.status_code, r.json()))
    assert answers[:4] == [(403, FACTOR_REFUSED)] * 4
    assert answers[4] == (
        401,
        {"detail": "Too many wrong answers. This session has ended; sign in again."},
    )
    assert await session_vias(engine) == []


async def test_guesses_sent_at_once_from_many_addresses_still_get_five(
    proxy: AsyncClient, account: Owner
) -> None:
    import asyncio

    token = (await state(proxy))["csrf"]

    def headers(n: int) -> Headers:
        return [
            ("X-Forwarded-For", f"192.0.2.{n}"),
            ("X-Forwarded-Proto", "https"),
            ("X-Panoptes-Proxy-Secret", SECRET),
            (HEADER, "owner"),
            ("X-CSRF-Token", token),
        ]

    answers = await asyncio.gather(
        *(
            proxy.post(
                "/api/account/recovery-codes",
                json={"code": account.wrong_code()},
                headers=headers(n),
            )
            for n in range(1, 11)
        )
    )
    assert sorted(r.status_code for r in answers) == [401] * 6 + [403] * 4
