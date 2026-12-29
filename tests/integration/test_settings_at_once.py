"""Two changes to one settings row at the same moment both survive.

The order is forced, never hoped for: the first change is written and held uncommitted until the
second is about to write. A change that read the row before asking for the write lock has read the
old one by then, and would put it back.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from accounts import Owner, csrf_headers, sign_in
from panoptes.api import notifications as api
from panoptes.crypto import SecretBox
from panoptes.store.heartbeat import read_state, record_ping
from panoptes.store.model import (
    OTHER_ADDRESS,
    bind_key,
    forget_key,
    get_model_settings,
    key_address,
    set_model_settings,
)
from panoptes.store.notify import (
    NotificationSettings,
    get_notification_settings,
    set_notification_settings,
)
from panoptes.store.settings import (
    VOLUME_PRESETS,
    get_pipeline_settings,
    lock_settings,
    set_pipeline_settings,
)

SETTINGS = "/api/settings/notifications"
ONE = "http://192.0.2.10:8080/v1"
OTHER = "http://192.0.2.20:8080/v1"

type Change = Callable[[AsyncConnection], Awaitable[object]]


@contextmanager
def next_write(engine: AsyncEngine) -> Iterator[asyncio.Event]:
    """Set when a write to the settings or the secrets is next about to be sent to SQLite."""
    about_to_write = asyncio.Event()

    def watch(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if not statement.startswith("SELECT") and (
            "settings" in statement or "secrets" in statement
        ):
            about_to_write.set()

    sa.event.listen(engine.sync_engine, "before_cursor_execute", watch)
    try:
        yield about_to_write
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", watch)


async def at_once(engine: AsyncEngine, first: Change, second: Change) -> object:
    """Commit `first` only once `second` is about to write; what `second` returned."""

    async def run_second() -> object:
        async with engine.begin() as conn:
            return await second(conn)

    async with engine.connect() as conn:
        async with conn.begin():
            await first(conn)
            with next_write(engine) as about_to_write:
                waiting = asyncio.create_task(run_second())
                await about_to_write.wait()
        return await waiting


async def test_two_changes_to_the_notifications_both_survive(engine: AsyncEngine) -> None:
    await at_once(
        engine,
        lambda conn: set_notification_settings(conn, {"alerts_per_hour": 9}),
        lambda conn: set_notification_settings(conn, {"digest_time": "07:15"}),
    )
    async with engine.connect() as conn:
        kept = await get_notification_settings(conn)
    assert (kept.alerts_per_hour, kept.digest_time) == (9, "07:15")


async def test_two_changes_to_the_model_both_survive(engine: AsyncEngine, box: SecretBox) -> None:
    await at_once(
        engine,
        lambda conn: set_model_settings(conn, {"monthly_cap_usd": "7"}, box=box),
        lambda conn: set_model_settings(conn, {"about_setup": "Two hosts."}, box=box),
    )
    async with engine.connect() as conn:
        kept = await get_model_settings(conn)
    assert (kept.monthly_cap_usd, kept.about_setup) == (Decimal(7), "Two hosts.")


async def test_two_keys_bound_at_once_both_keep_their_address(engine: AsyncEngine) -> None:
    await at_once(
        engine,
        lambda conn: bind_key(conn, "custom", ONE),
        lambda conn: bind_key(conn, "azure", OTHER),
    )
    async with engine.connect() as conn:
        assert await key_address(conn, "custom") == ONE
        assert await key_address(conn, "azure") == OTHER


async def test_a_key_bound_as_its_address_moves_is_refused(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "custom", "base_url": ONE}}, box=box)
    refused = await at_once(
        engine,
        lambda conn: set_model_settings(conn, {"triage": {"base_url": OTHER}}, box=box),
        lambda conn: bind_key(conn, "custom", ONE),
    )
    assert refused == OTHER_ADDRESS


@pytest.mark.parametrize("forgotten_first", [True, False])
async def test_forgetting_one_key_leaves_the_address_bound_beside_it(
    engine: AsyncEngine, forgotten_first: bool
) -> None:
    async with engine.begin() as conn:
        await bind_key(conn, "azure", OTHER)

    def forget(conn: AsyncConnection) -> Awaitable[object]:
        return forget_key(conn, "azure")

    def bind(conn: AsyncConnection) -> Awaitable[object]:
        return bind_key(conn, "custom", ONE)

    await (at_once(engine, forget, bind) if forgotten_first else at_once(engine, bind, forget))
    async with engine.connect() as conn:
        assert await key_address(conn, "custom") == ONE
        assert await key_address(conn, "azure") is None


async def test_a_test_ping_does_not_lose_a_failure_recorded_beside_it(engine: AsyncEngine) -> None:
    await at_once(
        engine,
        lambda conn: record_ping(conn, 1_000, "timeout"),
        lambda conn: record_ping(conn, 2_000, None, test=True),
    )
    async with engine.connect() as conn:
        kept = await read_state(conn)
    assert (kept.last_ms, kept.ok) == (2_000, True)
    assert (kept.failures, kept.failing_since_ms) == (1, 1_000)


async def test_a_volume_preset_and_another_setting_both_survive(engine: AsyncEngine) -> None:
    # A row for each setting, so nothing is read first.
    await at_once(
        engine,
        lambda conn: set_pipeline_settings(conn, VOLUME_PRESETS["frugal"]),
        lambda conn: set_pipeline_settings(conn, {"keep_runs_days": 30}),
    )
    async with engine.connect() as conn:
        kept = await get_pipeline_settings(conn)
    assert (kept.interval_seconds, kept.keep_runs_days) == (900, 30)


async def test_the_settings_lock_holds_off_another_writer(engine: AsyncEngine) -> None:
    async with engine.connect() as holder, engine.connect() as other:
        # Only this connection gives up at once; every other keeps the engine's own wait.
        await other.exec_driver_sql("PRAGMA busy_timeout=0")
        await other.commit()
        async with holder.begin():
            await lock_settings(holder)
            with pytest.raises(sa.exc.OperationalError, match="database is locked"):
                await lock_settings(other)
            await other.rollback()
        async with other.begin():
            await lock_settings(other)
        await other.invalidate()


async def test_two_requests_changing_the_notifications_both_survive(
    engine: AsyncEngine,
    account: Owner,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)
    first_wrote, let_first_commit = asyncio.Event(), asyncio.Event()

    async def held(conn: AsyncConnection, changes: Mapping[str, object]) -> NotificationSettings:
        changed = await set_notification_settings(conn, changes)
        if "alerts_per_hour" in changes:
            first_wrote.set()
            await let_first_commit.wait()
        return changed

    monkeypatch.setattr(api, "set_notification_settings", held)
    first = asyncio.create_task(
        client.patch(SETTINGS, json={"alerts_per_hour": 9}, headers=headers)
    )
    await first_wrote.wait()
    with next_write(engine) as about_to_write:
        second = asyncio.create_task(
            client.patch(SETTINGS, json={"digest_time": "07:15"}, headers=headers)
        )
        await about_to_write.wait()
    let_first_commit.set()
    assert [(await one).status_code for one in (first, second)] == [200, 200]
    kept = (await client.get(SETTINGS)).json()["settings"]
    assert (kept["alerts_per_hour"], kept["digest_time"]) == (9, "07:15")
