"""Exporting a hub's configuration: what the file holds, what it never holds, and the two ways to
ask for it, the command line and the hub."""

import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine
from test_proxy_sign_in import FACTOR_REFUSED, INVALID, connection, post, proxying

import panoptes
from accounts import SECRET_KEY, Clock, Owner, sign_in
from panoptes.api.app import create_app
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.learning import alone
from panoptes.pipeline.types import Level
from panoptes.rebuild.document import DocumentRefused, FactEntry, QuietEntry, read_document
from panoptes.rebuild.export import (
    SAME_NAME,
    UNREADABLE,
    ExportSummary,
    export_document,
    export_text,
    summary_text,
)
from panoptes.store import facts as fact_store
from panoptes.store import pipeline as store
from panoptes.store.heartbeat import store_url
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel, set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import pipeline_defaults, set_pipeline_settings
from seed import Seed

NOW = 1_800_000_000_000
EXPORTED = datetime.fromtimestamp(NOW / 1000, UTC).date()
PROVIDER_KEY = "synthetic-provider-key-0001"
HA_TOKEN = "synthetic-ha-token-0002"  # noqa: S105  (made up for the tests)
AGENT_CERT_BODY = "MIIBsyntheticcertificatebody0003"
AGENT_CERT = f"-----BEGIN CERTIFICATE-----\n{AGENT_CERT_BODY}\n-----END CERTIFICATE-----\n"
WEBHOOK = "json://hooks.example.test/synthetic-path-0004"
EMAIL_PASSWORD = "synthetic-channel-password-0005"  # noqa: S105  (made up for the tests)
EMAIL = f"mailto://sender:{EMAIL_PASSWORD}@mail.example.test"
HEARTBEAT = "https://monitor.example.test/ping/synthetic-0006"

SECRETS = (
    PROVIDER_KEY,
    HA_TOKEN,
    AGENT_CERT_BODY,
    WEBHOOK,
    EMAIL_PASSWORD,
    "synthetic-path-0004",
    HEARTBEAT,
)


class Seeded:
    def __init__(self) -> None:
        self.agent_id = 0
        self.agent_token = ""
        self.local_id = 0
        self.app_stream = 0
        self.web_stream = 0
        self.old_stream = 0


async def set_everything_up(engine: AsyncEngine, box: SecretBox) -> Seeded:
    held = Seeded()
    seed = Seed(engine, NOW)
    async with engine.begin() as conn:
        await set_pipeline_settings(
            conn,
            {
                "interval_seconds": 600,
                "min_level": int(Level.ERROR),
                "escalation_multiple": 7.5,
                "triage_first_sightings": True,
                "ha_expected_offline_label": "away",
            },
        )
        await set_model_settings(
            conn,
            {
                "triage": {"preset": "anthropic", "model": "synthetic-model"},
                "privacy": "strict",
                "monthly_cap_usd": 12.5,
                "about_setup": "A small synthetic setup.",
            },
            box=box,
        )
        await put_secret(conn, box, key_name("anthropic"), PROVIDER_KEY, NOW)
        await set_notification_settings(
            conn,
            {
                "base_url": "https://hub.example.test",
                "alerts_per_hour": 9,
                "digest_time": "07:30",
                "all_clear": False,
            },
        )
        await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=True),
            url=WEBHOOK,
            now_ms=NOW,
        )
        await add_channel(
            conn,
            box,
            name="Mail",
            kind="email",
            assignment=Assignment(alerts=False, digest=True, notices=False),
            url=EMAIL,
            now_ms=NOW,
            enabled=False,
        )
        await store_url(conn, box, HEARTBEAT, NOW)
        await store.add_home_assistant_source(
            conn,
            box,
            name="House",
            url="https://ha.example.test:8123",
            token=HA_TOKEN,
            now_ms=NOW,
            network="Home",
        )
        held.agent_id, held.agent_token = await store.add_pending_host(
            conn, box, "Office NAS", 7267, NOW, "Office"
        )
        await store.pin_host(conn, held.agent_id, "192.0.2.20", AGENT_CERT, NOW)
    held.local_id = await seed.source("dockerhost", network="Rack", enabled=False)
    held.app_stream = await seed.stream(held.local_id, "app", pin="alert")
    held.web_stream = await seed.stream(held.local_id, "web")
    held.old_stream = await seed.stream(held.local_id, "old", gone=True)
    await seed.insert(
        schema.ignore_rules,
        kind="stream",
        stream_id=held.web_stream,
        value="",
        note="Noisy by design",
        created_ms=NOW,
    )
    await seed.insert(
        schema.ignore_rules, kind="regex", stream_id=None, value=r"health ?check", created_ms=NOW
    )
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=held.app_stream,
        value=r"cache (hit|miss)",
        created_ms=NOW,
    )
    await seed.insert(
        schema.ignore_rules,
        kind="title",
        stream_id=held.old_stream,
        value="ERROR job <n> failed",
        created_ms=NOW,
    )
    await seed.issue(held.local_id, held.app_stream, "ERROR disk <n> full", key="f" * 32)
    await seed.insert(
        schema.ignore_rules,
        kind="fingerprint",
        stream_id=held.app_stream,
        value="f" * 32,
        note="Known",
        created_ms=NOW,
    )
    return held


async def exported(engine: AsyncEngine) -> tuple[str, ExportSummary]:
    async with engine.connect() as conn:
        document, summary = await export_document(conn)
    return export_text(document, exported=EXPORTED, version="9.9.9"), summary


async def test_export_holds_everything_set_up(engine: AsyncEngine, box: SecretBox) -> None:
    await set_everything_up(engine, box)
    text, summary = await exported(engine)
    document = read_document(text)

    assert document.pipeline["interval_seconds"] == 600
    assert document.pipeline["min_level"] == int(Level.ERROR)
    assert document.pipeline["escalation_multiple"] == 7.5
    assert document.pipeline["triage_first_sightings"] is True
    assert document.pipeline["ha_expected_offline_label"] == "away"
    # Every setting is in the file, changed or not, so that a restore does not depend on defaults.
    assert document.pipeline["silence_after_hours"] == 3
    assert "learning_days" not in document.pipeline
    assert set(document.pipeline) == set(pipeline_defaults())

    assert document.model["triage"]["preset"] == "anthropic"  # type: ignore[index]
    assert document.model["triage"]["model"] == "synthetic-model"  # type: ignore[index]
    assert document.model["privacy"] == "strict"
    # A dollar amount is exact text, as it is stored, since a float would round it.
    assert document.model["monthly_cap_usd"] == "12.5"
    assert document.model["about_setup"] == "A small synthetic setup."

    assert document.notifications["base_url"] == "https://hub.example.test"
    assert document.notifications["alerts_per_hour"] == 9
    assert document.notifications["digest_time"] == "07:30"
    assert document.notifications["all_clear"] is False

    assert [
        (c.name, c.kind, c.alerts, c.digest, c.notices, c.enabled) for c in document.channels
    ] == [
        ("Phone", "apprise", True, False, True, True),
        ("Mail", "email", False, True, False, False),
    ]

    hosts = {h.name: h for h in document.hosts}
    assert list(hosts) == ["House", "Office NAS", "dockerhost"]
    house = hosts["House"]
    assert (house.kind, house.url, house.network, house.enabled) == (
        "home_assistant",
        "https://ha.example.test:8123",
        "Home",
        True,
    )
    nas = hosts["Office NAS"]
    assert (nas.kind, nas.address, nas.port, nas.network, nas.enabled) == (
        "docker_agent",
        "192.0.2.20",
        7267,
        "Office",
        True,
    )
    local = hosts["dockerhost"]
    assert (local.kind, local.network, local.enabled) == ("docker_local", "Rack", False)

    assert {(s.host, s.key, s.pin) for s in document.streams} == {
        ("dockerhost", "name:app", "alert"),
        ("dockerhost", "name:web", None),
        ("dockerhost", "name:old", None),
    }
    rules = {(r.kind, r.host, r.stream, r.value, r.note) for r in document.rules}
    assert rules == {
        ("stream", "dockerhost", "name:web", "", "Noisy by design"),
        ("regex", None, None, r"health ?check", None),
        ("regex", "dockerhost", "name:app", r"cache (hit|miss)", None),
        ("title", "dockerhost", "name:old", "ERROR job <n> failed", None),
        ("title", "dockerhost", "name:app", "ERROR disk <n> full", "Known"),
    }
    assert document.heartbeat is True
    assert summary == ExportSummary(hosts=3, channels=2, rules=5, rules_left_out=0)
    assert text.startswith(
        "# Panoptes configuration, exported 2027-01-15 from version 9.9.9.\n"
        "# It holds no password, key, token or address of a channel: you type those again after "
        "restoring.\n"
    )


async def test_export_holds_no_secret(engine: AsyncEngine, box: SecretBox) -> None:
    held = await set_everything_up(engine, box)
    text, _ = await exported(engine)
    for secret in (*SECRETS, held.agent_token, "CERTIFICATE", "mailto", "json://"):
        assert secret not in text, secret
    # No hash or sealed form of a secret either: nothing in the file looks like a token.
    parsed = yaml.safe_load(text)
    assert "cert" not in {key for host in parsed["hosts"] for key in host}
    assert hashlib.sha256(HA_TOKEN.encode()).hexdigest() not in text


async def test_fingerprint_rule_exported_as_title(engine: AsyncEngine, box: SecretBox) -> None:
    await set_everything_up(engine, box)
    text, _ = await exported(engine)
    rules = read_document(text).rules
    assert not any(r.value == "f" * 32 for r in rules)
    assert ("title", "dockerhost", "name:app", "ERROR disk <n> full") in {
        (r.kind, r.host, r.stream, r.value) for r in rules
    }


async def test_fingerprint_rule_without_issue_left_out_and_counted(
    engine: AsyncEngine, box: SecretBox
) -> None:
    held = await set_everything_up(engine, box)
    async with engine.begin() as conn:
        await conn.execute(
            insert(schema.ignore_rules).values(
                kind="fingerprint",
                stream_id=held.web_stream,
                value="a" * 32,
                created_ms=NOW,
            )
        )
        # An issue of the same key on another stream is not this rule's issue.
        await conn.execute(
            insert(schema.ignore_rules).values(
                kind="fingerprint", stream_id=held.old_stream, value="f" * 32, created_ms=NOW
            )
        )
    text, summary = await exported(engine)
    assert summary == ExportSummary(hosts=3, channels=2, rules=5, rules_left_out=2)
    assert "a" * 32 not in text
    assert (
        summary_text(summary)
        == "Exported 3 hosts, 2 channels and 5 rules; 2 rules whose issues are gone were left out."
    )


def test_summary_sentences() -> None:
    assert (
        summary_text(ExportSummary(3, 2, 5, 1))
        == "Exported 3 hosts, 2 channels and 5 rules; 1 rule whose issue is gone was left out."
    )
    assert summary_text(ExportSummary(1, 1, 1, 0)) == "Exported 1 host, 1 channel and 1 rule."


async def test_a_stream_a_rule_names_is_exported_without_a_pin(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    seed = Seed(engine, NOW)
    await seed.stream(source_id, "idle")
    named = await seed.stream(source_id, "named")
    await seed.insert(schema.ignore_rules, kind="stream", stream_id=named, value="", created_ms=NOW)
    text, _ = await exported(engine)
    assert [(s.key, s.pin) for s in read_document(text).streams] == [("name:named", None)]


async def test_a_suggested_pin_is_left_out_of_the_export(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    seed = Seed(engine, NOW)
    await seed.stream(source_id, "owned", pin="alert")
    await seed.stream(source_id, "suggested", pin="digest", pin_origin="suggestion")
    named = await seed.stream(source_id, "named", pin="digest", pin_origin="suggestion")
    await seed.insert(schema.ignore_rules, kind="stream", stream_id=named, value="", created_ms=NOW)
    text, _ = await exported(engine)
    assert sorted((s.key, s.pin) for s in read_document(text).streams) == [
        ("name:named", None),
        ("name:owned", "alert"),
    ]


async def test_a_pending_stream_is_exported_as_the_file_wrote_it(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
        await store.add_pending_stream(
            conn,
            source_id,
            "name:later",
            "digest",
            [
                store.PendingRule("title", "ERROR later <n>", "n"),
                store.PendingRule("stream", "", None),
            ],
        )
    text, summary = await exported(engine)
    document = read_document(text)
    assert [(s.key, s.pin) for s in document.streams] == [("name:later", "digest")]
    assert {(r.kind, r.stream, r.value, r.note) for r in document.rules} == {
        ("title", "name:later", "ERROR later <n>", "n"),
        ("stream", "name:later", "", None),
    }
    assert summary.rules == 2


async def test_quiet_hours_of_every_origin_are_exported_on_their_host_and_stream(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    seed = Seed(engine, NOW)
    # Neither stream is pinned or named by a rule: the hours alone put it in the file.
    quiet = await seed.stream(source_id, "quiet")
    await seed.stream(source_id, "plain")
    sunday_night = {"start_minute": 90, "minutes": 120, "created_ms": NOW}
    await seed.insert(
        schema.quiet_hours, stream_id=quiet, weekdays=1 << 6, origin="owner", **sunday_night
    )
    await seed.insert(
        schema.quiet_hours,
        stream_id=quiet,
        weekdays=0b0010010,
        origin="suggestion",
        start_minute=23 * 60 + 45,
        minutes=1440,
        created_ms=NOW,
    )
    await seed.insert(
        schema.quiet_hours,
        source_id=source_id,
        weekdays=0b1111111,
        origin="suggestion",
        start_minute=3 * 60,
        minutes=60,
        created_ms=NOW,
    )
    text, _ = await exported(engine)
    document = read_document(text)
    assert [(s.key, s.pin, s.quiet_hours) for s in document.streams] == [
        (
            "name:quiet",
            None,
            (QuietEntry(("sun",), "01:30", 120), QuietEntry(("tue", "fri"), "23:45", 1440)),
        )
    ]
    [host] = document.hosts
    assert host.quiet_hours == (
        QuietEntry(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), "03:00", 60),
    )


async def test_a_file_without_quiet_hours_has_no_quiet_hours_key(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await set_everything_up(engine, box)
    text, _ = await exported(engine)
    assert "quiet_hours" not in text


async def test_a_pending_streams_quiet_hours_are_exported_as_the_file_wrote_them(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
        await store.add_pending_stream(
            conn,
            source_id,
            "name:later",
            None,
            [],
            [store.PendingQuietHours(1 << 6, 90, 120)],
        )
    text, _ = await exported(engine)
    assert [(s.key, s.quiet_hours) for s in read_document(text).streams] == [
        ("name:later", (QuietEntry(("sun",), "01:30", 120),))
    ]


async def test_facts_of_every_scope_and_origin_are_exported(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    # Neither stream is pinned or named by a rule: the fact alone puts it in the file.
    stream_id = await Seed(engine, NOW).stream(source_id, "fact")
    async with engine.begin() as conn:
        await fact_store.add(conn, text="The hub's fact.", now_ms=NOW)
        await fact_store.add(conn, text="Reboots on Sunday.", source_id=source_id, now_ms=NOW)
        await fact_store.add(
            conn,
            text="Warns on every start.",
            stream_id=stream_id,
            now_ms=NOW,
            origin="suggestion",
        )
    text, _ = await exported(engine)
    document = read_document(text)
    assert document.facts == (
        FactEntry(None, None, "The hub's fact."),
        FactEntry("dockerhost", None, "Reboots on Sunday."),
        FactEntry("dockerhost", "name:fact", "Warns on every start."),
    )
    assert [(s.key, s.pin) for s in document.streams] == [("name:fact", None)]
    assert "origin" not in text


async def test_a_hub_without_facts_has_no_facts_key(engine: AsyncEngine, box: SecretBox) -> None:
    await set_everything_up(engine, box)
    text, _ = await exported(engine)
    assert "facts" not in yaml.safe_load(text)


async def test_a_pending_streams_facts_are_exported_as_the_file_wrote_them(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
        await store.add_pending_stream(
            conn,
            source_id,
            "name:later",
            None,
            [],
            facts=["Starts slowly.", "Reboots on Sunday."],
        )
    text, _ = await exported(engine)
    document = read_document(text)
    assert document.facts == (
        FactEntry("dockerhost", "name:later", "Starts slowly."),
        FactEntry("dockerhost", "name:later", "Reboots on Sunday."),
    )
    assert [s.key for s in document.streams] == ["name:later"]


async def test_a_restored_host_not_yet_turned_on_exports_what_the_file_had(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await store.add_restored_source(
            conn,
            box,
            kind="home_assistant",
            name="House",
            network=None,
            config={"url": "https://ha.example.test:8123"},
            restore_enabled=True,
            now_ms=NOW,
        )
        await store.add_restored_source(
            conn,
            box,
            kind="docker_agent",
            name="Shed",
            network=None,
            config={"port": 7267},
            restore_enabled=False,
            now_ms=NOW,
        )
    text, _ = await exported(engine)
    hosts = {h.name: h for h in read_document(text).hosts}
    assert hosts["House"].enabled is True
    assert hosts["Shed"].enabled is False and hosts["Shed"].address is None


async def test_a_restored_channel_not_yet_turned_on_exports_what_the_file_had(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        for name, wanted in (("Pager", True), ("Spare", False)):
            await add_channel(
                conn,
                box,
                name=name,
                kind="apprise",
                assignment=Assignment(alerts=True, digest=False, notices=False),
                url=None,
                now_ms=NOW,
                enabled=False,
                restore_enabled=wanted,
            )
    text, _ = await exported(engine)
    channels = {c.name: c.enabled for c in read_document(text).channels}
    assert channels == {"Pager": True, "Spare": False}


async def test_a_note_given_with_an_ignore_press_reads_back(
    engine: AsyncEngine, box: SecretBox
) -> None:
    await set_everything_up(engine, box)
    # The reason an Ignore press takes is longer than the rules page's own note.
    note = "n" * 300
    async with engine.begin() as conn:
        await conn.execute(schema.ignore_rules.update().values(note=note))
    text, _ = await exported(engine)
    assert {r.note for r in read_document(text).rules} == {note}


async def test_an_export_its_own_restore_would_refuse_is_never_written(
    engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    long_key = "name:" + "k" * 300
    await Seed(engine, NOW).stream(source_id, "k" * 300, pin="digest")
    async with engine.connect() as conn:
        document, _ = await export_document(conn)
    assert [s.key for s in document.streams] == [long_key]
    with pytest.raises(DocumentRefused) as refused:
        export_text(document, exported=EXPORTED, version="9.9.9")
    (problem,) = refused.value.problems
    assert problem.place == "streams[0].key"
    assert problem.sentence.startswith(
        UNREADABLE.format(place="streams[0].key", sentence="").split("(")[0]
    )
    assert long_key not in problem.sentence


async def test_two_hosts_same_name_refused(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        await store.add_pending_host(conn, box, "Office", 7267, NOW)
        await store.add_pending_host(conn, box, "Office", 7268, NOW)
    async with engine.connect() as conn:
        with pytest.raises(DocumentRefused) as refused:
            await export_document(conn)
    assert [(p.place, p.sentence) for p in refused.value.problems] == [
        ("hosts", SAME_NAME.format(name="Office"))
    ]
    assert SAME_NAME == "Two hosts are called {name}. Rename one before exporting."


async def test_an_empty_hub_exports_a_file_that_reads_back(engine: AsyncEngine) -> None:
    text, summary = await exported(engine)
    document = read_document(text)
    assert document.hosts == () and document.rules == () and document.heartbeat is False
    assert summary == ExportSummary(0, 0, 0, 0)


@pytest.fixture
def proxy_app(settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock) -> FastAPI:
    return create_app(proxying(settings), engine, box=box, clock=clock)


# --- the route ---------------------------------------------------------------------------------

PATH = "/api/settings/export"
DISPOSITION = 'attachment; filename="panoptes-config-2027-01-15.yaml"'


async def csrf(client: AsyncClient) -> dict[str, str]:
    return {"X-CSRF-Token": (await client.get("/api/auth/state")).json()["csrf"]}


async def test_export_route_on_password_session(
    client: AsyncClient, account: Owner, engine: AsyncEngine, box: SecretBox
) -> None:
    held = await set_everything_up(engine, box)
    assert (await sign_in(client, account)).status_code == 200
    # The body may be left out, or sent empty; a password session is not asked again.
    r = await client.post(PATH, headers=await csrf(client))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/yaml; charset=utf-8"
    assert r.headers["content-disposition"] == DISPOSITION
    assert r.headers["cache-control"] == "no-store"
    document = read_document(r.text)
    assert len(document.hosts) == 3 and len(document.rules) == 5
    for secret in (*SECRETS, held.agent_token):
        assert secret not in r.text
    r = await client.post(PATH, json={}, headers=await csrf(client))
    assert r.status_code == 200
    r = await client.post(PATH, json={"password": "ignored"}, headers=await csrf(client))
    assert r.status_code == 200


async def test_export_route_needs_a_session(client: AsyncClient) -> None:
    r = await client.post(PATH, headers=await csrf(client))
    assert r.status_code == 401


async def test_export_route_refused_for_two_hosts_with_one_name(
    client: AsyncClient, account: Owner, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await store.add_pending_host(conn, box, "Office", 7267, NOW)
        await store.add_pending_host(conn, box, "Office", 7268, NOW)
    assert (await sign_in(client, account)).status_code == 200
    r = await client.post(PATH, headers=await csrf(client))
    assert (r.status_code, r.json()) == (409, {"detail": SAME_NAME.format(name="Office")})


async def test_export_route_on_proxy_session_needs_code(
    proxy_app: FastAPI,
    account: Owner,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
) -> None:
    await set_everything_up(engine, box)
    async with connection(proxy_app, "172.18.0.2") as proxy:
        clock.advance(30_000)
        for body in (None, {}, {"password": account.password}):
            r = await post(proxy, PATH, body)
            assert (r.status_code, r.json()) == (422, INVALID), body
        r = await post(proxy, PATH, {"code": account.wrong_code()})
        assert (r.status_code, r.json()) == (403, FACTOR_REFUSED)
        r = await post(proxy, PATH, {"code": account.code()})
        assert r.status_code == 200, r.text
        assert r.headers["content-disposition"] == DISPOSITION
        assert len(read_document(r.text).hosts) == 3


# --- the command -------------------------------------------------------------------------------


@pytest.fixture
def data_dir(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.setenv("PANOPTES_SECRET_KEY", SECRET_KEY)
    return settings.data_dir


def fingerprint(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


async def test_export_config_command(
    data_dir: Path,
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held = await set_everything_up(engine, box)
    before = fingerprint(settings.database_path)
    capsys.readouterr()
    # In a thread of its own, since each command runs its own event loop.
    code = await asyncio.to_thread(main, ["export-config"])
    out = capsys.readouterr()
    assert code == 0
    assert fingerprint(settings.database_path) == before
    assert out.err == "Exported 3 hosts, 2 channels and 5 rules.\n"
    first = out.out.splitlines()[0]
    assert first.startswith("# Panoptes configuration, exported ")
    assert first.endswith(f" from version {panoptes.__version__}.")
    document = read_document(out.out)
    assert len(document.hosts) == 3 and len(document.rules) == 5
    for secret in (*SECRETS, held.agent_token):
        assert secret not in out.out and secret not in out.err


async def test_export_config_command_refuses_two_hosts_with_one_name(
    data_dir: Path, engine: AsyncEngine, box: SecretBox, capsys: pytest.CaptureFixture[str]
) -> None:
    async with engine.begin() as conn:
        await store.add_pending_host(conn, box, "Office", 7267, NOW)
        await store.add_pending_host(conn, box, "Office", 7268, NOW)
    capsys.readouterr()
    code = await asyncio.to_thread(main, ["export-config"])
    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert out.err == SAME_NAME.format(name="Office") + "\n"


def test_export_config_without_a_database_is_one_plain_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    assert main(["export-config"]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert "There is no database" in out.err


async def test_what_is_on_trial_is_left_out_of_the_export(
    engine: AsyncEngine, box: SecretBox
) -> None:
    """A pin or hours Panoptes set alone and has not yet kept are not the owner's configuration:
    in the file they would come back as the owner's own, which bind a hard rule and an issue
    that got worse, and with no trial left to end them."""
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    seed = Seed(engine, NOW)
    await seed.stream(source_id, "owned", pin="alert")
    await seed.stream(source_id, "tried", pin="digest", pin_origin="trial")
    # Named by its own hours, so it is in the file, but without the pin on trial.
    both = await seed.stream(source_id, "both", pin="digest", pin_origin="trial")
    hushed = await seed.stream(source_id, "hushed")
    night = {"weekdays": 1 << 6, "start_minute": 90, "minutes": 120, "created_ms": NOW}
    await seed.insert(schema.quiet_hours, stream_id=both, origin="owner", **night)
    await seed.insert(
        schema.quiet_hours, stream_id=both, origin="trial", **(night | {"minutes": 60})
    )
    await seed.insert(schema.quiet_hours, stream_id=hushed, origin="trial", **night)
    await seed.insert(schema.quiet_hours, source_id=source_id, origin="trial", **night)
    text, _ = await exported(engine)
    document = read_document(text)
    assert sorted((s.key, s.pin, s.quiet_hours) for s in document.streams) == [
        ("name:both", None, (QuietEntry(("sun",), "01:30", 120),)),
        ("name:owned", "alert", ()),
    ]
    [host] = document.hosts
    assert host.quiet_hours == ()
    assert "trial" not in text


async def test_only_a_pin_the_owner_set_is_exported(engine: AsyncEngine, box: SecretBox) -> None:
    async with engine.begin() as conn:
        source_id = await store.ensure_local_source(conn, "dockerhost", NOW)
    seed = Seed(engine, NOW)
    await seed.stream(source_id, "owned", pin="alert")
    # An origin a later version might write is not taken for the owner's either.
    await seed.stream(source_id, "other", pin="ignore", pin_origin="something_new")
    text, _ = await exported(engine)
    assert [(s.key, s.pin) for s in read_document(text).streams] == [("name:owned", "alert")]


async def test_the_export_says_when_changes_made_alone_are_turned_off(
    engine: AsyncEngine, box: SecretBox
) -> None:
    text, _ = await exported(engine)
    assert "changes_alone" not in text and read_document(text).changes_alone is True
    async with engine.begin() as conn:
        await alone.set_on(conn, False)
    text, _ = await exported(engine)
    assert "changes_alone: false" in text and read_document(text).changes_alone is False
