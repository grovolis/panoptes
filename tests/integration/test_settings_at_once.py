"""Two changes at the same moment both survive, and a check is made on what the other left.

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

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.api import notifications as api
from panoptes.crypto import SecretBox
from panoptes.notify.heartbeat import ping_stored
from panoptes.store import dependencies
from panoptes.store.heartbeat import HeartbeatState, clear, read_state, record_ping, store_url
from panoptes.store.model import (
    OTHER_ADDRESS,
    bind_key,
    forget_key,
    get_model_settings,
    key_address,
    set_model_settings,
)
from panoptes.store.notify import (
    ASSIGNMENT,
    Assignment,
    Channel,
    NotificationSettings,
    add_channel,
    get_channel,
    get_notification_settings,
    set_notification_settings,
    update_channel,
)
from panoptes.store.settings import (
    VOLUME_PRESETS,
    InvalidSettings,
    get_pipeline_settings,
    lock_settings,
    set_pipeline_settings,
)
from seed import Seed

SETTINGS = "/api/settings/notifications"
HOOK = "json://192.0.2.30/panoptes"
BEFORE = "http://192.0.2.40/ping"
AFTER = "http://192.0.2.50/ping"
ONE = "http://192.0.2.10:8080/v1"
OTHER = "http://192.0.2.20:8080/v1"

type Change = Callable[[AsyncConnection], Awaitable[object]]


@contextmanager
def next_write(engine: AsyncEngine) -> Iterator[asyncio.Event]:
    """Set when a write to one of these tables is next about to be sent to SQLite."""
    about_to_write = asyncio.Event()

    def watch(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if not statement.startswith("SELECT") and any(
            table in statement for table in ("settings", "secrets", "channels", "dependencies")
        ):
            about_to_write.set()

    sa.event.listen(engine.sync_engine, "before_cursor_execute", watch)
    try:
        yield about_to_write
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", watch)


async def reached[T](event: asyncio.Event, task: asyncio.Task[T]) -> None:
    """Wait for `event`, which `task` is to bring about, and fail with what the task did if it
    finishes first: nothing else would set the event, so the test would wait for ever."""
    waiting = asyncio.create_task(event.wait())
    await asyncio.wait({waiting, task}, return_when=asyncio.FIRST_COMPLETED)
    if not event.is_set():
        waiting.cancel()
        pytest.fail(f"finished before it wrote, with {await task!r}")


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
                await reached(about_to_write, waiting)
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
    try:
        await reached(first_wrote, first)
        with next_write(engine) as about_to_write:
            second = asyncio.create_task(
                client.patch(SETTINGS, json={"digest_time": "07:15"}, headers=headers)
            )
            await reached(about_to_write, second)
    finally:
        # A first request left waiting would hold its transaction past the test.
        let_first_commit.set()
    assert [(await one).status_code for one in (first, second)] == [200, 200]
    kept = (await client.get(SETTINGS)).json()["settings"]
    assert (kept["alerts_per_hour"], kept["digest_time"]) == (9, "07:15")


async def add_hook(engine: AsyncEngine, box: SecretBox) -> int:
    """A channel that takes alerts and the digest, so that either may be turned off alone."""
    async with engine.begin() as conn:
        channel = await add_channel(
            conn,
            box,
            name="Hook",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=True, notices=False),
            url=HOOK,
            now_ms=1,
        )
    return channel.id


async def test_a_channel_cannot_lose_every_use_to_two_changes_at_once(
    engine: AsyncEngine, box: SecretBox
) -> None:
    channel_id = await add_hook(engine, box)
    with pytest.raises(InvalidSettings) as refused:
        await at_once(
            engine,
            lambda conn: update_channel(conn, channel_id, {"alerts": False}),
            lambda conn: update_channel(conn, channel_id, {"digest": False}),
        )
    assert refused.value.fields == {"assignment": ASSIGNMENT}
    async with engine.connect() as conn:
        kept = await get_channel(conn, channel_id)
    assert kept is not None
    assert (kept.alerts, kept.digest) == (False, True)


async def test_the_second_of_two_requests_that_would_leave_a_channel_unused_is_refused(
    engine: AsyncEngine,
    box: SecretBox,
    account: Owner,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel_id = await add_hook(engine, box)
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)
    path = f"{SETTINGS}/channels/{channel_id}"
    first_wrote, let_first_commit = asyncio.Event(), asyncio.Event()

    async def held(
        conn: AsyncConnection, found_id: int, changes: Mapping[str, object]
    ) -> Channel | None:
        changed = await update_channel(conn, found_id, changes)
        if "alerts" in changes:
            first_wrote.set()
            await let_first_commit.wait()
        return changed

    monkeypatch.setattr(api, "update_channel", held)
    first = asyncio.create_task(client.patch(path, json={"alerts": False}, headers=headers))
    try:
        await reached(first_wrote, first)
        with next_write(engine) as about_to_write:
            second = asyncio.create_task(
                client.patch(path, json={"digest": False}, headers=headers)
            )
            await reached(about_to_write, second)
    finally:
        let_first_commit.set()
    assert [(await one).status_code for one in (first, second)] == [200, 422]


async def two_hosts_depending(engine: AsyncEngine) -> tuple[int, int]:
    seed = Seed(engine, 1_000)
    return await seed.source("media"), await seed.source("files")


async def test_two_hosts_cannot_be_made_to_depend_on_each_other_at_once(
    engine: AsyncEngine,
) -> None:
    media, files = await two_hosts_depending(engine)
    with pytest.raises(dependencies.Refused, match="The other host already depends on this one"):
        await at_once(
            engine,
            lambda conn: dependencies.add(conn, media, files, 1),
            lambda conn: dependencies.add(conn, files, media, 2),
        )
    async with engine.connect() as conn:
        assert await dependencies.pairs(conn) == {(media, files)}


async def test_two_dependencies_added_at_once_cannot_pass_the_cap(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    media, files = await two_hosts_depending(engine)
    router = await Seed(engine, 1_000).source("router")
    monkeypatch.setattr(dependencies, "MAX_DEPENDENCIES", 1)
    with pytest.raises(dependencies.Refused, match="There are already 1 dependencies"):
        await at_once(
            engine,
            lambda conn: dependencies.add(conn, media, files, 1),
            lambda conn: dependencies.add(conn, router, files, 2),
        )
    async with engine.connect() as conn:
        assert await dependencies.pairs(conn) == {(media, files)}


@pytest.mark.parametrize("removed", [False, True], ids=["replaced", "removed"])
async def test_a_ping_does_not_record_against_an_address_changed_while_it_was_under_way(
    engine: AsyncEngine, box: SecretBox, clock: Clock, removed: bool
) -> None:
    async with engine.begin() as conn:
        await store_url(conn, box, BEFORE, 1)

    async def send(_url: str) -> str | None:
        async with engine.begin() as conn:
            await (clear(conn) if removed else store_url(conn, box, AFTER, 2))
        return "timeout"

    assert await ping_stored(engine, box, clock, send) == (False, "timeout")
    async with engine.connect() as conn:
        assert await read_state(conn) == HeartbeatState()


async def test_a_ping_ending_as_a_new_address_is_saved_is_not_recorded_against_it(
    engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await store_url(conn, box, BEFORE, 1)

    async def send(_url: str) -> str | None:
        return "timeout"

    await at_once(
        engine,
        lambda conn: store_url(conn, box, AFTER, 2),
        # The ping opens its own connections; the one it is handed is not used.
        lambda _: ping_stored(engine, box, clock, send),
    )
    async with engine.connect() as conn:
        assert await read_state(conn) == HeartbeatState()
