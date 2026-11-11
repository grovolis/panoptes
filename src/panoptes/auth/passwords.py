import asyncio
import unicodedata
import weakref
from functools import cache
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
    if len(username) >= 3 and username.casefold() in normalised.casefold():
        return "The password must not contain the user name."
    return None


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _semaphores.get(loop)
    if semaphore is None:
        semaphore = _semaphores[loop] = asyncio.Semaphore(_CONCURRENT_HASHES)
    return semaphore


async def hash_password(password: str) -> str:
    async with _semaphore():
        return await asyncio.to_thread(HASHER.hash, _normalise(password))


@cache
def _dummy_hash(hasher: PasswordHasher) -> str:
    # Per hasher, so that the reference costs what a real hash does if the parameters change.
    return hasher.hash("a password nobody has chosen")


async def verify_password(stored: str | None, password: str) -> bool:
    # With no account, verify against a hash anyway, so that the time taken does not say whether
    # the user name exists.
    reference = stored if stored is not None else _dummy_hash(HASHER)
    async with _semaphore():
        try:
            matched = await asyncio.to_thread(HASHER.verify, reference, _normalise(password))
        except VerificationError, InvalidHashError:
            return False
    return matched and stored is not None


def needs_rehash(stored: str) -> bool:
    return HASHER.check_needs_rehash(stored)
