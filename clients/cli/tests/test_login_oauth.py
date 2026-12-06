"""Signing pan in by OAuth: pan listens on the loopback interface, sends the owner's browser to
the hub, checks what comes back, and keeps the tokens as it keeps an owner-made one; then renews
them under the profile's lock, and says to sign in again once the hub has ended the grant."""

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import anyio
import httpx
import httpx2
import pytest
import sqlalchemy as sa
from argon2 import PasswordHasher
from mcp.client import Client
from mcp.shared.memory import create_client_server_memory_streams
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import KEY, PASSWORD, SECRET, SECRET_KEY, USERNAME, Owner, csrf_headers, sign_in
from pan import oauth
from pan.errors import PanError
from pan.hub import MOVED
from pan.profiles import Credentials
from panoptes.auth import passwords
from panoptes.auth.codes import code_hash, new_recovery_codes
from panoptes.auth.grants import Scope
from panoptes.config import Settings, load_settings
from panoptes.crypto import SecretBox
from panoptes.db.schema import grants, mcp_audit
from panoptes.oauth.clients import KNOWN_DOCUMENT_CLIENTS
from panoptes.store.auth import create_account, mark_setup_completed, replace_recovery_codes

from .conftest import Hub, Pan

HUB = "https://hub.example.test"
ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(
        {
            "PANOPTES_DATA_DIR": str(tmp_path / "hub"),
            "PANOPTES_DOCKER_HOST": "none",
            "PANOPTES_SECRET_KEY": SECRET_KEY,
            "PANOPTES_LAN_URL": HUB,
        }
    )


@pytest.fixture(autouse=True)
def _cheap_password_hasher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        passwords, "HASHER", PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    )


@pytest.fixture
async def account(hub: Hub) -> Owner:
    codes = new_recovery_codes()
    async with hub.engine.begin() as conn:
        await create_account(
            conn,
            SecretBox(KEY),
            username=USERNAME,
            password_hash=await passwords.hash_password(PASSWORD),
            totp_secret=SECRET,
            totp_step=hub.clock.now_ms // 30_000 - 10,
            now_ms=hub.clock.now_ms,
        )
        await replace_recovery_codes(conn, [code_hash(code) for code in codes], hub.clock.now_ms)
        await mark_setup_completed(conn, hub.clock.now_ms)
    return Owner(USERNAME, PASSWORD, SECRET, codes, hub.clock)


class Browser:
    """The owner's browser: it opens the address pan gives, signs in with the password and a
    code, allows the request, and follows the hub's redirect to pan's callback, changed first by
    `tamper` to stand in for an answer pan must not take."""

    def __init__(self, hub: Hub, owner: Owner, *, allow: bool = True) -> None:
        self.hub = hub
        self.owner = owner
        self.allow = allow
        self.tamper: Callable[[dict[str, str]], dict[str, str]] = lambda given: given
        self.opened: list[str] = []
        self.sent: dict[str, str] = {}
        self.page: httpx.Response | None = None
        # Whether the hub's own answer follows the changed one, as a second request.
        self.then_untouched = False
        self.pages: list[httpx.Response] = []

    async def __call__(self, address: str) -> None:
        self.opened.append(address)
        parts = urlsplit(address)
        transport = httpx.ASGITransport(app=self.hub.app, client=("192.0.2.50", 50000))
        base = f"{parts.scheme}://{parts.netloc}"
        async with httpx.AsyncClient(transport=transport, base_url=base) as browser:
            opened = await browser.get(f"{parts.path}?{parts.query}")
            assert opened.status_code == 302, opened.text
            assert (await sign_in(browser, self.owner)).status_code == 200
            shown = (await browser.get("/api/oauth/consent")).json()
            body: dict[str, Any] = {
                "id": shown["id"],
                "allow": self.allow,
                "scopes": ["logs"],
                "privacy": "standard",
            }
            if self.allow:
                body["password"] = self.owner.password
            decided = await browser.post(
                "/api/oauth/consent", json=body, headers=await csrf_headers(browser)
            )
            assert decided.status_code == 200, decided.text
        redirect = urlsplit(decided.json()["redirect"])
        given = {k: v[0] for k, v in parse_qs(redirect.query).items()}
        self.sent = given
        changed = urlunsplit(redirect._replace(query=urlencode(self.tamper(dict(given)))))
        async with httpx.AsyncClient() as real:
            self.page = await real.get(changed)
            if self.then_untouched:
                self.pages.append(self.page)
                self.page = await real.get(urlunsplit(redirect))


@pytest.fixture
def browser(hub: Hub, account: Owner, pan: Pan) -> Browser:
    opened = Browser(hub, account)
    pan.browse = opened
    return opened


async def oauth_grants(engine: AsyncEngine) -> list[Any]:
    async with engine.connect() as conn:
        found = await conn.execute(sa.select(grants).where(grants.c.kind == "oauth"))
        return list(found)


async def audited(engine: AsyncEngine, tool: str) -> list[tuple[str, str | None]]:
    async with engine.connect() as conn:
        found = await conn.execute(
            sa.select(mcp_audit.c.outcome, mcp_audit.c.error_code).where(mcp_audit.c.tool == tool)
        )
        return [(row.outcome, row.error_code) for row in found]


def kept(pan: Pan, profile: str = "default") -> Credentials:
    text = pan.vault.read(profile)
    assert text is not None
    found = Credentials.loads(text)
    assert found is not None
    return found


def secrets_of(browser: Browser, pan: Pan) -> list[str]:
    stored = kept(pan)
    return [browser.sent["code"], stored.token, str(stored.refresh_token)]


async def test_pan_signs_in_through_the_owners_browser(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    ran = await pan("login", HUB)
    assert ran.code == 0, ran.err
    (asked,) = browser.opened
    # The address pan prints is the one it opens, for a browser on another screen.
    assert asked in ran.err
    query = {k: v[0] for k, v in parse_qs(urlsplit(asked).query).items()}
    assert query["client_id"] == oauth.CLIENT_ID
    assert query["code_challenge_method"] == "S256"
    assert query["resource"] == f"{HUB}/mcp"
    redirect = urlsplit(query["redirect_uri"])
    assert (redirect.scheme, redirect.hostname, redirect.path) == ("http", "127.0.0.1", "/callback")
    assert browser.page is not None and browser.page.status_code == 200
    stored = kept(pan)
    assert stored.token.startswith("pna_") and str(stored.refresh_token).startswith("pnr_")
    # Neither the code nor a token is printed, nor sent back to the browser's page.
    for secret in secrets_of(browser, pan):
        assert secret not in ran.out + ran.err
        assert secret not in browser.page.text
    (grant,) = await oauth_grants(hub.engine)
    assert (grant.client_id, grant.audience, grant.name) == (oauth.CLIENT_ID, "lan", "pan")
    assert sorted(grant.scopes) == ["logs", "read"]
    assert (await pan("status")).code == 0
    assert "read_logs" in (await pan("tools")).out


async def test_pan_refuses_a_hub_that_signs_in_as_another_address(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    # The hub's documents name its own address, which is not the one pan was given.
    ran = await pan("login", "https://other.example.test")
    assert ran.code == 3
    assert "other.example.test" in ran.err
    assert browser.opened == []
    assert pan.vault.read("default") is None


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param(lambda given: {k: v for k, v in given.items() if k != "iss"}, id="no iss"),
        pytest.param(lambda given: given | {"iss": "https://other.example.test"}, id="another iss"),
    ],
)
async def test_pan_takes_only_an_answer_for_its_own_sign_in_from_this_hub(
    hub: Hub,
    pan: Pan,
    browser: Browser,
    tamper: Callable[[dict[str, str]], dict[str, str]],
) -> None:
    browser.tamper = tamper
    ran = await pan("login", HUB)
    assert ran.code == 3
    assert browser.sent["code"] not in ran.out + ran.err
    assert pan.vault.read("default") is None
    # The code was never exchanged, so the hub made no grant.
    assert await oauth_grants(hub.engine) == []
    assert browser.page is not None and browser.page.status_code == 400


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param(lambda given: given | {"state": "another-sign-in"}, id="another state"),
        pytest.param(lambda given: {k: v for k, v in given.items() if k != "state"}, id="no state"),
        pytest.param(
            lambda given: given | {"state": given["state"] + "x", "iss": "x"}, id="near state"
        ),
    ],
)
async def test_pan_passes_over_an_answer_for_another_sign_in_and_waits_for_its_own(
    hub: Hub,
    pan: Pan,
    browser: Browser,
    tamper: Callable[[dict[str, str]], dict[str, str]],
) -> None:
    # Any page or local program can reach the port; what it sends cannot end the sign-in.
    browser.tamper = tamper
    browser.then_untouched = True
    ran = await pan("login", HUB)
    assert ran.code == 0, ran.err
    (passed_over,) = browser.pages
    assert passed_over.status_code == 404
    assert browser.page is not None and browser.page.status_code == 200


async def test_an_idle_connection_to_the_callback_holds_nothing_up(
    hub: Hub, pan: Pan, account: Owner
) -> None:
    held: list[asyncio.StreamWriter] = []

    async def idle_first(address: str) -> None:
        port = urlsplit(parse_qs(urlsplit(address).query)["redirect_uri"][0]).port
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /callback?state=")
        held.append(writer)
        await Browser(hub, account)(address)

    pan.browse = idle_first
    started = time.monotonic()
    ran = await pan("login", HUB)
    assert ran.code == 0, ran.err
    assert time.monotonic() - started < 2
    held[0].close()


async def test_pan_says_so_when_the_owner_denies_it(hub: Hub, pan: Pan, browser: Browser) -> None:
    browser.allow = False
    ran = await pan("login", HUB)
    assert ran.code == 3
    assert "did not allow" in ran.err
    assert pan.vault.read("default") is None


async def test_pan_at_a_hub_without_oauth_says_to_use_a_token(hub: Hub, pan: Pan) -> None:
    hub.app.state.origins["lan"] = None
    ran = await pan("login", HUB)
    assert ran.code == 1
    assert "--token" in ran.err


async def test_pan_renews_its_access_once_however_many_commands_ask(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    assert (await pan("login", HUB)).code == 0
    before = kept(pan)
    pan.vault.write(
        "default", Credentials(before.token, before.refresh_token, expires_ms=0).dumps()
    )
    runs = await asyncio.gather(*(pan("status") for _ in range(3)))
    assert [ran.code for ran in runs] == [0, 0, 0], [ran.err for ran in runs]
    assert await audited(hub.engine, "oauth/refresh") == [("ok", None)]
    after = kept(pan)
    assert after.token != before.token and after.refresh_token != before.refresh_token
    assert after.expires_ms is not None and after.expires_ms > 0
    for ran in runs:
        assert str(after.refresh_token) not in ran.out + ran.err


async def test_pan_says_to_sign_in_again_once_the_hub_has_ended_the_grant(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    assert (await pan("login", HUB)).code == 0
    stale = kept(pan)
    # Another copy of the credentials renews first, so the refresh token pan holds is spent:
    # presenting it again is a reuse, and the hub ends the grant.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.app), base_url=HUB) as other:
        form = {
            "grant_type": "refresh_token",
            "refresh_token": str(stale.refresh_token),
            "client_id": oauth.CLIENT_ID,
        }
        assert (await other.post("/oauth/token", data=form)).status_code == 200
    pan.vault.write("default", Credentials(stale.token, stale.refresh_token, expires_ms=0).dumps())
    ran = await pan("status")
    assert ran.code == 3
    assert "pan login" in ran.err
    assert str(stale.refresh_token) not in ran.err
    assert await audited(hub.engine, "oauth/refresh") == [("ok", None), ("refused", "reused")]
    (grant,) = await oauth_grants(hub.engine)
    assert grant.revoked_ms is not None


async def test_logout_ends_the_grant_pan_signed_in_with(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    assert (await pan("login", HUB)).code == 0
    ran = await pan("logout")
    assert ran.code == 0 and ran.err == ""
    assert pan.vault.read("default") is None
    (grant,) = await oauth_grants(hub.engine)
    assert grant.revoked_ms is not None


async def test_the_callback_answers_nothing_but_its_own_path(
    hub: Hub, pan: Pan, account: Owner
) -> None:
    async def wander(address: str) -> None:
        port = urlsplit(parse_qs(urlsplit(address).query)["redirect_uri"][0]).port
        async with httpx.AsyncClient() as real:
            assert (await real.get(f"http://127.0.0.1:{port}/")).status_code == 404
            assert (await real.post(f"http://127.0.0.1:{port}/callback")).status_code == 404
        await Browser(hub, account)(address)

    pan.browse = wander
    assert (await pan("login", HUB)).code == 0


def test_pans_published_document_is_the_one_the_hub_knows() -> None:
    document = json.loads((ROOT / "docs" / "clients" / "pan.json").read_text())
    assert document["client_id"] == oauth.CLIENT_ID
    known = KNOWN_DOCUMENT_CLIENTS[oauth.CLIENT_ID]
    assert document["client_name"] == known.name
    assert document["redirect_uris"] == ["http://127.0.0.1/callback"]
    assert document["token_endpoint_auth_method"] == "none"  # noqa: S105  (a method's name)
    assert document["grant_types"] == ["authorization_code", "refresh_token"]
    assert known.accepts("http://127.0.0.1:49152/callback")
    assert document["scope"] == oauth.SCOPES
    assert document["response_types"] == ["code"]
    # pan listens on the address by number alone, so the hub sends it nowhere else.
    assert not known.accepts("http://localhost:49152/callback")


def documents(server: dict[str, Any], resource: dict[str, Any]) -> httpx2.MockTransport:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/.well-known/oauth-authorization-server":
            return httpx2.Response(200, json=server)
        if request.url.path == "/.well-known/oauth-protected-resource/mcp":
            return httpx2.Response(200, json=resource)
        return httpx2.Response(404)

    return httpx2.MockTransport(answer)


FITTING = {
    "issuer": HUB,
    "authorization_endpoint": f"{HUB}/oauth/authorize",
    "token_endpoint": f"{HUB}/oauth/token",
    "code_challenge_methods_supported": ["S256"],
    "authorization_response_iss_parameter_supported": True,
}
RESOURCE = {"resource": f"{HUB}/mcp", "authorization_servers": [HUB]}


@pytest.mark.parametrize(
    ("server", "resource"),
    [
        pytest.param(
            FITTING | {"code_challenge_methods_supported": ["plain"]}, RESOURCE, id="plain"
        ),
        pytest.param(
            FITTING | {"authorization_response_iss_parameter_supported": False},
            RESOURCE,
            id="no iss",
        ),
        pytest.param(
            FITTING | {"token_endpoint": "https://elsewhere.example.test/token"},
            RESOURCE,
            id="token elsewhere",
        ),
        pytest.param(
            FITTING, RESOURCE | {"resource": "https://elsewhere.example.test/mcp"}, id="resource"
        ),
        pytest.param(FITTING, RESOURCE | {"authorization_servers": []}, id="no server"),
    ],
)
async def test_pan_refuses_a_hub_that_does_not_sign_in_as_it_expects(
    pan: Pan, server: dict[str, Any], resource: dict[str, Any]
) -> None:
    opened: list[str] = []

    async def browse(address: str) -> None:
        opened.append(address)

    pan.transport = documents(server, resource)
    pan.browse = browse
    ran = await pan("login", HUB)
    assert ran.code == 1
    assert "upgrade pan" in ran.err
    assert opened == []


async def test_pan_says_when_the_hub_cannot_be_reached_or_has_a_path(pan: Pan) -> None:
    pan.transport = httpx2.MockTransport(lambda request: httpx2.Response(503))
    assert (await pan("login", HUB)).code == 4
    assert (await pan("login", f"{HUB}/panoptes")).code == 2


async def test_pan_tells_an_error_it_does_not_know_in_its_own_words(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    browser.tamper = lambda given: {
        "error": "<b>owned</b>",
        "state": given["state"],
        "iss": given["iss"],
    }
    ran = await pan("login", HUB)
    assert ran.code == 3
    assert "owned" not in ran.err and "does not know" in ran.err


async def test_pan_stops_waiting_when_no_answer_comes(hub: Hub) -> None:
    async def nothing(_address: str) -> None:
        return None

    said: list[str] = []
    with pytest.raises(PanError) as refused:
        await oauth.sign_in(
            HUB,
            browse=nothing,
            say=said.append,
            transport=httpx2.ASGITransport(app=hub.app),
            wait_s=0.05,
        )
    assert refused.value.exit_code == 3
    assert refused.value.message == oauth.NO_ANSWER
    assert said and "/oauth/authorize?" in said[0]


# The address credentials belong to


class Recording(httpx2.AsyncBaseTransport):
    """pan's transport, noting the address of every request it sends."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.sent: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(f"{request.url.scheme}://{request.url.host}{request.url.path}")
        return await self.inner.handle_async_request(request)


def recording(pan: Pan) -> Recording:
    watched = Recording(pan.transport)
    pan.transport = watched
    return watched


def set_address(pan: Pan, address: str, profile: str = "default") -> None:
    path = pan.config_dir / "config.json"
    config = json.loads(path.read_text())
    config["profiles"][profile]["url"] = address
    path.write_text(json.dumps(config))


def stored_blob(pan: Pan, profile: str = "default") -> dict[str, Any]:
    text = pan.vault.read(profile)
    assert text is not None
    found: dict[str, Any] = json.loads(text)
    return found


async def token_login(hub: Hub, pan: Pan) -> Any:
    token = await hub.token(Scope.READ)
    return await pan("login", HUB, "--token", stdin=token + "\n")


async def signed_in(hub: Hub, pan: Pan, how: str) -> None:
    if how == "oauth":
        assert (await pan("login", HUB)).code == 0
    else:
        token = await hub.token(Scope.READ)
        assert (await pan("login", HUB, "--token", stdin=token + "\n")).code == 0


@pytest.mark.parametrize("how", ["oauth", "token"])
async def test_credentials_are_never_sent_to_another_pan_url(
    hub: Hub, pan: Pan, browser: Browser, how: str
) -> None:
    await signed_in(hub, pan, how)
    if how == "oauth":
        # Due, so that a pan that renewed first would post the refresh token there.
        old = kept(pan)
        pan.vault.write(
            "default",
            Credentials(old.token, old.refresh_token, expires_ms=0, origin=HUB).dumps(),
        )
    watched = recording(pan)
    pan.env["PAN_URL"] = "https://elsewhere.example.test"
    for argv in (["status"], ["mcp"]):
        ran = await pan(*argv)
        assert ran.code == 3
        assert "PAN_TOKEN" in ran.err and "elsewhere.example.test" in ran.err
    assert watched.sent == []


@pytest.mark.parametrize("how", ["oauth", "token"])
async def test_credentials_are_never_sent_to_an_address_changed_beside_them(
    hub: Hub, pan: Pan, browser: Browser, how: str
) -> None:
    await signed_in(hub, pan, how)
    set_address(pan, "https://elsewhere.example.test")
    watched = recording(pan)
    assert (await pan("status")).code == 3
    assert watched.sent == []


async def test_the_same_address_in_another_spelling_is_the_same(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    await signed_in(hub, pan, "oauth")
    pan.env["PAN_URL"] = "HTTPS://Hub.Example.Test:443"
    assert (await pan("status")).code == 0


async def test_pan_token_goes_where_pan_url_says(hub: Hub, pan: Pan, browser: Browser) -> None:
    await signed_in(hub, pan, "oauth")
    watched = recording(pan)
    pan.env.update(
        {"PAN_TOKEN": await hub.token(Scope.READ), "PAN_URL": "https://other.example.test"}
    )
    assert (await pan("status")).code == 0
    assert all(sent.startswith("https://other.example.test/") for sent in watched.sent)


async def test_a_renewal_goes_to_the_credentials_own_address_and_keeps_it(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    await signed_in(hub, pan, "oauth")
    old = kept(pan)
    pan.vault.write(
        "default", Credentials(old.token, old.refresh_token, expires_ms=0, origin=HUB).dumps()
    )
    watched = recording(pan)
    assert (await pan("status")).code == 0
    assert f"{HUB}/oauth/token" in watched.sent
    assert all(sent.startswith(f"{HUB}/") for sent in watched.sent)
    assert stored_blob(pan)["origin"] == HUB


@pytest.mark.parametrize("how", ["oauth", "token"])
async def test_logout_revokes_only_where_the_credentials_came_from(
    hub: Hub, pan: Pan, browser: Browser, how: str
) -> None:
    await signed_in(hub, pan, how)
    set_address(pan, "https://elsewhere.example.test")
    watched = recording(pan)
    ran = await pan("logout")
    assert ran.code == 0
    assert watched.sent and all(sent.startswith(f"{HUB}/") for sent in watched.sent)
    async with hub.engine.connect() as conn:
        ended = await conn.execute(sa.select(grants.c.revoked_ms))
        assert all(row.revoked_ms is not None for row in ended)


async def test_credentials_kept_before_their_address_was_are_bound_to_it(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    await signed_in(hub, pan, "oauth")
    old = kept(pan)
    # As an earlier pan kept them: no address of their own, and due.
    legacy = {"token": old.token, "refresh_token": old.refresh_token, "expires_ms": 0}
    pan.vault.write("default", json.dumps(legacy))
    watched = recording(pan)
    assert (await pan("status")).code == 0
    assert all(sent.startswith(f"{HUB}/") for sent in watched.sent)
    # Written again with the address they were bound to.
    assert stored_blob(pan)["origin"] == HUB


async def test_credentials_kept_without_any_address_are_not_sent(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    pan.vault.write("default", json.dumps({"token": token}))
    pan.env["PAN_URL"] = HUB
    watched = recording(pan)
    ran = await pan("status")
    assert ran.code == 3 and "pan login" in ran.err
    assert watched.sent == []


@pytest.mark.parametrize("how", ["oauth", "token"])
async def test_signing_in_keeps_the_address_with_the_credentials_first(
    hub: Hub, pan: Pan, browser: Browser, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await signed_in(hub, pan, how)
    assert stored_blob(pan)["origin"] == HUB
    # Signing in elsewhere is cut short after the credentials are kept and before the address
    # is: the new credentials are then refused at the old address, never sent there.
    set_address(pan, "https://old.example.test")

    from pan.profiles import Profiles

    def stopped(self: Profiles, profile: str, url: str) -> None:
        raise PanError("stopped", 5)

    monkeypatch.setattr(Profiles, "set_url", stopped)
    # A code of the next step, since the first sign-in spent this one.
    hub.clock.advance(30_000)
    assert (await pan("login", HUB) if how == "oauth" else await token_login(hub, pan)).code == 5
    monkeypatch.undo()
    watched = recording(pan)
    assert (await pan("status")).code == 3
    assert watched.sent == []


async def test_pan_mcp_renews_its_access_in_the_middle_of_a_session(
    hub: Hub, pan: Pan, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .test_stdio import through_pan

    assert (await pan("login", HUB)).code == 0
    before = kept(pan)
    async with through_pan(pan) as local:
        assert not (await local.call_tool("overview", {})).is_error
        assert await audited(hub.engine, "oauth/refresh") == []
        # Two hours on, by pan's clock: the access token it started with is due.
        later = oauth.now_ms() + 2 * 3_600_000
        monkeypatch.setattr(oauth, "now_ms", lambda: later)
        assert not (await local.call_tool("overview", {})).is_error
    assert await audited(hub.engine, "oauth/refresh") == [("ok", None)]
    assert kept(pan).token != before.token


async def test_a_grant_pan_cannot_use_is_ended_not_left_in_force(
    hub: Hub, pan: Pan, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pan import hub as pan_hub

    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.99.0")
    ran = await pan("login", HUB)
    assert ran.code == 1 and "upgrade" in ran.err
    assert pan.vault.read("default") is None
    (grant,) = await oauth_grants(hub.engine)
    assert grant.revoked_ms is not None


async def test_signing_in_again_ends_the_grant_it_replaces(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    assert (await pan("login", HUB)).code == 0
    hub.clock.advance(30_000)
    ran = await pan("login", HUB)
    assert ran.code == 0 and ran.err.count("Open this address") == 1
    first, second = sorted(await oauth_grants(hub.engine), key=lambda g: g.id)
    assert first.revoked_ms is not None and second.revoked_ms is None


class LosingAnswer(httpx2.AsyncBaseTransport):
    """Delivers the first exchange to the hub, then loses the hub's answer on the way back."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.exchanges = 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self.inner.handle_async_request(request)
        if request.url.path == "/oauth/token":
            self.exchanges += 1
            if self.exchanges == 1:
                raise httpx2.ReadError("the answer was lost")
        return response


async def test_a_lost_answer_to_the_exchange_leaves_no_grant_in_force(
    hub: Hub, pan: Pan, browser: Browser
) -> None:
    losing = LosingAnswer(pan.transport)
    pan.transport = losing
    ran = await pan("login", HUB)
    assert ran.code == 3 and "pan login" in ran.err
    # The code presented once more, as a replay, ends the grant its lost answer carried.
    assert losing.exchanges == 2
    (grant,) = await oauth_grants(hub.engine)
    assert grant.revoked_ms is not None
    assert pan.vault.read("default") is None


async def test_the_browser_sign_in_needs_https_or_this_machine(pan: Pan) -> None:
    opened: list[str] = []

    async def browse(address: str) -> None:
        opened.append(address)

    pan.browse = browse
    pan.transport = documents(FITTING, RESOURCE)
    ran = await pan("login", "http://hub.example.test:7266")
    assert ran.code == 2 and "https" in ran.err
    assert opened == []


def test_a_wait_for_the_lock_outlasts_a_renewal() -> None:
    from pan import profiles

    worst = sum(
        value or 0
        for value in (
            oauth.RENEWAL_TIMEOUT.connect,
            oauth.RENEWAL_TIMEOUT.write,
            oauth.RENEWAL_TIMEOUT.read,
            oauth.RENEWAL_TIMEOUT.pool,
        )
    )
    assert worst < profiles.LOCK_WAIT_S


async def test_a_session_whose_profile_moves_to_another_hub_sends_neither_hub_the_others_token(
    hub: Hub, pan: Pan, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await pan("login", HUB)).code == 0
    ours = kept(pan)
    sent: list[tuple[str, str]] = []
    inner = pan.transport

    class Watching(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            sent.append((str(request.url.host), request.headers.get("authorization", "")))
            return await inner.handle_async_request(request)

    pan.transport = Watching()
    later = oauth.now_ms() + 2 * 3_600_000
    theirs = Credentials(
        "pna_" + "t" * 43,
        "pnr_" + "t" * 43,
        expires_ms=later + 3_600_000,
        origin="https://other.example.test",
    )
    ran: list[Any] = []
    async with create_client_server_memory_streams() as (client_side, pan_side):

        @asynccontextmanager
        async def stdio() -> AsyncIterator[Any]:
            yield pan_side

        @asynccontextmanager
        async def pipe() -> AsyncIterator[Any]:
            yield client_side

        pan.stdio = stdio
        with anyio.fail_after(30):
            async with anyio.create_task_group() as tasks:

                async def serve() -> None:
                    ran.append(await pan("mcp"))

                tasks.start_soon(serve)
                with contextlib.suppress(Exception):
                    async with Client(pipe(), mode="legacy", cache=None) as local:
                        assert not (await local.call_tool("overview", {})).is_error
                        # Another pan signs the same profile in to another hub meanwhile, and
                        # this one's access comes due.
                        pan.vault.write("default", theirs.dumps())
                        set_address(pan, "https://other.example.test")
                        monkeypatch.setattr(oauth, "now_ms", lambda: later)
                        await local.call_tool("overview", {})
                await client_side[1].aclose()
    # pan mcp ended, in its own words, rather than present the other hub's token here.
    ((code, err),) = [(r.code, r.err) for r in ran]
    assert code == 3 and MOVED in err
    for host, header in sent:
        if host == "hub.example.test":
            assert theirs.token not in header and str(theirs.refresh_token) not in header
        else:
            assert ours.token not in header
    assert all(host == "hub.example.test" for host, _ in sent)
