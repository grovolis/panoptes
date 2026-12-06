import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.config import Settings
from panoptes.store.passkeys import (
    MAX_PASSKEYS,
    StoredPasskey,
    TooManyPasskeys,
    add_passkey,
    count_passkeys,
    delete_passkeys,
    find_passkey,
    list_passkeys,
    passkey_name,
    record_use,
    remove_passkey,
    rename_passkey,
)

T = 1_700_000_000_000


async def _add(
    conn: AsyncConnection,
    n: int = 1,
    *,
    rp_id: str = "hub.example.org",
    transports: tuple[str, ...] = ("internal", "hybrid"),
) -> int:
    return await add_passkey(
        conn,
        name=f"Key {n}",
        credential_id=bytes([n]) * 16,
        public_key=bytes([n + 100]) * 32,
        sign_count=0,
        transports=transports,
        rp_id=rp_id,
        now_ms=T + n,
    )


async def test_add_and_list_passkeys(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await list_passkeys(c) == []
        first = await _add(c, 1)
        second = await _add(c, 2, transports=())
        assert await list_passkeys(c) == [
            StoredPasskey(
                id=first,
                name="Key 1",
                credential_id=bytes([1]) * 16,
                public_key=bytes([101]) * 32,
                sign_count=0,
                transports=("internal", "hybrid"),
                rp_id="hub.example.org",
                created_ms=T + 1,
                last_used_ms=None,
            ),
            StoredPasskey(
                id=second,
                name="Key 2",
                credential_id=bytes([2]) * 16,
                public_key=bytes([102]) * 32,
                sign_count=0,
                transports=(),
                rp_id="hub.example.org",
                created_ms=T + 2,
                last_used_ms=None,
            ),
        ]


async def test_find_by_credential_id(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        added = await _add(c, 3)
        found = await find_passkey(c, bytes([3]) * 16)
        assert found is not None and found.id == added
        assert await find_passkey(c, b"unknown") is None


async def test_credential_id_is_unique(engine: AsyncEngine) -> None:
    async with engine.connect() as c:
        await _add(c, 1)
        with pytest.raises(IntegrityError):
            await _add(c, 1)


async def test_eleventh_passkey_is_refused(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        for n in range(1, MAX_PASSKEYS + 1):
            await _add(c, n)
        with pytest.raises(TooManyPasskeys):
            await _add(c, MAX_PASSKEYS + 1)
        assert await count_passkeys(c) == MAX_PASSKEYS
        # Removing one makes room again.
        assert await remove_passkey(c, (await list_passkeys(c))[0].id)
        await _add(c, MAX_PASSKEYS + 1)


async def test_count_by_rp_id(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await count_passkeys(c) == 0
        await _add(c, 1, rp_id="hub.example.org")
        await _add(c, 2, rp_id="hub.example.org")
        await _add(c, 3, rp_id="other.example.org")
        assert await count_passkeys(c) == 3
        assert await count_passkeys(c, "hub.example.org") == 2
        assert await count_passkeys(c, "other.example.org") == 1
        assert await count_passkeys(c, "none.example.org") == 0


async def test_record_use_updates_count_and_time(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        key = await _add(c, 1)
        await record_use(c, key, 7, T + 500)
        (stored,) = await list_passkeys(c)
        assert (stored.sign_count, stored.last_used_ms) == (7, T + 500)


async def test_rename_and_remove_answer_whether_found(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        key = await _add(c, 1)
        assert await rename_passkey(c, key, "Phone")
        assert not await rename_passkey(c, key + 1, "Phone")
        (stored,) = await list_passkeys(c)
        assert stored.name == "Phone"
        assert not await remove_passkey(c, key + 1)
        assert await remove_passkey(c, key)
        assert not await remove_passkey(c, key)
        assert await list_passkeys(c) == []


async def test_delete_passkeys_says_how_many(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        assert await delete_passkeys(c) == 0
        await _add(c, 1)
        await _add(c, 2)
        assert await delete_passkeys(c) == 2
        assert await count_passkeys(c) == 0


def test_the_stored_columns_are_what_the_migration_made(
    engine: AsyncEngine, settings: Settings
) -> None:
    with closing(sqlite3.connect(settings.database_path)) as conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(passkeys)")}
    assert list(columns) == [
        "id",
        "name",
        "credential_id",
        "public_key",
        "sign_count",
        "transports",
        "rp_id",
        "created_ms",
        "last_used_ms",
    ]
    assert columns["last_used_ms"][3] == 0
    assert all(columns[name][3] == 1 for name in columns if name != "last_used_ms")


@pytest.mark.parametrize(
    ("given", "cleaned"),
    [
        ("  Mac  Book ", "Mac Book"),
        ("iPhone", "iPhone"),
        ("a" * 60, "a" * 60),
        ("", None),
        ("   ", None),
        ("a" * 61, None),
        # The length is that of the name once its spaces are collapsed.
        ("a" + " " * 30 + "b" * 58, "a " + "b" * 58),
        ("a" + " " * 30 + "b" * 59, None),
        ("tab\there", None),
        ("line\nbreak", None),
        # A token or an address pasted into a name would be stored unsealed and shown.
        ("Bearer abcdefghijklmnopqrstuvwxyz0123456789", None),
        ("https://user:pass@example.org/", None),
    ],
)
def test_passkey_name_rules(given: str, cleaned: str | None) -> None:
    assert passkey_name(given) == cleaned
