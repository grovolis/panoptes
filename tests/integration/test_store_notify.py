import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.config import Settings
from panoptes.crypto import SecretBox, SecretUnreadable
from panoptes.db.schema import settings as settings_table
from panoptes.store import settings as settings_store
from panoptes.store.notify import (
    ASSIGNMENT,
    NAME_TAKEN,
    Assignment,
    NotificationSettings,
    add_channel,
    channel_url,
    get_notification_settings,
    list_channels,
    remove_channel,
    replace_address,
    set_notification_settings,
    update_channel,
)
from panoptes.store.secrets import get_secret, put_secret
from panoptes.store.settings import InvalidSettings, set_setting

PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
URL = f"json://owner:{PASSWORD}@example.org"
OTHER_URL = "json://owner:another-not-real-password@example.org"
ALERTS = Assignment(alerts=True, digest=False, notices=False)


@pytest.fixture(autouse=True)
def forget_warned_keys() -> Iterator[None]:
    settings_store._warned_keys.clear()
    yield
    settings_store._warned_keys.clear()


async def stored_row(engine: AsyncEngine) -> object:
    async with engine.connect() as conn:
        raw = (
            await conn.execute(
                select(cast(settings_table.c.value, Text)).where(
                    settings_table.c.key == "notifications"
                )
            )
        ).scalar()
    return None if raw is None else json.loads(raw)


async def test_settings_default(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        found = await get_notification_settings(conn)
    assert found == NotificationSettings()
    assert found.model_dump() == {
        "base_url": None,
        "alerts_per_hour": 4,
        "cool_down_minutes": 30,
        "digest_time": "08:00",
        "digest_timezone": "",
        "all_clear": True,
    }


async def test_settings_change_and_read_back(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        changed = await set_notification_settings(
            conn,
            {
                "base_url": "https://panoptes.example.org/watch/",
                "alerts_per_hour": 60,
                "cool_down_minutes": 0,
                "digest_time": "23:59",
                "digest_timezone": "Europe/London",
                "all_clear": False,
            },
        )
    # The trailing slash goes, so that a link is the base and a path.
    assert changed.base_url == "https://panoptes.example.org/watch"
    async with engine.connect() as conn:
        assert await get_notification_settings(conn) == changed
    async with engine.begin() as conn:
        again = await set_notification_settings(conn, {"alerts_per_hour": 1})
    assert again.alerts_per_hour == 1 and again.digest_timezone == "Europe/London"
    async with engine.begin() as conn:
        cleared = await set_notification_settings(conn, {"base_url": None})
    assert cleared.base_url is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("alerts_per_hour", 0),
        ("alerts_per_hour", 61),
        ("alerts_per_hour", True),
        ("alerts_per_hour", "4"),
        ("cool_down_minutes", -1),
        ("cool_down_minutes", 1441),
        ("digest_time", "8:00"),
        ("digest_time", "24:00"),
        ("digest_time", "08:60"),
        ("digest_time", 800),
        ("digest_timezone", "Mars/Base"),
        ("digest_timezone", "UTC "),
        ("all_clear", 1),
        ("base_url", "https://owner@panoptes.example.org"),
        ("base_url", "https://owner:pw@panoptes.example.org"),
        ("base_url", "https://panoptes.example.org/?a=1"),
        ("base_url", "https://panoptes.example.org/#top"),
        ("base_url", "ftp://panoptes.example.org"),
        ("base_url", "https://"),
        ("base_url", "https://panoptes.example.org:99999"),
        ("base_url", "https://panoptes.example.org/" + "a" * 300),
        ("base_url", "https://panoptes.example.org/a b"),
        ("base_url", ""),
    ],
)
async def test_settings_bounds(engine: AsyncEngine, field: str, value: object) -> None:
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await set_notification_settings(conn, {"alerts_per_hour": 10} | {field: value})
    assert list(caught.value.fields) == [field]
    sentence = caught.value.fields[field]
    assert sentence.endswith(".")
    # Never the value, where it is long enough to tell from the sentence's own words.
    assert len(str(value)) < 4 or str(value) not in sentence
    assert await stored_row(engine) is None


async def test_settings_refuse_unknown_names(engine: AsyncEngine) -> None:
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await set_notification_settings(conn, {"loud": True})
    assert caught.value.fields == {"loud": "Not a setting."}


async def test_a_stored_row_that_does_not_pass_reads_as_defaults_with_one_warning(
    engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as conn:
        await set_setting(conn, "notifications", {"alerts_per_hour": 9999})
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            async with engine.connect() as conn:
                assert await get_notification_settings(conn) == NotificationSettings()
    warnings = [m for m in caplog.messages if "notifications" in m]
    assert len(warnings) == 1 and "9999" not in warnings[0]


async def test_address_is_sealed(engine: AsyncEngine, box: SecretBox, settings: Settings) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1_000
        )
    assert (ch.name, ch.kind, ch.alerts, ch.digest, ch.notices, ch.enabled, ch.created_ms) == (
        "Phone",
        "apprise",
        True,
        False,
        False,
        True,
        1_000,
    )
    with closing(sqlite3.connect(settings.database_path)) as raw:
        rows = raw.execute("SELECT name, value FROM secrets WHERE name LIKE 'channel%'").fetchall()
        channel_rows = raw.execute("SELECT * FROM channels").fetchall()
    assert [name for name, _ in rows] == [f"channel_url.{ch.id}"]
    raw_secret = rows[0][1]
    assert PASSWORD not in raw_secret and "example.org" not in raw_secret
    assert PASSWORD not in repr(channel_rows)
    async with engine.connect() as conn:
        assert await channel_url(conn, box, ch.id) == URL
        assert await list_channels(conn) == [ch]


async def test_channel_url_is_none_when_missing_and_raises_when_unreadable(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        assert await channel_url(conn, box, 99) is None
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        # Sealed under another channel's name, so that it does not open as this one's.
        await put_secret(conn, box, f"channel_url.{ch.id}", URL, 2)
    other = SecretBox(bytes(range(1, 33)))
    async with engine.connect() as conn:
        with pytest.raises(SecretUnreadable):
            await channel_url(conn, other, ch.id)


async def test_channels_are_listed_in_order_of_id(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        first = await add_channel(
            conn, box, name="B", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        second = await add_channel(
            conn, box, name="A", kind="pushover", assignment=ALERTS, url=URL, now_ms=2
        )
        assert [c.id for c in await list_channels(conn)] == [first.id, second.id]


async def test_remove_deletes_the_secret(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
    async with engine.begin() as conn:
        assert await remove_channel(conn, ch.id) is True
    async with engine.connect() as conn:
        assert await get_secret(conn, box, f"channel_url.{ch.id}") is None
        assert await list_channels(conn) == []
    async with engine.begin() as conn:
        assert await remove_channel(conn, ch.id) is False


async def test_remove_leaves_other_channels_secrets(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        first = await add_channel(
            conn, box, name="A", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        # Ids 1 and 10 share a prefix, which a removal by prefix would get wrong.
        for n in range(2, 11):
            last = await add_channel(
                conn, box, name=f"C{n}", kind="apprise", assignment=ALERTS, url=OTHER_URL, now_ms=1
            )
        assert await remove_channel(conn, first.id)
        assert await channel_url(conn, box, last.id) == OTHER_URL


async def test_replace_address(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        assert await replace_address(conn, box, ch.id, OTHER_URL, 2) is True
        assert await channel_url(conn, box, ch.id) == OTHER_URL
        assert await replace_address(conn, box, 99, OTHER_URL, 2) is False
        assert await get_secret(conn, box, "channel_url.99") is None


async def test_update_channel(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        changed = await update_channel(
            conn,
            ch.id,
            {"name": "Pager", "alerts": False, "digest": True, "notices": True, "enabled": False},
        )
    assert changed is not None
    assert (changed.name, changed.alerts, changed.digest, changed.notices, changed.enabled) == (
        "Pager",
        False,
        True,
        True,
        False,
    )
    async with engine.begin() as conn:
        assert await list_channels(conn) == [changed]
        assert await update_channel(conn, 99, {"enabled": True}) is None
        # Nothing to change still answers with the channel.
        assert await update_channel(conn, ch.id, {}) == changed


async def test_channel_needs_an_assignment(engine: AsyncEngine, box: SecretBox) -> None:
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await add_channel(
                conn,
                box,
                name="Phone",
                kind="apprise",
                assignment=Assignment(alerts=False, digest=False, notices=False),
                url=URL,
                now_ms=1,
            )
    assert caught.value.fields == {"assignment": ASSIGNMENT}
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await update_channel(conn, ch.id, {"alerts": False})
    assert caught.value.fields == {"assignment": ASSIGNMENT}


async def test_channel_name_unique(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
        other = await add_channel(
            conn, box, name="Pager", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
    for attempt in ("add", "rename"):
        with pytest.raises(InvalidSettings) as caught:
            async with engine.begin() as conn:
                if attempt == "add":
                    await add_channel(
                        conn,
                        box,
                        name="Phone",
                        kind="apprise",
                        assignment=ALERTS,
                        url=URL,
                        now_ms=1,
                    )
                else:
                    await update_channel(conn, other.id, {"name": "Phone"})
        assert caught.value.fields == {"name": NAME_TAKEN}
    async with engine.begin() as conn:
        # Keeping its own name is no conflict.
        assert await update_channel(conn, other.id, {"name": "Pager"}) is not None
        assert len(await list_channels(conn)) == 2
        assert await get_secret(conn, box, "channel_url.3") is None


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": ""}, "name"),
        ({"name": "   "}, "name"),
        ({"name": "x" * 61}, "name"),
        ({"name": "two\nlines"}, "name"),
        ({"name": 5}, "name"),
        ({"name": f"json://owner:{PASSWORD}@example.org"}, "name"),
        ({"alerts": 1}, "alerts"),
        ({"digest": "yes"}, "digest"),
        ({"notices": None}, "notices"),
        ({"enabled": 0}, "enabled"),
        ({"kind": "email"}, "kind"),
        ({"loud": True}, "loud"),
    ],
)
async def test_update_channel_refuses(
    engine: AsyncEngine, box: SecretBox, changes: dict[str, object], field: str
) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="Phone", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await update_channel(conn, ch.id, changes)
    assert list(caught.value.fields) == [field]
    assert PASSWORD not in caught.value.fields[field]
    async with engine.connect() as conn:
        assert await list_channels(conn) == [ch]


async def test_name_is_trimmed(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        ch = await add_channel(
            conn, box, name="  Phone ", kind="apprise", assignment=ALERTS, url=URL, now_ms=1
        )
    assert ch.name == "Phone"


async def test_add_channel_refuses_an_unknown_kind(engine: AsyncEngine, box: SecretBox) -> None:
    with pytest.raises(InvalidSettings) as caught:
        async with engine.begin() as conn:
            await add_channel(
                conn, box, name="Phone", kind="sms", assignment=ALERTS, url=URL, now_ms=1
            )
    assert list(caught.value.fields) == ["kind"]
