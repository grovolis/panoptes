import asyncio
import base64
import io
from pathlib import Path

import pyotp
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import SECRET_KEY, Clock, Owner
from panoptes.auth.passwords import verify_password
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.crypto import SecretBox, check_key, derive_key
from panoptes.store.auth import create_session, get_account, get_session, recovery_codes_left
from panoptes.store.secrets import has_secret, put_secret

NEW_PASSWORD = "another synthetic passphrase"  # noqa: S105  (made up for the tests)
# Built rather than written out, so that no committed line looks like a secret to a scanner.
NEW_SECRET = base64.b32encode(bytes(range(20, 40))).decode()
CHANGED_SAYS = (
    "Password changed. Every session has been signed out and every grant for programs ended.\n"
)
NO_ACCOUNT = "panoptes: error: There is no account yet. Open Panoptes in a browser to set it up.\n"
NO_TERMINAL = (
    "panoptes: error: Run this in a terminal: docker compose exec -it panoptes panoptes reset-2fa\n"
)


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def cli_env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(settings.data_dir))
    # Never the Docker of the machine running the tests.
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.setenv("PANOPTES_SECRET_KEY", SECRET_KEY)
    monkeypatch.setattr("panoptes.auth.totp.new_secret", lambda: NEW_SECRET)
    return settings.data_dir


async def cli(*args: str) -> int:
    # In a thread of its own, since each command runs its own event loop.
    return await asyncio.to_thread(main, list(args))


def type_passwords(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    prompts: list[str] = []
    remaining = list(answers)

    def getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return remaining.pop(0)

    monkeypatch.setattr("getpass.getpass", getpass)
    return prompts


def type_codes(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    prompts: list[str] = []
    remaining = list(answers)

    def ask(prompt: str = "") -> str:
        prompts.append(prompt)
        return remaining.pop(0)

    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr("sys.stdin", Terminal())
    return prompts


async def stored_hash(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        stored = await get_account(conn, SecretBox(derive_key(SECRET_KEY)))
    assert stored is not None
    return stored.password_hash


async def test_reset_password_from_stdin(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with engine.begin() as conn:
        await create_session(conn, "one", "csrf", 1_900_000_000_000)
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))
    assert await cli("reset-password", "--stdin") == 0
    out, err = capsys.readouterr()
    assert out == CHANGED_SAYS and err == ""
    assert await verify_password(await stored_hash(engine), NEW_PASSWORD)
    async with engine.connect() as conn:
        assert await get_session(conn, "one", 1_900_000_000_000) is None


async def test_reset_password_from_stdin_keeps_everything_but_the_newline(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    padded = f" {NEW_PASSWORD} "
    monkeypatch.setattr("sys.stdin", io.StringIO(padded + "\n"))
    assert await cli("reset-password", "--stdin") == 0
    assert await verify_password(await stored_hash(engine), padded)


async def test_reset_password_asks_twice(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prompts = type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)
    assert await cli("reset-password") == 0
    assert prompts == ["New password: ", "Again: "]
    out, err = capsys.readouterr()
    assert out == CHANGED_SAYS and err == ""
    assert NEW_PASSWORD not in out
    assert await verify_password(await stored_hash(engine), NEW_PASSWORD)


async def test_reset_password_mismatch(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = await stored_hash(engine)
    type_passwords(monkeypatch, NEW_PASSWORD, NEW_PASSWORD + "!")
    assert await cli("reset-password") == 1
    assert capsys.readouterr().err == "panoptes: error: The two passwords differ.\n"
    assert await stored_hash(engine) == before


@pytest.mark.parametrize(("ending", "answered"), [(EOFError, 0), (KeyboardInterrupt, 1)])
async def test_reset_password_stops_when_the_input_ends(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ending: type[BaseException],
    answered: int,
) -> None:
    before = await stored_hash(engine)
    remaining = [NEW_PASSWORD] * answered

    def getpass(prompt: str = "") -> str:
        if not remaining:
            raise ending
        return remaining.pop(0)

    monkeypatch.setattr("getpass.getpass", getpass)
    assert await cli("reset-password") == 1
    assert capsys.readouterr().err == (
        "panoptes: error: No password was entered. Nothing has been changed.\n"
    )
    assert await stored_hash(engine) == before


async def test_reset_password_says_what_the_policy_refuses(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = await stored_hash(engine)
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert await cli("reset-password", "--stdin") == 1
    assert capsys.readouterr().err == "panoptes: error: Use at least 12 characters.\n"
    assert await stored_hash(engine) == before


@pytest.mark.parametrize("command", [["reset-password", "--stdin"], ["reset-password"]])
def test_reset_password_without_an_account(
    command: list[str],
    cli_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Before anyone is asked for a password they would type for nothing.
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))
    type_passwords(monkeypatch)
    assert main(command) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == NO_ACCOUNT


def test_reset_2fa_without_a_terminal_says_how(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["reset-2fa"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == NO_TERMINAL
    # It never got as far as the database.
    assert not (cli_env / "panoptes.db").exists()


def test_reset_2fa_without_an_account(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    type_codes(monkeypatch)
    assert main(["reset-2fa"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == NO_ACCOUNT


async def test_reset_2fa_shows_the_secret_once_and_the_codes_after_a_right_code(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrong = f"{(int(pyotp.TOTP(NEW_SECRET).now()) + 1) % 1_000_000:06d}"
    prompts = type_codes(monkeypatch, wrong, pyotp.TOTP(NEW_SECRET).now())
    assert await cli("reset-2fa") == 0
    out, err = capsys.readouterr()
    assert err == "That code is not right.\n"
    assert prompts == ["Code from your authenticator: "] * 2
    # Shown once, by itself and inside the URI, however many wrong codes came first.
    assert out.count(f"Secret: {NEW_SECRET}") == 1 and out.count("otpauth://") == 1
    assert out.count(NEW_SECRET) == 2
    assert f"otpauth://totp/Panoptes:{account.username}?secret={NEW_SECRET}" in out
    assert any(block in out for block in "▀▄█")
    assert (
        "Authenticator replaced. Every passkey has been removed, every session signed out and "
        "every grant for programs ended.\n\n"
        "These are your new recovery codes. Keep them somewhere safe; each works once.\n\n"
    ) in out
    async with engine.connect() as conn:
        stored = await get_account(conn, box)
        assert await recovery_codes_left(conn) == 10
    assert stored is not None and stored.totp_secret == NEW_SECRET
    shown = out.split("each works once.")[1].split()
    assert len(shown) == 10 and not set(shown) & set(account.recovery_codes)


async def test_reset_2fa_gives_up_after_three_wrong_codes(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with engine.connect() as conn:
        before = await get_account(conn, box)
    wrong = f"{(int(pyotp.TOTP(NEW_SECRET).now()) + 1) % 1_000_000:06d}"
    prompts = type_codes(monkeypatch, wrong, wrong, wrong, wrong)
    assert await cli("reset-2fa") == 1
    out, err = capsys.readouterr()
    assert len(prompts) == 3
    assert err.count("That code is not right.") == 3
    assert err.rstrip().endswith("Nothing has been changed.")
    assert "recovery codes" not in out
    async with engine.connect() as conn:
        assert await get_account(conn, box) == before


async def test_reset_2fa_stops_when_the_input_ends(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with engine.connect() as conn:
        before = await get_account(conn, box)

    def end(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", end)
    monkeypatch.setattr("sys.stdin", Terminal())
    assert await cli("reset-2fa") == 1
    assert capsys.readouterr().err.rstrip().endswith("Nothing has been changed.")
    async with engine.connect() as conn:
        assert await get_account(conn, box) == before


OTHER_KEY = "another synthetic secret key, as if it were changed"
KEY_CHANGED = "PANOPTES_SECRET_KEY"


@pytest.mark.parametrize("command", [["reset-password", "--stdin"], ["run-once"], ["hub"]])
async def test_every_other_command_refuses_a_changed_key(
    command: list[str],
    cli_env: Path,
    account: Owner,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    served: list[object] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: served.append(app))
    monkeypatch.setattr("panoptes.commands.check_port_free", lambda host, port: None)
    monkeypatch.setenv("PANOPTES_SECRET_KEY", OTHER_KEY)
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))
    assert await cli(*command) == 1
    out, err = capsys.readouterr()
    assert out == "" and served == []
    assert err.startswith("panoptes: error: ") and err.count("\n") == 1
    assert KEY_CHANGED in err and "panoptes reset-2fa" in err
    assert OTHER_KEY not in err and SECRET_KEY not in err


async def test_reset_2fa_after_a_key_change_reseals_and_clears_every_unreadable_secret(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "provider_key.anthropic", "a synthetic provider key", 1)
        await put_secret(conn, box, "provider_key.openai", "another synthetic key", 1)
        await put_secret(conn, box, "notify.url", "a synthetic notification address", 1)
    monkeypatch.setenv("PANOPTES_SECRET_KEY", OTHER_KEY)
    type_codes(monkeypatch, pyotp.TOTP(NEW_SECRET).now())
    assert await cli("reset-2fa") == 0
    assert "These are your new recovery codes." in capsys.readouterr().out
    changed = SecretBox(derive_key(OTHER_KEY))
    async with engine.begin() as conn:
        await check_key(conn, changed)
        stored = await get_account(conn, changed)
        assert not await has_secret(conn, "provider_key.anthropic")
        assert not await has_secret(conn, "provider_key.openai")
        assert not await has_secret(conn, "notify.url")
    assert stored is not None and stored.totp_secret == NEW_SECRET
    # The other commands run again under the new key.
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))
    assert await cli("reset-password", "--stdin") == 0


async def test_reset_2fa_with_a_wrong_code_after_a_key_change_changes_nothing(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "provider_key.anthropic", "a synthetic provider key", 1)
    monkeypatch.setenv("PANOPTES_SECRET_KEY", OTHER_KEY)
    wrong = f"{(int(pyotp.TOTP(NEW_SECRET).now()) + 1) % 1_000_000:06d}"
    type_codes(monkeypatch, wrong, wrong, wrong)
    assert await cli("reset-2fa") == 1
    async with engine.begin() as conn:
        await check_key(conn, box)
        assert await has_secret(conn, "provider_key.anthropic")
        stored = await get_account(conn, box)
    assert stored is not None and stored.totp_secret == account.secret


async def test_reset_2fa_under_the_same_key_keeps_the_secrets(
    cli_env: Path,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "provider_key.anthropic", "a synthetic provider key", 1)
        await put_secret(conn, box, "notify.url", "a synthetic notification address", 1)
    type_codes(monkeypatch, pyotp.TOTP(NEW_SECRET).now())
    assert await cli("reset-2fa") == 0
    async with engine.begin() as conn:
        await check_key(conn, box)
        assert await has_secret(conn, "provider_key.anthropic")
        assert await has_secret(conn, "notify.url")
