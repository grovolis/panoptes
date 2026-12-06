"""Signing pan in to a hub with an owner-made token, and out again."""

from pathlib import Path

import httpx2
import pytest
import sqlalchemy as sa

from pan.main import Io
from panoptes.auth.grants import Scope
from panoptes.db.schema import grants, mcp_audit

from .conftest import URL, Hub, Pan


class Unreachable(httpx2.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")


async def test_login_reads_the_token_from_standard_input(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    ran = await pan("login", URL, "--token", stdin=token + "\n")
    assert ran.code == 0, ran.err
    assert token not in ran.out + ran.err
    assert pan.vault.read("default") is not None
    assert (await pan("status")).code == 0


async def test_login_refuses_a_token_given_as_an_argument(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    for argv in (["login", "--token", token], ["login", URL, f"--token={token}"]):
        ran = await pan(*argv)
        assert ran.code == 2
        # Never repeated, so that it lands in no log of the terminal either.
        assert token not in ran.out + ran.err
    assert pan.vault.read("default") is None


async def test_login_without_a_token_on_standard_input_is_a_usage_error(pan: Pan) -> None:
    assert (await pan("login", URL, "--token", stdin="")).code == 2
    assert (await pan("login", URL, "--token", stdin="pno_a pno_b\n")).code == 2


async def test_login_needs_an_address_the_first_time(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    ran = await pan("login", "--token", stdin=token)
    assert ran.code == 2
    assert "address" in ran.err


async def test_login_checks_the_token_before_keeping_it(pan: Pan) -> None:
    ran = await pan("login", URL, "--token", stdin="pno_" + "x" * 43)
    assert ran.code == 3
    assert pan.vault.read("default") is None


async def test_login_refuses_an_address_that_is_not_a_plain_url(pan: Pan) -> None:
    for url in ("ftp://hub.example.test", "http://user:pw@hub.example.test", "hub.example.test"):
        ran = await pan("login", url, "--token", stdin="pno_" + "x" * 43)
        assert ran.code == 2, url


async def test_profiles_keep_several_hubs_apart(hub: Hub, pan: Pan) -> None:
    home, work = await hub.token(Scope.READ), await hub.token(Scope.READ, Scope.ACT)
    await pan.signed_in(home)
    await pan.signed_in(work, "--profile", "work")
    assert pan.vault.read("default") != pan.vault.read("work")
    pan.env["PAN_PROFILE"] = "work"
    tools = (await pan("tools")).out
    assert "run_pass" in tools
    assert "run_pass" not in (await pan("--profile", "default", "tools")).out


async def test_pan_token_in_the_environment_stands_in_for_a_login(hub: Hub, pan: Pan) -> None:
    pan.env.update({"PAN_TOKEN": await hub.token(Scope.READ), "PAN_URL": URL})
    assert (await pan("status")).code == 0


async def test_without_credentials_pan_says_to_sign_in(pan: Pan) -> None:
    ran = await pan("status")
    assert ran.code == 3
    assert "pan login" in ran.err


async def test_logout_revokes_the_token_then_forgets_it(hub: Hub, pan: Pan) -> None:
    token = await hub.token(Scope.READ)
    await pan.signed_in(token)
    ran = await pan("logout")
    assert ran.code == 0, ran.err
    assert pan.vault.read("default") is None
    async with hub.engine.connect() as conn:
        assert (await conn.execute(sa.select(grants.c.revoked_ms))).scalar_one() is not None
        tools = (await conn.execute(sa.select(mcp_audit.c.tool))).scalars().all()
    assert tools[-1] == "revoke"
    # The hub refuses it from now on.
    pan.env.update({"PAN_TOKEN": token, "PAN_URL": URL})
    assert (await pan("status")).code == 3


async def test_logout_forgets_with_a_warning_when_the_hub_cannot_revoke(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    pan.transport = Unreachable()
    ran = await pan("logout")
    assert ran.code == 0
    assert "Access page" in ran.err
    assert pan.vault.read("default") is None


async def test_logout_of_a_token_the_hub_has_ended_just_forgets_it(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    async with hub.engine.begin() as conn:
        await conn.execute(grants.update().values(revoked_ms=hub.clock.now_ms))
    ran = await pan("logout")
    assert ran.code == 0
    assert "Access page" not in ran.err
    assert pan.vault.read("default") is None


async def test_logout_with_nothing_kept_says_so(pan: Pan) -> None:
    ran = await pan("logout")
    assert ran.code == 1
    assert "nothing" in ran.err.lower()


async def test_login_on_a_terminal_asks_without_echoing(
    hub: Hub, pan: Pan, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = await hub.token(Scope.READ)
    asked: list[str] = []

    def getpass(prompt: str, stream: object = None) -> str:
        asked.append(prompt)
        return token

    monkeypatch.setattr("getpass.getpass", getpass)
    ran = await pan("login", URL, "--token", tty=True)
    assert ran.code == 0, ran.err
    assert asked == ["Token: "]


async def test_login_without_token_at_a_hub_offering_no_oauth_says_to_use_one(pan: Pan) -> None:
    ran = await pan("login", URL)
    assert ran.code == 1
    assert "--token" in ran.err


async def test_pan_token_without_an_address_is_a_usage_error(hub: Hub, pan: Pan) -> None:
    pan.env["PAN_TOKEN"] = await hub.token(Scope.READ)
    ran = await pan("status")
    assert ran.code == 2
    assert "PAN_URL" in ran.err


async def test_version_and_help_print_and_exit(pan: Pan) -> None:
    version = await pan("--version")
    assert version.code == 0 and version.out.startswith("pan 0.")
    helped = await pan("--help")
    assert helped.code == 0 and "status" in helped.out
    assert "\x1b" not in helped.out


def test_pan_reads_its_configuration_from_the_users_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert Io.of_process().config_dir == tmp_path / "pan"


async def test_logout_warns_when_the_hub_says_401_without_ending_the_token(
    hub: Hub, pan: Pan
) -> None:
    await pan.signed_in(await hub.token(Scope.READ))

    class NoTokenSeen(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(401, headers={"www-authenticate": "Bearer"})

    pan.transport = NoTokenSeen()
    ran = await pan("logout")
    assert ran.code == 0
    assert "Access page" in ran.err


async def test_signing_in_again_revokes_the_token_it_replaces(hub: Hub, pan: Pan) -> None:
    first, second = await hub.token(Scope.READ), await hub.token(Scope.READ)
    await pan.signed_in(first)
    await pan.signed_in(second)
    async with hub.engine.connect() as conn:
        ended = (
            (await conn.execute(sa.select(grants.c.revoked_ms).order_by(grants.c.id)))
            .scalars()
            .all()
        )
    assert [value is not None for value in ended] == [True, False]
    # The same token again replaces nothing.
    await pan.signed_in(second)
    pan.env.update({"PAN_TOKEN": second, "PAN_URL": URL})
    assert (await pan("status")).code == 0
