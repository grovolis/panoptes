"""Getting back in when the password or the authenticator is lost.

Whoever can run a command inside the container already holds the database, so these ask for no
proof of who they are. Each writes in one transaction, ends every session and every grant for
programs, and clears every lockout: whoever was signed in under the old credentials, or was given a
token by whoever was, must not stay so, and the owner must not wait out a lockout they brought on
while trying to remember.

Resetting the authenticator also deletes every passkey, which is a second factor too; resetting
the password leaves them. It is also the way back after the secret key is lost or changed, so it
runs without the key check: it reads only the user name, makes the check the current key's, and
deletes the secrets that no longer open.
"""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.auth.codes import code_hash, new_recovery_codes
from panoptes.auth.passwords import check_password, hash_password
from panoptes.auth.totp import verify_code
from panoptes.crypto import SecretBox, key_matches, reset_key_check
from panoptes.errors import StartupError
from panoptes.store.auth import (
    clear_failures,
    delete_sessions,
    get_username,
    replace_recovery_codes,
    set_password,
    set_second_factor,
)
from panoptes.store.grants import revoke_all, revoking
from panoptes.store.passkeys import delete_passkeys
from panoptes.store.secrets import delete_all_secrets

NO_ACCOUNT = "There is no account yet. Open Panoptes in a browser to set it up."


class WrongCode(StartupError):
    """The authenticator's code did not match the new secret."""


async def owner_name(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        found = await get_username(conn)
    if found is None:
        raise StartupError(NO_ACCOUNT)
    return found


async def reset_password(
    engine: AsyncEngine, password: str, *, now_ms: int, data_dir: Path
) -> None:
    username = await owner_name(engine)
    problem = check_password(password, username=username)
    if problem is not None:
        raise StartupError(problem)
    # Hashed before the write begins, so that the database is not held for the hash's 100 ms.
    password_hash = await hash_password(password)
    async with revoking(engine, data_dir) as (conn, rotation):
        await set_password(conn, password_hash, now_ms)
        await delete_sessions(conn)
        await revoke_all(conn, now_ms, rotation=rotation)
        await clear_failures(conn)


async def reset_second_factor(
    engine: AsyncEngine, box: SecretBox, secret: str, code: str, *, now_ms: int, data_dir: Path
) -> list[str]:
    """Replace the authenticator once a code from it proves it was set up, and return the new
    recovery codes."""
    await owner_name(engine)
    # No last step: the secret is new, so no code of its has been used. The step that proves it
    # is stored, so that the same code cannot sign in a moment later.
    step = verify_code(secret, code, now_ms=now_ms, last_step=None)
    if step is None:
        raise WrongCode("That code is not right.")
    codes = new_recovery_codes()
    async with revoking(engine, data_dir) as (conn, rotation):
        if await key_matches(conn, box) is False:
            # Every secret was sealed under the key that is gone, so none of them opens any more,
            # and each is entered again.
            await delete_all_secrets(conn)
        await reset_key_check(conn, box)
        await set_second_factor(conn, box, secret, step)
        await replace_recovery_codes(conn, [code_hash(c) for c in codes], now_ms)
        # The owner who lost the authenticator may have lost the device that holds a passkey too.
        await delete_passkeys(conn)
        await delete_sessions(conn)
        await revoke_all(conn, now_ms, rotation=rotation)
        await clear_failures(conn)
    return codes
