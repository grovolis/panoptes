from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.pipeline.fingerprint import template, title_of
from panoptes.pipeline.runner import run_once
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import pipeline as store
from panoptes.store.notify import Assignment, add_channel, replace_address, secret_name
from panoptes.store.secrets import get_secret, has_secret

MIN = 60_000
DAY = 24 * 60 * MIN
T0 = 1_767_323_045_000
LINE = "ERROR job 4 failed"
URL = "json://owner:not-a-real-password@example.org"
TOKEN = "test-ha-token-not-real"  # noqa: S105  (made up for the tests)


async def _rows(engine: AsyncEngine, table: sa.Table, *where: Any) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(table).where(*where)))


@pytest.fixture
async def docker(engine: AsyncEngine) -> AsyncIterator[tuple[FakeDocker, dict[int, Source], int]]:
    fake = FakeDocker()
    source = DockerSource(client_for(fake))
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "local", T0 - 10 * DAY, T0 - 7 * DAY)
    yield fake, {source_id: source}, source_id
    await source.aclose()


def _container(fake: FakeDocker, name: str, *lines: str) -> FakeContainer:
    container = FakeContainer(id=f"{len(fake.containers) + 1:012x}" + "0" * 52, name=name)
    for n, text in enumerate(lines):
        container.lines.append(((T0 - MIN) * 1_000_000 + n * 1_000, False, text.encode()))
    fake.add(container)
    return container


async def _hold(engine: AsyncEngine, source_id: int, key: str) -> None:
    rule = store.PendingRule("title", title_of(template(LINE)), "held by a restore")
    async with engine.begin() as conn:
        await store.add_pending_stream(conn, source_id, key, "digest", [rule])


async def test_pending_stream_applies_pin_and_rules_on_first_listing(
    engine: AsyncEngine, docker: tuple[FakeDocker, dict[int, Source], int]
) -> None:
    fake, sources, source_id = docker
    _container(fake, "app", LINE)
    await _hold(engine, source_id, "app")
    await run_once(engine, sources, now_ms=T0, box=BOX)
    [stream] = await _rows(engine, schema.streams)
    assert (stream.key, stream.pin) == ("app", "digest")
    [rule] = await _rows(engine, schema.ignore_rules)
    assert (rule.kind, rule.stream_id, rule.value, rule.note) == (
        "title",
        stream.id,
        "ERROR job <n> failed",
        "held by a restore",
    )
    # The very first read already ignores what the held rule ignores.
    assert await _rows(engine, schema.issues) == []
    assert await _rows(engine, schema.pending_streams) == []


async def test_pending_stream_applies_quiet_hours_as_the_owners_on_first_listing(
    engine: AsyncEngine, docker: tuple[FakeDocker, dict[int, Source], int]
) -> None:
    fake, sources, source_id = docker
    _container(fake, "app", LINE)
    _container(fake, "web", LINE)
    async with engine.begin() as conn:
        await store.add_pending_stream(
            conn,
            source_id,
            "app",
            None,
            [],
            [
                store.PendingQuietHours(1 << 6, 90, 120),
                store.PendingQuietHours(0b0011111, 23 * 60 + 45, 1440),
            ],
        )
    await run_once(engine, sources, now_ms=T0, box=BOX)
    streams = {s.key: s.id for s in await _rows(engine, schema.streams)}
    held = await _rows(engine, schema.quiet_hours)
    assert [
        (h.source_id, h.stream_id, h.weekdays, h.start_minute, h.minutes, h.created_ms, h.origin)
        for h in held
    ] == [
        (None, streams["app"], 1 << 6, 90, 120, T0, "owner"),
        (None, streams["app"], 0b0011111, 23 * 60 + 45, 1440, T0, "owner"),
    ]
    assert await _rows(engine, schema.pending_streams) == []


async def test_pending_stream_ignored_when_stream_never_appears(
    engine: AsyncEngine, docker: tuple[FakeDocker, dict[int, Source], int]
) -> None:
    fake, sources, source_id = docker
    _container(fake, "web", LINE)
    await _hold(engine, source_id, "app")
    await run_once(engine, sources, now_ms=T0, box=BOX)
    [held] = await _rows(engine, schema.pending_streams)
    assert (held.source_id, held.key, held.pin) == (source_id, "app", "digest")
    [stream] = await _rows(engine, schema.streams)
    assert (stream.key, stream.pin) == ("web", None)
    assert await _rows(engine, schema.ignore_rules) == []
    assert len(await _rows(engine, schema.issues)) == 1


async def test_a_stream_already_stored_takes_nothing_held_for_another_key(
    engine: AsyncEngine, docker: tuple[FakeDocker, dict[int, Source], int]
) -> None:
    fake, sources, source_id = docker
    app = _container(fake, "app")
    await run_once(engine, sources, now_ms=T0, box=BOX)
    await _hold(engine, source_id, "app")
    app.lines.append((T0 * 1_000_000, False, LINE.encode()))
    await run_once(engine, sources, now_ms=T0 + 5 * MIN, box=BOX)
    # Held rows are applied only when a stream is inserted; a restore applies them itself to a
    # stream it finds already stored.
    [stream] = await _rows(engine, schema.streams)
    assert stream.pin is None
    assert len(await _rows(engine, schema.pending_streams)) == 1


async def test_first_pass_over_pending_stream_records_no_image_change(
    engine: AsyncEngine, docker: tuple[FakeDocker, dict[int, Source], int]
) -> None:
    fake, sources, source_id = docker
    _container(fake, "app", LINE)
    await _hold(engine, source_id, "app")
    await run_once(engine, sources, now_ms=T0, box=BOX)
    await run_once(engine, sources, now_ms=T0 + 5 * MIN, box=BOX)
    kinds = [c.kind for c in await _rows(engine, schema.stream_changes)]
    assert "image_changed" not in kinds


# --- channels ----------------------------------------------------------------------------------


async def _restored_channel(engine: AsyncEngine, restore_enabled: bool) -> int:
    async with engine.begin() as conn:
        channel = await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=False),
            url=None,
            now_ms=T0,
            restore_enabled=restore_enabled,
        )
    return channel.id


async def test_a_restored_channel_is_stored_off_with_no_address(engine: AsyncEngine) -> None:
    channel_id = await _restored_channel(engine, True)
    [row] = await _rows(engine, schema.channels)
    assert (row.enabled, row.restore_enabled) == (False, True)
    async with engine.connect() as conn:
        assert not await has_secret(conn, secret_name(channel_id))


async def test_replace_address_turns_restored_channel_on(engine: AsyncEngine) -> None:
    channel_id = await _restored_channel(engine, True)
    async with engine.begin() as conn:
        assert await replace_address(conn, BOX, channel_id, URL, T0 + 1)
    [row] = await _rows(engine, schema.channels)
    assert (row.enabled, row.restore_enabled) == (True, None)
    async with engine.connect() as conn:
        assert await get_secret(conn, BOX, secret_name(channel_id)) == URL


async def test_replace_address_keeps_restored_off_channel_off(engine: AsyncEngine) -> None:
    channel_id = await _restored_channel(engine, False)
    async with engine.begin() as conn:
        assert await replace_address(conn, BOX, channel_id, URL, T0 + 1)
    [row] = await _rows(engine, schema.channels)
    assert (row.enabled, row.restore_enabled) == (False, None)


async def test_replace_address_leaves_a_channel_not_restored_as_it_was(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        channel = await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=False),
            url=URL,
            now_ms=T0,
            enabled=False,
        )
        assert await replace_address(conn, BOX, channel.id, URL, T0 + 1)
    [row] = await _rows(engine, schema.channels)
    assert (row.enabled, row.restore_enabled) == (False, None)


# --- sources -----------------------------------------------------------------------------------


async def _restored_ha(engine: AsyncEngine, restore_enabled: bool) -> int:
    async with engine.begin() as conn:
        return await store.add_restored_source(
            conn,
            BOX,
            kind=store.HA_KIND,
            name="Home",
            network="Loft",
            config={"url": "http://192.0.2.30:8123"},
            restore_enabled=restore_enabled,
            now_ms=T0,
            learning_until_ms=T0 + 7 * DAY,
        )


async def test_a_restored_home_assistant_is_stored_off_with_no_token(engine: AsyncEngine) -> None:
    source_id = await _restored_ha(engine, True)
    [row] = await _rows(engine, schema.sources, schema.sources.c.id == source_id)
    assert (row.kind, row.name, row.network, row.config) == (
        store.HA_KIND,
        "Home",
        "Loft",
        {"url": "http://192.0.2.30:8123"},
    )
    assert (row.enabled, row.restore_enabled, row.learning_until_ms) == (False, True, T0 + 7 * DAY)
    async with engine.connect() as conn:
        assert not await has_secret(conn, store.ha_token_name(source_id))
        assert await store.enabled_ha_sources(conn) == []


async def test_replace_ha_token_turns_restored_source_on(engine: AsyncEngine) -> None:
    source_id = await _restored_ha(engine, True)
    async with engine.begin() as conn:
        assert await store.replace_ha_token(conn, BOX, source_id, TOKEN, T0 + 1)
    [row] = await _rows(engine, schema.sources, schema.sources.c.id == source_id)
    assert (row.enabled, row.restore_enabled) == (True, None)


async def test_replace_ha_token_keeps_restored_off_source_off(engine: AsyncEngine) -> None:
    source_id = await _restored_ha(engine, False)
    async with engine.begin() as conn:
        assert await store.replace_ha_token(conn, BOX, source_id, TOKEN, T0 + 1)
    [row] = await _rows(engine, schema.sources, schema.sources.c.id == source_id)
    assert (row.enabled, row.restore_enabled) == (False, None)


async def test_a_restored_host_waits_for_pairing_with_a_new_token(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        source_id = await store.add_restored_source(
            conn,
            BOX,
            kind=store.AGENT_KIND,
            name="media-box",
            network=None,
            config={"port": 7300},
            restore_enabled=True,
            now_ms=T0,
            learning_until_ms=T0 + 7 * DAY,
        )
        host = await store.host_config(conn, source_id)
        token = await get_secret(conn, BOX, store.agent_token_name(source_id))
    assert host == store.HostConfig(
        source_id, "media-box", None, 7300, None, enabled=False, paired=False
    )
    assert token is not None and len(token) == 43
    [row] = await _rows(engine, schema.sources, schema.sources.c.id == source_id)
    assert row.restore_enabled is True


async def test_a_restored_source_of_another_kind_is_refused(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        with pytest.raises(ValueError, match="docker_local"):
            await store.add_restored_source(
                conn,
                BOX,
                kind=store.LOCAL_KIND,
                name="local",
                network=None,
                config={},
                restore_enabled=True,
                now_ms=T0,
                learning_until_ms=T0,
            )
