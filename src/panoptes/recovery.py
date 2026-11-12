"""Getting back in when the password or the authenticator is lost.

Whoever can run a command inside the container already holds the database, so these ask for no
proof of who they are. Each writes in one transaction, ends every session and clears every lockout:
whoever was signed in under the old credentials must not stay so, and the owner must not wait out
a lockout they brought on while trying to remember.

Resetting the authenticator is also the way back after the secret key is lost or changed, so it
runs without the key check: it reads only the user name, makes the check the current key's, and
deletes the provider keys that no longer open.
"""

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
from panoptes.store.secrets import delete_secrets_like

# Sealed under a key that is gone when the check does not open, so they go and are entered again.
PROVIDER_KEYS = "provider_key."
NO_ACCOUNT = "There is no account yet. Open Panoptes in a browser to set it up."


class WrongCode(StartupError):
    """The authenticator's code did not match the new secret."""


async def owner_name(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        found = await get_username(conn)
    if found is None:
        raise StartupError(NO_ACCOUNT)
    return found


async def reset_password(engine: AsyncEngine, password: str, *, now_ms: int) -> None:
    username = await owner_name(engine)
    problem = check_password(password, username=username)
    if problem is not None:
        raise StartupError(problem)
    # Hashed before the write begins, so that the database is not held for the hash's 100 ms.
    password_hash = await hash_password(password)
    async with engine.begin() as conn:
        await set_password(conn, password_hash, now_ms)
        await delete_sessions(conn)
        await clear_failures(conn)


async def reset_second_factor(
    engine: AsyncEngine, box: SecretBox, secret: str, code: str, *, now_ms: int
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
    async with engine.begin() as conn:
        if await key_matches(conn, box) is False:
            await delete_secrets_like(conn, PROVIDER_KEYS)
        await reset_key_check(conn, box)
        await set_second_factor(conn, box, secret, step)
        await replace_recovery_codes(conn, [code_hash(c) for c in codes], now_ms)
        await delete_sessions(conn)
        await clear_failures(conn)
    return codes
