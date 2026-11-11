import asyncio
import unicodedata
import weakref
from collections.abc import Callable
from functools import cache, partial
from importlib import resources

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_LENGTH = 12
MAX_LENGTH = 256

# A module attribute, so that tests can swap in a hasher that costs nothing.
HASHER = PasswordHasher()

# Each hash holds 64 MiB while it runs, so a burst of sign-ins must queue rather than exhaust the
# memory of a small host.
_CONCURRENT_HASHES = 2
_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


@cache
def _common() -> frozenset[str]:
    text = resources.files("panoptes.auth").joinpath("common-passwords.txt").read_text("utf-8")
    return frozenset(text.splitlines())


def _normalise(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def check_password(password: str, *, username: str) -> str | None:
    normalised = _normalise(password)
    if len(normalised) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(normalised) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    if normalised.lower() in _common():
        return "That password is on a list of common passwords. Choose another."
    name = _normalise(username)
    if len(name) >= 3 and name.casefold() in normalised.casefold():
        return "The password must not contain the user name."
    return None


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _semaphores.get(loop)
    if semaphore is None:
        semaphore = _semaphores[loop] = asyncio.Semaphore(_CONCURRENT_HASHES)
    return semaphore


def _finish(semaphore: asyncio.Semaphore, work: asyncio.Future[object]) -> None:
    semaphore.release()
    # A caller that was cancelled is no longer waiting to see how its hash ended.
    if not work.cancelled():
        work.exception()


async def _in_thread[T](function: Callable[..., T], *args: object) -> T:
    # The slot is held until the thread has finished, not until the caller stops waiting: a
    # cancelled request must not let a third hash start while two still hold 64 MiB each.
    semaphore = _semaphore()
    await semaphore.acquire()
    work = asyncio.ensure_future(asyncio.to_thread(function, *args))
    work.add_done_callback(partial(_finish, semaphore))
    return await asyncio.shield(work)


async def hash_password(password: str) -> str:
    return await _in_thread(HASHER.hash, _normalise(password))


# The reference hash for an unknown user, for the one hasher in use. It is made through the same
# worker threads and slots as any other hash, and replaced if the hasher is.
_dummy: list[tuple[object, str]] = []


async def _dummy_hash() -> str:
    hasher = HASHER
    if _dummy and _dummy[0][0] is hasher:
        return _dummy[0][1]
    reference: str = await _in_thread(hasher.hash, "a password nobody has chosen")
    _dummy[:] = [(hasher, reference)]
    return reference


async def verify_password(stored: str | None, password: str) -> bool:
    # What check_password would refuse is no one's password; this also keeps a huge request body
    # from being normalised and hashed. The bound before normalising allows for characters that
    # normalise to fewer.
    if len(password) > MAX_LENGTH * 4:
        return False
    normalised = _normalise(password)
    if len(normalised) > MAX_LENGTH:
        return False
    # With no account, verify against a hash anyway, so that the time taken does not say whether
    # the user name exists.
    reference = stored if stored is not None else await _dummy_hash()
    try:
        matched = await _in_thread(HASHER.verify, reference, normalised)
    except VerificationError, InvalidHashError:
        return False
    return matched and stored is not None


def needs_rehash(stored: str) -> bool:
    return HASHER.check_needs_rehash(stored)
