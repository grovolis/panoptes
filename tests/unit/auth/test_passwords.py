import asyncio
import importlib.util
import threading
import time
from importlib import resources

import argon2
import pytest

from panoptes.auth import passwords
from panoptes.auth.passwords import (
    check_password,
    hash_password,
    needs_rehash,
    verify_password,
)


def fullwidth(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) for c in text)


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("short-pass1", "Use at least 12 characters."),
        ("x" * 257, "Use at most 256 characters."),
        ("PasswordPassword", "That password is on a list of common passwords. Choose another."),
        ("password1234", "That password is on a list of common passwords. Choose another."),
        ("my-name-is-owner-ok", "The password must not contain the user name."),
        ("my-name-is-OWNER-ok", "The password must not contain the user name."),
    ],
)
def test_check_password_refuses(password: str, reason: str) -> None:
    assert check_password(password, username="Owner") == reason


def test_check_password_accepts_a_long_unusual_one() -> None:
    assert check_password("correct horse battery staple 7", username="owner") is None


def test_the_user_name_is_compared_after_nfkc() -> None:
    assert (
        check_password("my-name-is-owner-ok", username=fullwidth("owner"))
        == "The password must not contain the user name."
    )
    assert (
        check_password("my-name-is-" + fullwidth("owner") + "-ok", username="owner")
        == "The password must not contain the user name."
    )


def test_a_short_user_name_is_not_held_against_the_password() -> None:
    assert check_password("my-name-is-ow-ok", username="ow") is None


def test_length_counts_characters_after_nfkc() -> None:
    # Six ligatures are twelve characters once normalised, and only six before.
    assert check_password("\ufb01" * 6, username="u") is None
    assert check_password("\ufb01" * 5, username="u") == "Use at least 12 characters."


def test_the_common_list_is_matched_after_nfkc() -> None:
    assert (
        check_password(fullwidth("passwordpassword"), username="u")
        == "That password is on a list of common passwords. Choose another."
    )


def test_common_list_is_bundled_and_long_enough() -> None:
    common = passwords._common()
    assert len(common) > 10_000
    assert all(len(p) >= 12 for p in common)
    assert passwords._common() is common


async def test_hash_is_argon2id_and_verifies() -> None:
    hashed = await hash_password("correct horse battery staple 7")
    assert hashed.startswith("$argon2id$")
    assert await verify_password(hashed, "correct horse battery staple 7")
    assert not await verify_password(hashed, "wrong horse battery staple 7")


async def test_verify_against_no_account_is_false_and_still_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real = passwords.HASHER

    class Spy:
        def verify(self, stored: str, password: str) -> bool:
            calls.append(stored)
            return real.verify(stored, password)

        def hash(self, password: str) -> str:
            return real.hash(password)

    monkeypatch.setattr(passwords, "HASHER", Spy())
    assert not await verify_password(None, "anything at all 1")
    assert len(calls) == 1
    assert calls[0].startswith("$argon2id$")


async def test_a_stored_value_that_is_not_a_hash_is_a_failure_not_an_error() -> None:
    assert not await verify_password("not a hash", "anything at all 1")


def test_production_parameters_are_rfc_9106_low_memory() -> None:
    hasher = argon2.PasswordHasher()
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism, hasher.type) == (
        3,
        65536,
        4,
        argon2.Type.ID,
    )


def test_the_modules_own_hasher_has_the_production_parameters() -> None:
    # The autouse fixture hides the real default, so read it from a fresh copy of the module.
    spec = importlib.util.spec_from_file_location("fresh_passwords", passwords.__file__)
    assert spec is not None
    assert spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    hasher = fresh.HASHER
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism, hasher.type) == (
        3,
        65536,
        4,
        argon2.Type.ID,
    )


async def test_a_password_longer_than_the_maximum_is_never_a_match() -> None:
    hashed = await hash_password("x" * 256)
    assert await verify_password(hashed, "x" * 256)
    assert not await verify_password(hashed, "x" * 257)
    assert not await verify_password(None, "x" * 100_000)


async def test_the_reference_hash_for_no_account_is_made_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[int] = []
    real = passwords.HASHER

    class Spy:
        def hash(self, password: str) -> str:
            threads.append(threading.get_ident())
            return real.hash(password)

        def verify(self, stored: str, password: str) -> bool:
            threads.append(threading.get_ident())
            return real.verify(stored, password)

    monkeypatch.setattr(passwords, "HASHER", Spy())
    assert not await verify_password(None, "anything at all 1")
    assert not await verify_password(None, "anything at all 1")
    assert len(threads) == 3
    assert threading.get_ident() not in threads


async def test_nfkc_forms_verify_alike() -> None:
    hashed = await hash_password("ﬁle-cabinet-key-9")
    assert await verify_password(hashed, "file-cabinet-key-9")


async def test_a_hash_made_with_weaker_parameters_needs_a_rehash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = await hash_password("correct horse battery staple 7")
    assert not needs_rehash(stored)
    monkeypatch.setattr(
        passwords, "HASHER", argon2.PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
    )
    assert needs_rehash(stored)


async def test_at_most_two_hashes_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    running = 0
    peak = 0

    class Slow:
        def hash(self, password: str) -> str:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1
            return "hashed"

    monkeypatch.setattr(passwords, "HASHER", Slow())
    results = await asyncio.gather(
        *(hash_password("correct horse battery staple 7") for _ in range(5))
    )
    assert results == ["hashed"] * 5
    assert peak == 2


async def test_a_cancelled_caller_does_not_free_its_slot_while_the_hash_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = threading.Lock()
    running = 0
    peak = 0

    class Slow:
        def hash(self, password: str) -> str:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.15)
            with lock:
                running -= 1
            return "hashed"

    monkeypatch.setattr(passwords, "HASHER", Slow())
    tasks = [asyncio.create_task(hash_password("correct horse battery staple 7")) for _ in range(4)]
    await asyncio.sleep(0.05)
    assert running == 2
    tasks[0].cancel()
    tasks[1].cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[2:] == ["hashed", "hashed"]
    assert peak == 2


def test_the_common_password_list_ships_with_its_licence() -> None:
    # SecLists is MIT licensed, and its notice has to travel with every copy of the list.
    notice = resources.files("panoptes.auth").joinpath("common-passwords-LICENSE.txt")
    text = notice.read_text("utf-8")
    assert "Copyright (c) 2018 Daniel Miessler" in text
    assert "The above copyright notice and this permission notice shall be included" in text
