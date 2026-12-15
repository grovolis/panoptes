"""Restoring an exported configuration into a fresh hub: everything written in one transaction or
nothing, what still needs a secret, the wizard's routes and the command."""

import asyncio
import dataclasses
import logging
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_learning_forgetting import listed

from accounts import SECRET_KEY, Owner, csrf_headers, sign_in
from panoptes.api import guard
from panoptes.api.hosts import PORT
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.learning import alone
from panoptes.rebuild.document import (
    ALREADY_IN_USE,
    FACT_PLACE,
    MAX_FILE_BYTES,
    QUIET_MINUTES,
    QUIET_START,
    UNKNOWN_HOST,
    ChannelEntry,
    Document,
    DocumentRefused,
    FactEntry,
    HostEntry,
    Problem,
    QuietEntry,
    RoutineEntry,
    RuleEntry,
    StreamEntry,
    read_document,
    write_document,
)
from panoptes.rebuild.export import export_document
from panoptes.rebuild.restore import (
    Need,
    NotFresh,
    RestoreSummary,
    is_fresh,
    needs,
    restore,
)
from panoptes.store import facts as fact_store
from panoptes.store import pipeline as store
from panoptes.store.auth import SETUP_COMPLETED_KEY
from panoptes.store.heartbeat import store_url
from panoptes.store.model import get_model_settings, key_name
from panoptes.store.notify import (
    NAME_TAKEN,
    Assignment,
    add_channel,
    get_notification_settings,
    list_channels,
    replace_address,
)
from panoptes.store.secrets import has_secret, put_secret
from panoptes.store.settings import InvalidSettings, get_pipeline_settings
from seed import Seed

NOW = 1_800_000_000_000
DAY = 24 * 60 * 60 * 1000
WEBHOOK = "json://hooks.example.test/synthetic-restore-0001"


def everything() -> Document:
    document = Document(
        pipeline={
            "interval_seconds": 600,
            "ha_expected_offline_label": "away",
        },
        model={
            "triage": {"preset": "anthropic"},
            "digest": {"preset": "anthropic"},
            "privacy": "strict",
        },
        notifications={"alerts_per_hour": 9, "digest_time": "07:30"},
        hosts=(
            HostEntry("docker_local", "dockerhost", False, "Rack", None, None, None),
            HostEntry("docker_agent", "Kitchen Pi", True, "Home", "192.0.2.10", 7268, None),
            HostEntry(
                "home_assistant", "House", True, "Home", None, None, "https://ha.example.test:8123"
            ),
        ),
        streams=(
            StreamEntry("dockerhost", "name:app", "alert"),
            StreamEntry("Kitchen Pi", "name:grafana", "digest"),
        ),
        channels=(
            ChannelEntry("Phone", "apprise", True, False, True, True),
            ChannelEntry("Mail", "email", False, True, False, False),
        ),
        rules=(
            RuleEntry("regex", None, None, r"health ?check", None),
            RuleEntry("title", "dockerhost", "name:app", "ERROR job <n> failed", "Known"),
            RuleEntry("regex", "dockerhost", "name:app", r"cache miss", None),
            RuleEntry("stream", "Kitchen Pi", "name:watchtower", "", "Noisy"),
        ),
        heartbeat=True,
    )
    # Through the file and back, so that every test restores what a file can say.
    return read_document(text_of(document))


SUMMARY = {"hosts": 2, "streams": 2, "channels": 2, "rules": 2, "left_out": 3}
ADDRESSES = [
    {"what": "Docker host Kitchen Pi", "address": "192.0.2.10"},
    {"what": "Home Assistant House", "address": "https://ha.example.test:8123"},
]


def text_of(document: Document) -> str:
    return write_document(document, exported=date(2027, 1, 15), version="9.9.9")


async def restored(engine: AsyncEngine, box: SecretBox, document: Document) -> RestoreSummary:
    async with engine.connect() as conn, conn.begin():
        return await restore(conn, box, document, NOW)


_TABLES = (
    schema.settings,
    schema.sources,
    schema.streams,
    schema.pending_streams,
    schema.ignore_rules,
    schema.quiet_hours,
    schema.facts,
    schema.channels,
    schema.secrets,
    schema.issues,
)


async def snapshot(engine: AsyncEngine) -> dict[str, list[tuple[Any, ...]]]:
    held: dict[str, list[tuple[Any, ...]]] = {}
    async with engine.connect() as conn:
        for table in _TABLES:
            rows = await conn.execute(select(table))
            held[table.name] = sorted((tuple(row) for row in rows), key=repr)
    return held


async def local_source(engine: AsyncEngine) -> int:
    return await Seed(engine, NOW).source("dockerhost")


async def source_rows(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.sources).order_by(schema.sources.c.id))
        return {row.name: row for row in rows}


async def pending(engine: AsyncEngine) -> dict[tuple[int, str], tuple[str | None, list[Any]]]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.pending_streams))
        return {(row.source_id, row.key): (row.pin, row.rules) for row in rows}


async def setting(engine: AsyncEngine, key: str) -> object:
    async with engine.connect() as conn:
        found = await conn.execute(
            select(schema.settings.c.value).where(schema.settings.c.key == key)
        )
        return found.scalar()


# --- the store ---------------------------------------------------------------------------------


async def test_restore_writes_everything(engine: AsyncEngine, box: SecretBox) -> None:
    local_id = await local_source(engine)
    summary = await restored(engine, box, everything())
    assert summary == RestoreSummary(hosts=3, streams=3, channels=2, rules=4, left_out=0)

    async with engine.connect() as conn:
        pipeline = await get_pipeline_settings(conn)
        model = await get_model_settings(conn)
        notifications = await get_notification_settings(conn)
        channels = await list_channels(conn)
        rules = list(await conn.execute(select(schema.ignore_rules)))
    assert pipeline.interval_seconds == 600
    assert pipeline.ha_expected_offline_label == "away"
    # The file says nothing of it, as one written before the setting was: the default.
    assert pipeline.keep_gone_days == 7
    assert (model.privacy, model.triage.preset, model.digest.preset) == (
        "strict",
        "anthropic",
        "anthropic",
    )
    assert (notifications.alerts_per_hour, notifications.digest_time) == (9, "07:30")

    rows = await source_rows(engine)
    local, agent, house = rows["dockerhost"], rows["Kitchen Pi"], rows["House"]
    assert local.id == local_id
    assert (local.enabled, local.network) == (False, "Rack")
    assert agent.kind == store.AGENT_KIND
    assert (agent.network, agent.enabled, agent.restore_enabled) == ("Home", False, True)
    assert agent.config["port"] == 7268
    assert agent.config["address"] == "192.0.2.10"
    assert agent.config["cert"] is None
    assert house.kind == store.HA_KIND
    assert house.config == {"url": "https://ha.example.test:8123"}
    assert (house.network, house.enabled, house.restore_enabled) == ("Home", False, True)
    # Restored hosts have their first read when the owner turns them on and a pass reads them.
    assert house.first_read_ms is None

    assert await pending(engine) == {
        (local_id, "name:app"): (
            "alert",
            [
                {"kind": "title", "value": "ERROR job <n> failed", "note": "Known"},
                {"kind": "regex", "value": "cache miss", "note": None},
            ],
        ),
        (agent.id, "name:grafana"): ("digest", []),
        (agent.id, "name:watchtower"): (None, [{"kind": "stream", "value": "", "note": "Noisy"}]),
    }
    assert [(r.kind, r.stream_id, r.value) for r in rules] == [("regex", None, r"health ?check")]
    assert [(c.name, c.kind, c.enabled) for c in channels] == [
        ("Phone", "apprise", False),
        ("Mail", "email", False),
    ]
    assert await setting(engine, "import.done_ms") == NOW
    assert await setting(engine, "import.heartbeat") is True


async def test_the_days_a_gone_container_is_remembered_survive_export_and_restore(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await local_source(engine)
    document = everything()
    written = replace(document, pipeline=document.pipeline | {"keep_gone_days": 14})
    await restored(engine, box, read_document(text_of(written)))
    async with engine.connect() as conn:
        assert (await get_pipeline_settings(conn)).keep_gone_days == 14
        again, _ = await export_document(conn)
    assert read_document(text_of(again)).pipeline["keep_gone_days"] == 14


async def test_restored_items_are_off_and_listed_in_needs(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await local_source(engine)
    await restored(engine, box, everything())
    rows = await source_rows(engine)
    async with engine.connect() as conn:
        channels = {c.name: c for c in await list_channels(conn)}
        # The host's new token is sealed, since the old one went with the old hub.
        assert await has_secret(conn, store.agent_token_name(rows["Kitchen Pi"].id))
        assert not await has_secret(conn, store.ha_token_name(rows["House"].id))
        assert not await is_fresh(conn)
        found = await needs(conn)
    assert all(not c.enabled for c in channels.values())
    assert found == [
        # Where each secret would go, which the file chose and the owner checks.
        Need("model_key", None, "Anthropic", "anthropic", None, None, "https://api.anthropic.com"),
        Need("channel", channels["Phone"].id, "Phone", None, "apprise", True),
        Need("channel", channels["Mail"].id, "Mail", None, "email", False),
        Need(
            "home_assistant",
            rows["House"].id,
            "House",
            None,
            None,
            True,
            "https://ha.example.test:8123",
        ),
        Need("heartbeat", None, "Heartbeat", None, None, None),
        Need("host", rows["Kitchen Pi"].id, "Kitchen Pi", None, None, None, "192.0.2.10"),
    ]

    # Each need goes once its secret is given, and a channel given its address turns on as the
    # file had it.
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("anthropic"), "synthetic-key-0001", NOW)
        await replace_address(conn, box, channels["Phone"].id, WEBHOOK, NOW)
        await store.replace_ha_token(conn, box, rows["House"].id, "synthetic-token-0002", NOW)
        await store_url(conn, box, "https://monitor.example.test/ping/0003", NOW)
        await store.pin_host(conn, rows["Kitchen Pi"].id, "192.0.2.10", "PEM", NOW)
    async with engine.connect() as conn:
        assert await needs(conn) == [
            Need("channel", channels["Mail"].id, "Mail", None, "email", False)
        ]
        assert {c.name: c.enabled for c in await list_channels(conn)} == {
            "Phone": True,
            "Mail": False,
        }


async def test_two_home_assistants_are_restored_each_with_its_own_need(
    engine: AsyncEngine, box: SecretBox
) -> None:
    cabin = HostEntry(
        "home_assistant", "Cabin", False, None, None, None, "http://cabin.example.test:8123"
    )
    document = everything()
    document = replace(document, hosts=(*document.hosts, cabin))
    await local_source(engine)
    await restored(engine, box, document)
    rows = await source_rows(engine)
    async with engine.connect() as conn:
        found = [n for n in await needs(conn) if n.kind == "home_assistant"]
        again, _ = await export_document(conn)
    assert [(n.id, n.name, n.turns_on, n.address) for n in found] == [
        (rows["House"].id, "House", True, "https://ha.example.test:8123"),
        (rows["Cabin"].id, "Cabin", False, "http://cabin.example.test:8123"),
    ]
    assert [(h.name, h.url) for h in again.hosts if h.kind == "home_assistant"] == [
        ("House", "https://ha.example.test:8123"),
        ("Cabin", "http://cabin.example.test:8123"),
    ]
    # A token turns on only the instance it was typed for, as its file had it.
    async with engine.begin() as conn:
        await store.replace_ha_token(conn, box, rows["House"].id, "synthetic-token-0002", NOW)
    rows = await source_rows(engine)
    assert (rows["House"].enabled, rows["Cabin"].enabled) == (True, False)


async def test_a_preset_without_a_key_is_not_a_need(engine: AsyncEngine, box: SecretBox) -> None:
    document = replace(
        everything(),
        model={
            "triage": {"preset": "ollama", "model": "synthetic"},
            "digest": {"preset": "openai"},
        },
        heartbeat=False,
    )
    await restored(engine, box, read_document(text_of(document)))
    async with engine.connect() as conn:
        found = await needs(conn)
    assert [(n.kind, n.preset) for n in found if n.kind in ("model_key", "heartbeat")] == [
        ("model_key", "openai")
    ]


async def test_restore_is_all_or_nothing(engine: AsyncEngine, box: SecretBox) -> None:
    await local_source(engine)
    before = await snapshot(engine)
    calls = 0

    async def second_clashes(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise InvalidSettings({"name": NAME_TAKEN})
        return await add_channel(*args, **kwargs)

    with (
        patch("panoptes.rebuild.restore.add_channel", second_clashes),
        pytest.raises(DocumentRefused) as caught,
    ):
        await restored(engine, box, everything())
    assert caught.value.problems == (Problem("channels[1].name", NAME_TAKEN),)
    assert await snapshot(engine) == before
    assert await setting(engine, "import.done_ms") is None


async def test_restore_twice_refused_in_the_store(engine: AsyncEngine, box: SecretBox) -> None:
    await restored(engine, box, everything())
    before = await snapshot(engine)
    with pytest.raises(NotFresh):
        await restored(engine, box, everything())
    assert await snapshot(engine) == before


async def test_restore_onto_existing_local_streams(engine: AsyncEngine, box: SecretBox) -> None:
    seed = Seed(engine, NOW)
    local_id = await local_source(engine)
    app_stream = await seed.stream(local_id, "app")
    cache_issue = await seed.issue(local_id, app_stream, "WARN cache miss <n>")
    other_issue = await seed.issue(local_id, app_stream, "ERROR disk <n> full")
    read_before = (await source_rows(engine))["dockerhost"].first_read_ms

    await restored(engine, box, everything())

    async with engine.connect() as conn:
        stream = (
            await conn.execute(select(schema.streams).where(schema.streams.c.id == app_stream))
        ).one()
        rules = list(
            await conn.execute(
                select(schema.ignore_rules).where(schema.ignore_rules.c.stream_id == app_stream)
            )
        )
        statuses = dict(
            (
                await conn.execute(
                    select(schema.issues.c.id, schema.issues.c.status).where(
                        schema.issues.c.id.in_([cache_issue, other_issue])
                    )
                )
            ).all()
        )
        streams = list(await conn.execute(select(schema.streams.c.id)))
    assert stream.pin == "alert"
    assert sorted((r.kind, r.value, r.note) for r in rules) == [
        ("regex", "cache miss", None),
        ("title", "ERROR job <n> failed", "Known"),
    ]
    # The rule resolved what it ignores, as the rules page does.
    assert statuses == {cache_issue: "resolved", other_issue: "untriaged"}
    assert (local_id, "name:app") not in await pending(engine)
    assert len(streams) == 1
    assert (await source_rows(engine))["dockerhost"].first_read_ms == read_before


SUNDAY_NIGHT = QuietEntry(("sun",), "01:30", 120)
WEEKDAY_NIGHTS = QuietEntry(("mon", "tue", "wed", "thu", "fri"), "23:45", 1440)
EVERY_DAY = QuietEntry(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), "03:00", 60)


def with_quiet_hours() -> Document:
    """The file with hours on the local and the agent host, on a stream of the local host, and on
    a stream of the agent host that nothing else in the file names."""
    document = everything()
    hosts = tuple(
        replace(h, quiet_hours=(EVERY_DAY,)) if h.kind != "home_assistant" else h
        for h in document.hosts
    )
    streams = (
        replace(document.streams[0], quiet_hours=(SUNDAY_NIGHT, WEEKDAY_NIGHTS)),
        document.streams[1],
        StreamEntry("Kitchen Pi", "name:only-hours", None, (SUNDAY_NIGHT,)),
    )
    return read_document(text_of(replace(document, hosts=hosts, streams=streams)))


async def quiet_rows(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.quiet_hours).order_by(schema.quiet_hours.c.id))
        return [
            (
                r.source_id,
                r.stream_id,
                r.weekdays,
                r.start_minute,
                r.minutes,
                r.created_ms,
                r.origin,
            )
            for r in rows
        ]


async def test_restore_makes_quiet_hours_the_owners_and_holds_those_of_unlisted_streams(
    engine: AsyncEngine, box: SecretBox
) -> None:
    local_id = await local_source(engine)
    app_stream = await Seed(engine, NOW).stream(local_id, "app")
    await restored(engine, box, with_quiet_hours())
    agent_id = (await source_rows(engine))["Kitchen Pi"].id

    # The stream the hub already lists takes its hours at once, and the others wait.
    assert await quiet_rows(engine) == [
        (local_id, None, 0b1111111, 180, 60, NOW, "owner"),
        (agent_id, None, 0b1111111, 180, 60, NOW, "owner"),
        (None, app_stream, 1 << 6, 90, 120, NOW, "owner"),
        (None, app_stream, 0b0011111, 23 * 60 + 45, 1440, NOW, "owner"),
    ]
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.pending_streams))
        held = {(r.source_id, r.key): r.quiet_hours for r in rows}
    assert held == {
        (agent_id, "name:grafana"): [],
        (agent_id, "name:only-hours"): [{"weekdays": 1 << 6, "start_minute": 90, "minutes": 120}],
        (agent_id, "name:watchtower"): [],
    }


@pytest.mark.parametrize("listed", [True, False])
async def test_quiet_hours_survive_export_and_restore(
    engine: AsyncEngine, box: SecretBox, listed: bool
) -> None:
    local_id = await local_source(engine)
    if listed:
        await Seed(engine, NOW).stream(local_id, "app")
    document = with_quiet_hours()
    await restored(engine, box, document)
    async with engine.connect() as conn:
        again, _ = await export_document(conn)
    assert {h.name: h.quiet_hours for h in again.hosts} == {
        h.name: h.quiet_hours for h in document.hosts
    }
    assert {(s.host, s.key): s.quiet_hours for s in again.streams if s.quiet_hours} == {
        (s.host, s.key): s.quiet_hours for s in document.streams if s.quiet_hours
    }


HUB_FACT = FactEntry(None, None, "The nightly backup warns on purpose.")
PI_FACT = FactEntry("Kitchen Pi", None, "This host reboots on Sunday.")
APP_FACT = FactEntry("dockerhost", "name:app", "The app logs a warning on every start.")
LOCAL_FACT = FactEntry("dockerhost", None, "The NAS spins its disks down at night.")
LATER_FACT = FactEntry("Kitchen Pi", "name:later", "Later starts slowly.")
LATER_TWO = FactEntry("Kitchen Pi", "name:later", "Later is rebuilt on Fridays.")


def with_facts() -> Document:
    return read_document(
        text_of(
            replace(
                everything(),
                facts=(HUB_FACT, PI_FACT, APP_FACT, LOCAL_FACT, LATER_FACT, LATER_TWO),
            )
        )
    )


async def fact_rows(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        return [
            (f.source_id, f.stream_id, f.text, f.origin, f.created_ms, f.suggestion_id)
            for f in await fact_store.all_facts(conn)
        ]


async def test_restore_makes_facts_the_owners_and_holds_those_of_unlisted_streams(
    engine: AsyncEngine, box: SecretBox
) -> None:
    local_id = await local_source(engine)
    app_stream = await Seed(engine, NOW).stream(local_id, "app")
    await restored(engine, box, with_facts())
    agent_id = (await source_rows(engine))["Kitchen Pi"].id

    # The stream the hub already lists takes its fact at once, and the others wait.
    assert await fact_rows(engine) == [
        (None, None, HUB_FACT.text, "owner", NOW, None),
        (agent_id, None, PI_FACT.text, "owner", NOW, None),
        (local_id, None, LOCAL_FACT.text, "owner", NOW, None),
        (local_id, app_stream, APP_FACT.text, "owner", NOW, None),
    ]
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.pending_streams))
        held = {(r.source_id, r.key): r.facts for r in rows}
    assert held == {
        (agent_id, "name:grafana"): [],
        (agent_id, "name:later"): [LATER_FACT.text, LATER_TWO.text],
        (agent_id, "name:watchtower"): [],
    }


async def test_a_stream_gets_its_held_facts_as_the_owners_when_first_listed(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await local_source(engine)
    await restored(engine, box, with_facts())
    agent_id = (await source_rows(engine))["Kitchen Pi"].id
    async with engine.begin() as conn:
        stream_id = await store.save_stream(conn, agent_id, *listed("later"), NOW + 5)
        again = await fact_store.listing(conn)
    assert [(n.scope, n.name, n.fact.text, n.fact.origin, n.fact.created_ms) for n in again][
        -2:
    ] == [
        ("stream", "later", LATER_FACT.text, "owner", NOW + 5),
        ("stream", "later", LATER_TWO.text, "owner", NOW + 5),
    ]
    assert {n.fact.stream_id for n in again if n.scope == "stream"} >= {stream_id}
    async with engine.connect() as conn:
        assert not await store.has_pending_stream(conn, agent_id, "name:later")


@pytest.mark.parametrize("listed", [True, False])
async def test_facts_survive_export_and_restore(
    engine: AsyncEngine, box: SecretBox, listed: bool
) -> None:
    local_id = await local_source(engine)
    if listed:
        await Seed(engine, NOW).stream(local_id, "app")
    document = with_facts()
    await restored(engine, box, document)
    async with engine.connect() as conn:
        again, _ = await export_document(conn)
    assert set(again.facts) == set(document.facts)
    assert {(s.host, s.key) for s in again.streams} >= {
        ("dockerhost", "name:app"),
        ("Kitchen Pi", "name:later"),
    }


async def test_facts_on_a_host_left_out_are_counted_with_it(
    engine: AsyncEngine, box: SecretBox
) -> None:
    summary = await restored(engine, box, with_facts())
    # The three the file's local host already had; its two facts, the host's own and its
    # stream's, add two more. The hub's fact and the agent's stay.
    assert summary.left_out == 5
    assert [row[2] for row in await fact_rows(engine)] == [HUB_FACT.text, PI_FACT.text]


async def test_a_pending_fact_that_no_longer_fits_is_dropped_when_the_stream_is_listed(
    engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    # The hub's fact and the agent's are all that is written, so room is left for one.
    await restored(engine, box, with_facts())
    agent_id = (await source_rows(engine))["Kitchen Pi"].id
    async with engine.begin() as conn:
        for number in range(fact_store.MAX_FACTS - 3):
            await fact_store.add(conn, text=f"Filler fact {number}.", now_ms=NOW)
        with caplog.at_level(logging.DEBUG, logger="panoptes"):
            stream_id = await store.save_stream(conn, agent_id, *listed("later"), NOW + 5)
        held = [
            n.fact.text for n in await fact_store.listing(conn) if n.fact.stream_id == stream_id
        ]
    assert held == [LATER_FACT.text]
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("panoptes")]
    assert logged == ["Left out 1 fact a restore held for a stream, as it no longer fitted."]
    assert LATER_TWO.text not in caplog.text


async def test_quiet_hours_on_a_host_left_out_are_counted_with_it(
    engine: AsyncEngine, box: SecretBox
) -> None:
    summary = await restored(engine, box, with_quiet_hours())
    # The three the file's local host already had, and its one set of hours; the hours of its
    # stream go with the stream.
    assert summary.left_out == 4
    agent_id = (await source_rows(engine))["Kitchen Pi"].id
    assert [(row[0], row[6]) for row in await quiet_rows(engine)] == [(agent_id, "owner")]


async def test_local_host_left_out_without_local_row(engine: AsyncEngine, box: SecretBox) -> None:
    summary = await restored(engine, box, everything())
    assert summary == RestoreSummary(hosts=2, streams=2, channels=2, rules=2, left_out=3)
    rows = await source_rows(engine)
    assert set(rows) == {"Kitchen Pi", "House"}
    agent_id = rows["Kitchen Pi"].id
    assert set(await pending(engine)) == {(agent_id, "name:grafana"), (agent_id, "name:watchtower")}


async def test_is_fresh(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.connect() as conn:
        assert await is_fresh(conn)
    await local_source(engine)
    async with engine.connect() as conn:
        # The local Docker always exists, so it does not count.
        assert await is_fresh(conn)
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("openai"), "synthetic-key-0004", NOW)
    async with engine.connect() as conn:
        assert not await is_fresh(conn)


# --- the routes --------------------------------------------------------------------------------

CHECK = "/api/setup/restore/check"
RESTORE = "/api/setup/restore"
NEEDS = "/api/setup/restore/needs"


async def unfinish_setup(engine: AsyncEngine) -> None:
    # The `account` fixture leaves setup finished; a restore comes after the account and before
    # the wizard is finished.
    async with engine.begin() as conn:
        await conn.execute(
            delete(schema.settings).where(schema.settings.c.key == SETUP_COMPLETED_KEY)
        )


@pytest.fixture
async def mid_setup(client: AsyncClient, account: Owner, engine: AsyncEngine) -> AsyncClient:
    await unfinish_setup(engine)
    assert (await sign_in(client, account)).status_code == 200
    return client


async def post(client: AsyncClient, path: str, body: object) -> Any:
    return await client.post(path, json=body, headers=await csrf_headers(client))


async def test_restore_routes_need_a_session(client: AsyncClient, engine: AsyncEngine) -> None:
    for path in (CHECK, RESTORE):
        assert (await post(client, path, {"text": ""})).status_code == 401
    assert (await client.get(NEEDS)).status_code == 401


async def test_the_check_names_every_address_the_file_chooses(
    mid_setup: AsyncClient,
) -> None:
    document = everything()
    model = {
        **document.model,
        "triage": {"preset": "custom", "model": "m", "base_url": "https://llm.example.test"},
    }
    notifications = {**document.notifications, "base_url": "https://hub.example.test"}
    chosen = dataclasses.replace(document, model=model, notifications=notifications)
    r = await post(mid_setup, CHECK, {"text": text_of(chosen)})
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["addresses"] == [
        {"what": "Triage model", "address": "https://llm.example.test"},
        {"what": "Links in notifications", "address": "https://hub.example.test"},
        *ADDRESSES,
    ]


async def test_restore_routes_check_writes_nothing(
    mid_setup: AsyncClient, engine: AsyncEngine
) -> None:
    before = await snapshot(engine)
    r = await post(mid_setup, CHECK, {"text": text_of(everything())})
    assert r.status_code == 200, r.text
    assert r.json() == {"summary": {**SUMMARY, "addresses": ADDRESSES}}
    assert await snapshot(engine) == before


async def test_restore_route_writes_and_lists_needs(
    mid_setup: AsyncClient, app: FastAPI, engine: AsyncEngine
) -> None:
    changed: list[int] = []

    async def record(source_id: int) -> None:
        changed.append(source_id)

    app.state.live_sources.changed = record
    r = await post(mid_setup, RESTORE, {"text": text_of(everything())})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"] == {**SUMMARY, "addresses": ADDRESSES}
    rows = await source_rows(engine)
    assert sorted(changed) == sorted(row.id for row in rows.values())
    kinds = [(n["kind"], n["name"], n["turns_on"]) for n in body["needs"]]
    assert kinds == [
        ("model_key", "Anthropic", None),
        ("channel", "Phone", True),
        ("channel", "Mail", False),
        ("home_assistant", "House", True),
        ("heartbeat", "Heartbeat", None),
        ("host", "Kitchen Pi", None),
    ]
    assert set(body["needs"][1]) == {
        "kind",
        "id",
        "name",
        "preset",
        "channel_kind",
        "turns_on",
        "address",
    }

    r = await mid_setup.get(NEEDS)
    assert r.status_code == 200
    assert r.json() == {"needs": body["needs"]}


async def test_restore_route_refuses_bad_quiet_hours_and_writes_nothing(
    mid_setup: AsyncClient, engine: AsyncEngine
) -> None:
    text = text_of(with_quiet_hours())
    text = text.replace("start: 01:30", "start: '25:00'").replace("minutes: 60", "minutes: 5")
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(mid_setup, path, {"text": text})
        assert r.status_code == 422, r.text
        assert [(p["place"], p["sentence"]) for p in r.json()["problems"]] == [
            ("hosts[0].quiet_hours[0].minutes", QUIET_MINUTES),
            ("hosts[1].quiet_hours[0].minutes", QUIET_MINUTES),
            ("streams[0].quiet_hours[0].start", QUIET_START),
            ("streams[2].quiet_hours[0].start", QUIET_START),
        ]
    assert await snapshot(engine) == before


async def test_restore_route_refuses_bad_facts_and_writes_nothing(
    mid_setup: AsyncClient, engine: AsyncEngine
) -> None:
    data = yaml.safe_load(text_of(with_facts()))
    data["facts"] = [
        {"host": None, "stream": "name:app", "text": "No host."},
        {"host": "Nowhere", "stream": None, "text": "Unknown host."},
        {"host": None, "stream": None, "text": ""},
        {"host": None, "stream": None, "text": "x" * 301},
        {"host": None, "stream": None, "text": "password=hunter2hunter2"},
    ]
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(mid_setup, path, {"text": yaml.safe_dump(data, sort_keys=False)})
        assert r.status_code == 422, r.text
        assert [(p["place"], p["sentence"]) for p in r.json()["problems"]] == [
            ("facts[0]", FACT_PLACE),
            ("facts[1].host", UNKNOWN_HOST),
            ("facts[2].text", fact_store.EMPTY),
            ("facts[3].text", fact_store.TOO_LONG),
            ("facts[4].text", fact_store.HOLDS_SECRET),
        ]
        assert "hunter2" not in r.text
    assert await snapshot(engine) == before


async def test_restore_route_refusal_lists_places(
    mid_setup: AsyncClient, engine: AsyncEngine
) -> None:
    secret = "ghp_" + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"
    text = text_of(everything())
    text = text.replace("port: 7268", f"port: {secret!r}")
    text = text.replace("name: Phone", f"name: {secret}")
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(mid_setup, path, {"text": text})
        assert r.status_code == 422, r.text
        problems = r.json()["problems"]
        assert [p["place"] for p in problems] == ["hosts[1].port", "channels[0].name"]
        assert secret not in r.text
    assert await snapshot(engine) == before


async def test_second_restore_refused(mid_setup: AsyncClient, engine: AsyncEngine) -> None:
    assert (await post(mid_setup, RESTORE, {"text": text_of(everything())})).status_code == 200
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(mid_setup, path, {"text": text_of(everything())})
        assert (r.status_code, r.json()) == (409, {"detail": ALREADY_IN_USE})
    assert await snapshot(engine) == before
    # The secrets step still reads what is left after a reload.
    assert (await mid_setup.get(NEEDS)).status_code == 200


async def test_restore_after_a_channel_added_refused(
    mid_setup: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await add_channel(
            conn,
            box,
            name="By hand",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=False),
            url=WEBHOOK,
            now_ms=NOW,
        )
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(mid_setup, path, {"text": text_of(everything())})
        assert (r.status_code, r.json()) == (409, {"detail": ALREADY_IN_USE})
    assert await snapshot(engine) == before


async def test_restore_after_setup_finished_refused(
    client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    before = await snapshot(engine)
    for path in (CHECK, RESTORE):
        r = await post(client, path, {"text": text_of(everything())})
        assert (r.status_code, r.json()) == (409, {"detail": ALREADY_IN_USE})
    r = await client.get(NEEDS)
    assert (r.status_code, r.json()) == (409, {"detail": ALREADY_IN_USE})
    assert await snapshot(engine) == before


async def test_restore_body_up_to_limit_accepted_and_over_refused(
    mid_setup: AsyncClient,
) -> None:
    # A file near the limit, padded with a comment, is far above every other route's limit.
    padding = "# " + "x" * (MAX_FILE_BYTES - 50_000) + "\n"
    r = await post(mid_setup, CHECK, {"text": padding + text_of(everything())})
    assert r.status_code == 200, r.text[:200]
    over = {"text": "x" * (MAX_FILE_BYTES + 65_536)}
    for path in (CHECK, RESTORE):
        assert (await post(mid_setup, path, over)).status_code == 413
    # Every other route keeps its own limit.
    r = await post(mid_setup, "/api/setup/docker", {"watch": True, "pad": "x" * 70_000})
    assert r.status_code == 413


def test_the_guard_bounds_a_restore_by_the_file_limit() -> None:
    assert guard.RESTORE_BODY_BYTES == MAX_FILE_BYTES + guard.MAX_BODY_BYTES


# --- the command -------------------------------------------------------------------------------


@pytest.fixture
def data_dir(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.setenv("PANOPTES_SECRET_KEY", SECRET_KEY)
    return settings.data_dir


async def test_import_config_command(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text_of(everything()))
    capsys.readouterr()
    code = await asyncio.to_thread(main, ["import-config", str(path)])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert out.out.splitlines() == [
        "Restored 2 hosts, 2 streams, 2 channels and 2 rules; 3 were left out, since this hub "
        "watches no local Docker host.",
        "Still needs a secret: the Anthropic key; channel Phone; channel Mail; Home Assistant "
        "House; the heartbeat. Waiting for pairing: Kitchen Pi.",
    ]

    code = await asyncio.to_thread(main, ["import-config", str(path)])
    out = capsys.readouterr()
    assert code == 1
    assert out.err == ALREADY_IN_USE + "\n"


async def test_import_config_command_lists_each_problem(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text_of(everything()).replace("port: 7268", "port: 0"))
    capsys.readouterr()
    code = await asyncio.to_thread(main, ["import-config", str(path)])
    out = capsys.readouterr()
    assert code == 1
    assert out.err.splitlines() == [f"hosts[1].port: {PORT}"]


async def test_import_config_command_refuses_a_large_file_unread(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes(b"#" * (MAX_FILE_BYTES + 1))
    capsys.readouterr()
    with patch.object(Path, "open", side_effect=AssertionError("opened")):
        code = await asyncio.to_thread(main, ["import-config", str(path)])
    out = capsys.readouterr()
    assert code == 1
    assert out.err == "file: The file is larger than 1 MiB.\n"


NIGHTLY = RoutineEntry(
    "Nightly backup",
    1440,
    ("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
    "19:10",
    10,
    40,
    "alert",
)
HOURLY = RoutineEntry(
    "WAL archive", 60, ("mon", "tue", "wed", "thu", "fri", "sat", "sun"), "00:05", 2, 2, "digest"
)


def with_routines() -> Document:
    """The file with a routine on a stream of the local host and on a stream of the agent host
    that nothing else in the file names."""
    document = everything()
    streams = (
        replace(document.streams[0], routines=(NIGHTLY,)),
        document.streams[1],
        StreamEntry("Kitchen Pi", "name:wal", None, (), (HOURLY,)),
    )
    return read_document(text_of(replace(document, streams=streams)))


async def routine_rows(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(schema.routines).order_by(schema.routines.c.id))
        return [
            (
                r.stream_id,
                r.name,
                r.period_minutes,
                r.weekdays,
                r.phase_minute,
                r.tolerance_minutes,
                r.usual_minutes,
                r.on_miss,
                r.origin,
                r.judged_ms,
            )
            for r in rows
        ]


async def test_restore_watches_routines_from_now_and_holds_those_of_unlisted_streams(
    engine: AsyncEngine, box: SecretBox
) -> None:
    local_id = await local_source(engine)
    app_stream = await Seed(engine, NOW).stream(local_id, "app")
    await restored(engine, box, with_routines())
    assert await routine_rows(engine) == [
        (app_stream, "Nightly backup", 1440, 0b1111111, 19 * 60 + 10, 10, 40, "alert", "owner", NOW)
    ]
    agent_id = (await source_rows(engine))["Kitchen Pi"].id
    async with engine.begin() as conn:
        stream_id = await store.save_stream(conn, agent_id, *listed("wal"), NOW + 5)
    rows = await routine_rows(engine)
    assert rows[-1] == (
        stream_id,
        "WAL archive",
        60,
        0b1111111,
        5,
        2,
        2,
        "digest",
        "owner",
        NOW + 5,
    )


@pytest.mark.parametrize("listed_first", [True, False])
async def test_routines_survive_export_and_restore(
    engine: AsyncEngine, box: SecretBox, listed_first: bool
) -> None:
    local_id = await local_source(engine)
    if listed_first:
        await Seed(engine, NOW).stream(local_id, "app")
    document = with_routines()
    await restored(engine, box, document)
    async with engine.connect() as conn:
        again, _ = await export_document(conn)
    assert {(s.host, s.key): s.routines for s in again.streams if s.routines} == {
        (s.host, s.key): s.routines for s in document.streams if s.routines
    }


async def test_a_restore_carries_over_that_changes_made_alone_are_off(
    engine: AsyncEngine, box: SecretBox
) -> None:
    empty = Document({}, {}, {}, (), (), (), (), False)
    await restored(engine, box, dataclasses.replace(empty, changes_alone=False))
    async with engine.connect() as conn:
        held = await alone.state(conn)
    # Off as the owner had it, and not begun: the rebuilt hub has had no night of its own.
    assert (held.on, held.since_ms) == (False, None)


async def test_a_restore_of_a_file_that_says_nothing_leaves_changes_made_alone_on(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await restored(engine, box, Document({}, {}, {}, (), (), (), (), False))
    async with engine.connect() as conn:
        assert (await alone.state(conn)).on is True
