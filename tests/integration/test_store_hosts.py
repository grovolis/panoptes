import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from panoptes.db import schema
from panoptes.store import pipeline as store
from panoptes.store.secrets import get_secret, has_secret
from panoptes.store.views import source_label
from seed import Seed

# Stand-ins: the store keeps the certificate as text and never parses it.
CERT_A = "-----BEGIN CERTIFICATE-----\nfirst\n-----END CERTIFICATE-----\n"
CERT_B = "-----BEGIN CERTIFICATE-----\nsecond\n-----END CERTIFICATE-----\n"
ADDRESS = "192.0.2.20"
NOW = 1_800_000_000_000
LEARNING = NOW + 7 * 24 * 60 * 60 * 1000


async def _pending(engine: AsyncEngine, name: str = "media-box") -> tuple[int, str]:
    async with engine.begin() as conn:
        return await store.add_pending_host(conn, BOX, name, 7267, NOW)


async def _row(engine: AsyncEngine, source_id: int) -> sa.Row[tuple[object, ...]]:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.sources).where(schema.sources.c.id == source_id))
        ).one()


async def test_a_pending_host_has_no_address_no_certificate_and_a_sealed_token(
    engine: AsyncEngine,
) -> None:
    source_id, token = await _pending(engine)
    async with engine.connect() as conn:
        host = await store.host_config(conn, source_id)
        assert await get_secret(conn, BOX, store.agent_token_name(source_id)) == token
        assert await store.agent_hosts(conn) == []
    assert host == store.HostConfig(
        source_id, "media-box", None, 7267, None, enabled=False, paired=False
    )
    assert store.agent_token_name(source_id) == f"agent_token.{source_id}"
    # 32 random bytes in URL-safe base64, as the agent requires.
    assert len(token) == 43
    row = await _row(engine, source_id)
    assert row.kind == store.AGENT_KIND == "docker_agent"
    assert row.config == {"address": None, "port": 7267, "cert": None}
    assert token not in str(row.config)


async def test_each_pending_host_gets_a_token_of_its_own(engine: AsyncEngine) -> None:
    (_, first), (_, second) = await _pending(engine), await _pending(engine, "web-01")
    assert first != second


async def test_pinning_turns_the_host_on_and_starts_its_learning(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        assert await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW + 1, LEARNING)
    async with engine.connect() as conn:
        host = await store.host_config(conn, source_id)
        assert await store.agent_hosts(conn) == [host]
    assert host == store.HostConfig(
        source_id, "media-box", ADDRESS, 7267, CERT_A, enabled=True, paired=True
    )
    assert (await _row(engine, source_id)).learning_until_ms == LEARNING


async def test_pinning_again_keeps_learning_streams_and_issues(engine: AsyncEngine) -> None:
    source_id, token = await _pending(engine)
    async with engine.begin() as conn:
        await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW, LEARNING)
    seed = Seed(engine, NOW)
    await seed.issue(source_id, await seed.stream(source_id, "app"), "ERROR it broke")
    async with engine.begin() as conn:
        assert await store.pin_host(conn, source_id, "192.0.2.21", CERT_B, NOW + 10, NOW + 99)
    async with engine.connect() as conn:
        host = await store.host_config(conn, source_id)
        assert await get_secret(conn, BOX, store.agent_token_name(source_id)) == token
        assert len((await conn.execute(sa.select(schema.streams))).all()) == 1
        assert len((await conn.execute(sa.select(schema.issues))).all()) == 1
    assert host is not None and (host.address, host.cert) == ("192.0.2.21", CERT_B)
    assert (await _row(engine, source_id)).learning_until_ms == LEARNING


async def test_pinning_again_leaves_a_host_turned_off_off(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW, LEARNING)
    seed = Seed(engine, NOW)
    await seed.issue(source_id, await seed.stream(source_id, "app"), "ERROR it broke")
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source_id, False, NOW)
        await store.pin_host(conn, source_id, ADDRESS, CERT_B, NOW + 10, NOW + 99)
    async with engine.connect() as conn:
        host = await store.host_config(conn, source_id)
        assert await store.agent_hosts(conn) == []
        assert len((await conn.execute(sa.select(schema.streams))).all()) == 1
        assert len((await conn.execute(sa.select(schema.issues))).all()) == 1
    assert host == store.HostConfig(
        source_id, "media-box", ADDRESS, 7267, CERT_B, enabled=False, paired=True
    )
    assert (await _row(engine, source_id)).learning_until_ms == LEARNING


async def test_removing_a_host_takes_its_token(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        assert await store.remove_source(conn, source_id)
    async with engine.connect() as conn:
        assert not await has_secret(conn, store.agent_token_name(source_id))
        assert await store.host_config(conn, source_id) is None


async def test_only_a_host_is_read_as_one(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        local_id = await store.ensure_local_source(conn, None, NOW, NOW)
        assert not await store.pin_host(conn, local_id, ADDRESS, CERT_A, NOW, LEARNING)
        assert not await store.pin_host(conn, 999, ADDRESS, CERT_A, NOW, LEARNING)
        assert await store.host_config(conn, local_id) is None
        assert await store.host_config(conn, 999) is None
    assert (await _row(engine, local_id)).config == {}


async def test_a_malformed_row_reads_without_raising(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW, LEARNING)
    for config in ({"address": 7, "port": "x", "cert": ["no"]}, ["not", "an", "object"]):
        async with engine.begin() as conn:
            await conn.execute(
                sa.update(schema.sources)
                .where(schema.sources.c.id == source_id)
                .values(config=config)
            )
        async with engine.connect() as conn:
            host = await store.host_config(conn, source_id)
            assert await store.agent_hosts(conn) == [host]
        assert host == store.HostConfig(
            source_id, "media-box", None, None, None, enabled=True, paired=True
        )


def test_a_host_is_named_as_a_docker_source() -> None:
    assert source_label(store.AGENT_KIND, "media-box") == "docker · media-box"


async def test_a_removed_source_is_not_marked_unreachable(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        assert await store.mark_unreachable(conn, source_id, "Down.", NOW) == NOW
        assert await store.source_exists(conn, source_id)
        await store.remove_source(conn, source_id)
        assert await store.mark_unreachable(conn, source_id, "Down.", NOW) is None
        assert not await store.source_exists(conn, source_id)


async def test_turning_a_host_off_ends_its_period_out_of_reach_for_good(
    engine: AsyncEngine,
) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source_id, True, NOW - 1)
        await store.mark_unreachable(conn, source_id, "Down.", NOW)
        await store.set_source_enabled(conn, source_id, False, NOW + 10)
        await store.set_source_enabled(conn, source_id, True, NOW + 20)
        # Still out of reach since NOW by its own record, but not read between 10 and 20.
        assert await store.mark_unreachable(conn, source_id, "Down.", NOW + 30) == NOW
        await store.mark_reachable(conn, source_id, NOW + 40)
        rows = await conn.execute(
            sa.select(schema.outages.c.start_ms, schema.outages.c.end_ms).order_by(
                schema.outages.c.id
            )
        )
    assert [tuple(row) for row in rows] == [(NOW, NOW + 10), (NOW + 30, NOW + 40)]


async def test_a_pass_in_flight_does_not_open_a_period_for_a_host_turned_off(
    engine: AsyncEngine,
) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        await store.set_source_enabled(conn, source_id, True, NOW - 1)
        await store.mark_unreachable(conn, source_id, "Down.", NOW)
        await store.set_source_enabled(conn, source_id, False, NOW + 10)
        # The pass began before the host was turned off and finds it out of reach after.
        assert await store.mark_unreachable(conn, source_id, "Down.", NOW + 20) == NOW
        rows = await conn.execute(sa.select(schema.outages.c.start_ms, schema.outages.c.end_ms))
    assert [tuple(row) for row in rows] == [(NOW, NOW + 10)]


async def test_a_host_and_a_home_assistant_source_keep_the_network_they_are_added_with(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        host_id, _ = await store.add_pending_host(conn, BOX, "db-1", 7267, NOW, network="Office")
        plain_id, _ = await store.add_pending_host(conn, BOX, "db-2", 7267, NOW)
        ha_id = await store.add_home_assistant_source(
            conn,
            BOX,
            name="ha-frontdesk",
            url="http://192.0.2.10:8123",
            token="test-token-not-real",  # noqa: S106
            now_ms=NOW,
            network="Warehouse",
        )
    assert (await _row(engine, host_id)).network == "Office"
    assert (await _row(engine, plain_id)).network is None
    assert (await _row(engine, ha_id)).network == "Warehouse"


async def test_the_network_is_set_and_cleared_and_a_pin_keeps_it(engine: AsyncEngine) -> None:
    source_id, _ = await _pending(engine)
    async with engine.begin() as conn:
        await store.set_source_network(conn, source_id, "Office")
        assert await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW + 1, LEARNING)
        assert await store.pin_host(conn, source_id, ADDRESS, CERT_B, NOW + 2, LEARNING)
    assert (await _row(engine, source_id)).network == "Office"
    async with engine.begin() as conn:
        await store.set_source_network(conn, source_id, None)
    assert (await _row(engine, source_id)).network is None


async def _restored(engine: AsyncEngine, restore_enabled: bool) -> int:
    async with engine.begin() as conn:
        return await store.add_restored_source(
            conn,
            BOX,
            kind=store.AGENT_KIND,
            name="media-box",
            network=None,
            config={"port": 7267},
            restore_enabled=restore_enabled,
            now_ms=NOW,
            learning_until_ms=LEARNING,
        )


async def test_first_pin_keeps_restored_off_host_off(engine: AsyncEngine) -> None:
    source_id = await _restored(engine, False)
    async with engine.begin() as conn:
        assert await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW + 1, LEARNING)
    row = await _row(engine, source_id)
    assert (row.enabled, row.restore_enabled, row.learning_until_ms) == (False, None, LEARNING)
    async with engine.connect() as conn:
        assert await store.agent_hosts(conn) == []


async def test_first_pin_turns_restored_on_host_on(engine: AsyncEngine) -> None:
    source_id = await _restored(engine, True)
    async with engine.begin() as conn:
        assert await store.pin_host(conn, source_id, ADDRESS, CERT_A, NOW + 1, LEARNING)
    row = await _row(engine, source_id)
    assert (row.enabled, row.restore_enabled) == (True, None)
