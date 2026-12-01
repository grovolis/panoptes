import json
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.config import Settings
from panoptes.crypto import CHECK_KEY, SecretBox, SecretUnreadable, check_key
from panoptes.db.schema import settings as settings_table
from panoptes.errors import StartupError
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.store.auth import create_account, get_account, get_username
from panoptes.store.secrets import (
    delete_all_secrets,
    delete_secret,
    delete_secrets_like,
    get_secret,
    has_secret,
    held_secrets,
    looks_secret,
    put_secret,
)

VALUE = "a synthetic provider key"
OTHER = SecretBox(bytes(range(1, 33)))


async def test_secret_store_round_trip_and_absence(
    engine: AsyncEngine, box: SecretBox, settings: Settings
) -> None:
    async with engine.begin() as conn:
        assert await get_secret(conn, box, "provider_key.anthropic") is None
        assert not await has_secret(conn, "provider_key.anthropic")
        await put_secret(conn, box, "provider_key.anthropic", VALUE, 1)
        assert await has_secret(conn, "provider_key.anthropic")
        assert await get_secret(conn, box, "provider_key.anthropic") == VALUE
        await put_secret(conn, box, "provider_key.anthropic", VALUE + " 2", 2)
        assert await get_secret(conn, box, "provider_key.anthropic") == VALUE + " 2"
    with closing(sqlite3.connect(settings.database_path)) as raw:
        rows = raw.execute("SELECT name, value, updated_ms FROM secrets").fetchall()
    assert len(rows) == 1
    name, value, updated_ms = rows[0]
    assert (name, updated_ms) == ("provider_key.anthropic", 2)
    assert value.startswith("v1.") and VALUE not in value
    async with engine.begin() as conn:
        await delete_secret(conn, "provider_key.anthropic")
        assert await get_secret(conn, box, "provider_key.anthropic") is None


async def test_a_secret_is_bound_to_its_name(
    engine: AsyncEngine, box: SecretBox, settings: Settings
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "provider_key.a", VALUE, 1)
        await put_secret(conn, box, "provider_key.b", "other", 1)
    with closing(sqlite3.connect(settings.database_path)) as raw, raw:
        sealed_a = raw.execute("SELECT value FROM secrets WHERE name = 'provider_key.a'").fetchone()
        raw.execute("UPDATE secrets SET value = ? WHERE name = 'provider_key.b'", sealed_a)
    async with engine.connect() as conn:
        with pytest.raises(SecretUnreadable):
            await get_secret(conn, box, "provider_key.b")
        with pytest.raises(SecretUnreadable):
            await get_secret(conn, OTHER, "provider_key.a")


async def test_delete_secrets_like_takes_only_the_prefix(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        for name in ("provider_key.a", "provider_key.b", "provider_keyless", "PROVIDER_KEY.c"):
            await put_secret(conn, box, name, VALUE, 1)
        assert await delete_secrets_like(conn, "provider_key.") == 2
        assert await has_secret(conn, "provider_keyless")
        assert await has_secret(conn, "PROVIDER_KEY.c")
        assert not await has_secret(conn, "provider_key.a")


async def test_delete_secrets_like_treats_wildcards_as_text(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "a_b", VALUE, 1)
        await put_secret(conn, box, "axb", VALUE, 1)
        await put_secret(conn, box, "a%c", VALUE, 1)
        assert await delete_secrets_like(conn, "a_") == 1
        assert await delete_secrets_like(conn, "a%") == 1
        assert await has_secret(conn, "axb")


async def stored_check(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                select(cast(settings_table.c.value, Text)).where(settings_table.c.key == CHECK_KEY)
            )
        ).first()
    return None if row is None else str(json.loads(row[0]))


async def test_check_key_passes_with_the_key_and_writes_a_missing_check(
    engine: AsyncEngine, box: SecretBox
) -> None:
    written = await stored_check(engine)
    assert written is not None and written.startswith("v1.")
    async with engine.begin() as conn:
        await check_key(conn, box)
    assert await stored_check(engine) == written
    async with engine.begin() as conn:
        await conn.execute(settings_table.delete().where(settings_table.c.key == CHECK_KEY))
        await check_key(conn, box)
    rewritten = await stored_check(engine)
    assert rewritten is not None and rewritten != written
    assert box.open(rewritten, purpose="check") == "panoptes"


async def test_a_different_key_is_refused_at_start_in_one_sentence(engine: AsyncEngine) -> None:
    with pytest.raises(StartupError) as error:
        async with engine.begin() as conn:
            await check_key(conn, OTHER)
    message = str(error.value)
    assert "PANOPTES_SECRET_KEY" in message and "panoptes reset-2fa" in message
    assert "\n" not in message and message.endswith(".")
    assert error.value.__cause__ is None


@pytest.mark.parametrize("stored", ['"not sealed"', "42", "{}"])
async def test_a_check_that_is_not_sealed_text_is_refused(
    engine: AsyncEngine, box: SecretBox, stored: str
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            settings_table.update()
            .where(settings_table.c.key == CHECK_KEY)
            .values(value=json.loads(stored))
        )
    with pytest.raises(StartupError, match="PANOPTES_SECRET_KEY"):
        async with engine.begin() as conn:
            await check_key(conn, box)


async def test_a_check_with_other_text_is_refused(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            settings_table.update()
            .where(settings_table.c.key == CHECK_KEY)
            .values(value=box.seal("something else", purpose="check"))
        )
    with pytest.raises(StartupError, match="PANOPTES_SECRET_KEY"):
        async with engine.begin() as conn:
            await check_key(conn, box)


async def test_a_check_that_is_not_json_is_refused(
    engine: AsyncEngine, box: SecretBox, settings: Settings
) -> None:
    with closing(sqlite3.connect(settings.database_path)) as raw, raw:
        raw.execute("UPDATE settings SET value = 'v1.' WHERE key = ?", (CHECK_KEY,))
    with pytest.raises(StartupError, match="PANOPTES_SECRET_KEY"):
        async with engine.begin() as conn:
            await check_key(conn, box)


async def make_account(conn: AsyncConnection, box: SecretBox, factor: str) -> None:
    hashed = "h"
    await create_account(
        conn, box, username="owner", password_hash=hashed, totp_secret=factor, totp_step=1, now_ms=1
    )


async def test_an_account_sealed_under_another_key_stops_with_the_sentence(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await make_account(conn, OTHER, "S")
    async with engine.connect() as conn:
        assert await get_username(conn) == "owner"
        with pytest.raises(StartupError) as error:
            await get_account(conn, box)
    assert "PANOPTES_SECRET_KEY" in str(error.value) and error.value.__cause__ is None


async def test_the_authenticator_secret_is_stored_sealed(
    engine: AsyncEngine, box: SecretBox, settings: Settings
) -> None:
    async with engine.begin() as conn:
        await make_account(conn, box, VALUE)
    with closing(sqlite3.connect(settings.database_path)) as raw:
        (stored,) = raw.execute("SELECT totp_secret FROM account").fetchone()
    assert stored.startswith("v1.") and VALUE not in stored
    assert box.open(stored, purpose="account.totp_secret") == VALUE


async def test_delete_all_secrets(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "provider_key.a", VALUE, 1)
        await put_secret(conn, box, "notify.url", VALUE, 1)
        assert await delete_all_secrets(conn) == 2
        assert not await has_secret(conn, "notify.url")


async def test_only_the_parts_of_an_address_that_look_secret_are_held(
    engine: AsyncEngine, box: SecretBox
) -> None:
    token = "Xk7" + "q2Lm9Pw4Rt8Zv3Nc"
    letters = "QwErTy" + "UiOpAsDfGhJk"  # mixed case with no digit, as base62 tokens often are
    key = "synthetic-provider-" + "key-0042"
    async with engine.begin() as conn:
        await put_secret(
            conn, box, "channel_url.1", "json://n8n.example.test:5678/webhook/notifications", 1
        )
        await put_secret(conn, box, "channel_url.2", f"json://hooks.example.test/hook/{token}", 1)
        await put_secret(conn, box, "channel_url.3", f"json://hooks.example.test/t/{letters}", 1)
        await put_secret(conn, box, "heartbeat_url", f"https://ping.example.test/x?key={token}2", 1)
        await put_secret(conn, box, "provider_key.custom", key, 1)
        held = await held_secrets(conn, box)
    redactor = Redactor(literals=held.whole, token_literals=held.parts)
    # An ordinary word in a channel's path is not a secret, and stays in every log line.
    assert redactor.redact("Sending notifications to 3 subscribers") == (
        "Sending notifications to 3 subscribers"
    )
    assert "notifications" not in held.parts and "webhook" not in held.parts
    # A random token in a path or a query is, wherever a line prints it.
    assert redactor.redact(f"POST /hook/{token} failed") == f"POST /hook/{REDACTED} failed"
    assert redactor.redact(f"POST /t/{letters} failed") == f"POST /t/{REDACTED} failed"
    assert redactor.redact(f"ping key={token}2 sent") == f"ping key={REDACTED} sent"
    # A part of an address only as a whole token; a held secret even glued to others.
    assert redactor.redact(f"id x{token}y") == f"id x{token}y"
    assert redactor.redact(f"auth x{key}y") == f"auth x{REDACTED}y"


def test_a_lower_case_word_under_24_is_not_a_token() -> None:
    assert not looks_secret("homeassistant-notify")
    assert not looks_secret("notifications")
    assert looks_secret("QwErTyUiOpAsDfGh")
    assert looks_secret("a1b2c3d4e5f6a7b8")
    assert looks_secret("abcdefghijklmnopqrstuvwx")
