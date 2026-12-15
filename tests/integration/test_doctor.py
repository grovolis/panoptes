import asyncio
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.anthropic import FakeAnthropic
from fakes.docker import FakeContainer, FakeDocker, client_for
from fakes.home_assistant import TOKEN as HA_TOKEN
from fakes.home_assistant import FakeHomeAssistant
from fakes.notify import FakeWebhook
from fakes.openai import FakeOpenAI
from fakes.server import Status
from panoptes import doctor
from panoptes.backup import nightly_name, write_backup
from panoptes.config import Settings, load_settings
from panoptes.crypto import CHECK_KEY, KEY_FILE, KEY_MISMATCH, SecretBox, check_key
from panoptes.db import schema
from panoptes.db.migrate import head_revision
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.model.openai_api import OpenAIProvider
from panoptes.sources.docker import DockerSource
from panoptes.sources.ha_client import AUTH, COMMANDS
from panoptes.store import pipeline as store
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.heartbeat import record_ping
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.notify import Assignment, add_channel
from panoptes.store.oauth_clients import set_registration
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting

PROVIDER_KEY = "test-doctor-key-not-real"
CHANNEL_PASSWORD = "not-a-real-channel-password"  # noqa: S105  (made up for the tests)
HEARTBEAT = "http://127.0.0.1:9/ping/test-heartbeat-not-real"
GIB = 1024**3


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def fingerprint(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def by_name(checks: list[doctor.Check]) -> dict[str, doctor.Check]:
    return {check.name: check for check in checks}


@pytest.fixture(autouse=True)
def _plenty_of_space(monkeypatch: pytest.MonkeyPatch) -> None:
    # Whatever the disk running the tests has free.
    usage = shutil.disk_usage("/")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=100 * GIB))


@pytest.fixture
def provider(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(doctor, "build_provider", build)
    return fake_anthropic


class World(NamedTuple):
    settings: Settings
    docker: FakeDocker
    home_assistant: FakeHomeAssistant
    model: FakeAnthropic
    webhook: FakeWebhook


@pytest.fixture
async def world(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    provider: FakeAnthropic,
    fake_home_assistant: FakeHomeAssistant,
    fake_webhook: FakeWebhook,
    monkeypatch: pytest.MonkeyPatch,
) -> World:
    """A hub that has run: the key checked, a nightly copy, the local Docker, Home Assistant, the
    model for both jobs, a channel with a password and a heartbeat that was answered."""
    fake = FakeDocker()
    fake.add(FakeContainer(id="ab" * 32, name="web"))

    def connect(docker_host: str, *, own_hostname: str | None = None) -> DockerSource:
        return DockerSource(client_for(fake), own_hostname=own_hostname)

    monkeypatch.setattr(DockerSource, "connect", connect)
    at = now_ms()
    async with engine.begin() as conn:
        await check_key(conn, box)
        await store.ensure_local_source(conn, "fakehost", at)
        await store.add_home_assistant_source(
            conn, box, name="Home", url=fake_home_assistant.base_url, token=HA_TOKEN, now_ms=at
        )
        await put_secret(conn, box, key_name("anthropic"), PROVIDER_KEY, at)
        await set_model_settings(
            conn,
            {"triage": {"preset": "anthropic"}, "digest": {"preset": "anthropic"}},
            box=box,
        )
        await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(True, True, True),
            url=fake_webhook.url(login=f"owner:{CHANNEL_PASSWORD}@"),
            now_ms=at,
        )
        await put_secret(conn, box, HEARTBEAT_SECRET, HEARTBEAT, at)
        await record_ping(conn, at, None)
    write_backup(settings.database_path, nightly_name(datetime.now(UTC).date(), head_revision()))
    return World(
        settings.model_copy(update={"docker_host": "unix:///fake.sock"}),
        fake,
        fake_home_assistant,
        provider,
        fake_webhook,
    )


async def test_all_ok_over_the_fakes(world: World) -> None:
    checks = await doctor.run_checks(world.settings, now_ms=now_ms())

    assert [(check.name, check.status) for check in checks] == [
        ("data directory", "ok"),
        ("database", "ok"),
        ("secret key", "ok"),
        ("sign-in", "ok"),
        ("addresses", "ok"),
        ("backups", "ok"),
        ("source fakehost", "ok"),
        ("source Home", "ok"),
        ("model triage and digest", "ok"),
        ("channel Phone", "ok"),
        ("heartbeat", "ok"),
        ("registration", "ok"),
        ("issue rate", "ok"),
        ("ignore verdicts", "ok"),
        ("model use", "ok"),
        ("triage backlog", "ok"),
        ("stream churn", "ok"),
        ("free space", "ok"),
        ("database size", "ok"),
    ], doctor.render(checks)
    assert doctor.exit_code(checks) == 0
    found = by_name(checks)
    assert found["source fakehost"].summary == "1 stream listed."
    assert [(r.method, r.path) for r in world.model.requests] == [("GET", "/v1/models")]
    assert world.webhook.posts == [] and world.webhook.pings == []
    assert {r.method for r in world.home_assistant.requests} <= {"GET"}
    assert {c["type"] for c in world.home_assistant.commands} <= COMMANDS
    assert world.docker.requests and {method for method, _ in world.docker.requests} == {"GET"}


PROXY_SECRET = "q" * 40


def with_proxy(settings: Settings, **given: str | SecretStr | None) -> Settings:
    return settings.model_copy(update=given)


async def test_sign_in_through_a_proxy_is_off_when_none_of_it_is_set(world: World) -> None:
    check = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))["sign-in"]
    assert (check.status, check.summary, check.fix) == (
        "ok",
        "Sign-in through a proxy is off.",
        None,
    )


async def test_sign_in_through_a_proxy_is_on_and_names_the_header_not_the_secret(
    world: World,
) -> None:
    settings = with_proxy(
        world.settings,
        proxy_user_header="Remote-User",
        proxy_secret=SecretStr(PROXY_SECRET),
        trusted_proxies="172.18.0.2",
    )
    checks = await doctor.run_checks(settings, now_ms=now_ms())
    check = by_name(checks)["sign-in"]
    assert (check.status, check.summary, check.fix) == (
        "ok",
        "Sign-in through a proxy is on, reading Remote-User.",
        None,
    )
    assert PROXY_SECRET not in doctor.render(checks)
    assert PROXY_SECRET not in json.dumps(doctor.as_json(checks))


async def test_sign_in_through_a_proxy_half_set_up_fails_with_the_fix(world: World) -> None:
    settings = with_proxy(world.settings, proxy_user_header="Remote-User")
    checks = await doctor.run_checks(settings, now_ms=now_ms())
    check = by_name(checks)["sign-in"]
    assert check.status == "fail"
    assert check.summary.startswith("Sign-in through a proxy is half set up: ")
    assert "PANOPTES_PROXY_SECRET" in check.summary
    assert check.fix == (
        "Set PANOPTES_PROXY_USER_HEADER, PANOPTES_PROXY_SECRET (32 characters or more) and "
        "PANOPTES_TRUSTED_PROXIES together, or leave the first two unset."
    )
    assert doctor.exit_code(checks) == 1


async def test_a_secret_with_trusted_proxies_and_no_header_is_ok(world: World) -> None:
    settings = with_proxy(
        world.settings, proxy_secret=SecretStr(PROXY_SECRET), trusted_proxies="172.18.0.0/16"
    )
    checks = await doctor.run_checks(settings, now_ms=now_ms())
    check = by_name(checks)["sign-in"]
    assert (check.status, check.summary, check.fix) == (
        "ok",
        "Sign-in through a proxy is off; forwarded headers need the proxy's secret.",
        None,
    )
    assert PROXY_SECRET not in doctor.render(checks)


@pytest.mark.parametrize(
    "given",
    [
        {"proxy_user_header": "Remote-User", "trusted_proxies": "172.18.0.0/16"},
        {"proxy_secret": SecretStr(PROXY_SECRET)},
        {"proxy_user_header": "Remote-User", "proxy_secret": SecretStr(PROXY_SECRET)},
        {"proxy_secret": SecretStr("q" * 31), "trusted_proxies": "172.18.0.0/16"},
    ],
)
async def test_still_half_set_up_fails(world: World, given: dict[str, object]) -> None:
    settings = world.settings.model_copy(update=given)
    check = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["sign-in"]
    assert check.status == "fail"
    assert check.summary.startswith("Sign-in through a proxy is half set up: ")
    assert PROXY_SECRET not in check.summary and "q" * 31 not in check.summary


@pytest.mark.parametrize(
    ("given", "status", "summary"),
    [
        (
            {},
            "ok",
            "No public listener; programs reach the hub on its own port with tokens.",
        ),
        (
            {"lan_url": "https://hub.example.test"},
            "ok",
            "No public listener; OAuth is offered on the hub's own port, at PANOPTES_LAN_URL.",
        ),
        (
            {
                "public_port": 7268,
                "public_url": "https://panoptes.example.test",
                "trusted_proxies": "172.18.0.2",
            },
            "ok",
            "The public listener is set to open on port 7268, offering OAuth at "
            "PANOPTES_PUBLIC_URL.",
        ),
        (
            {"public_port": 7268, "public_url": "https://panoptes.example.test"},
            "warn",
            "The public listener is set to open on port 7268, but PANOPTES_TRUSTED_PROXIES is "
            "empty, so every connector seems to come from the proxy's address and shares one "
            "lockout.",
        ),
        (
            {"public_url": "https://panoptes.example.test"},
            "warn",
            "PANOPTES_PUBLIC_URL is set, but PANOPTES_PUBLIC_PORT is not, so there is no public "
            "listener for it to name.",
        ),
        (
            {"lan_url": "https://hub.example.test", "allowed_hosts": "other.example.test"},
            "warn",
            "The host of PANOPTES_LAN_URL is not in PANOPTES_ALLOWED_HOSTS, so the hub's own "
            "port refuses requests made to it.",
        ),
    ],
)
def test_the_addresses_check_says_what_is_open_and_what_is_missing(
    settings: Settings, given: dict[str, object], status: str, summary: str
) -> None:
    check = doctor._addresses(settings.model_copy(update=given))
    assert (check.name, check.status, check.summary) == ("addresses", status, summary)
    assert (check.fix is None) == (status == "ok")
    # The addresses themselves are the owner's, and never repeated in what a program may read.
    assert "example.test" not in f"{check.summary} {check.fix}"


def test_the_addresses_fix_names_the_access_page(settings: Settings) -> None:
    given = {"public_port": 7268, "public_url": "https://panoptes.example.test"}
    check = doctor._addresses(settings.model_copy(update=given))
    assert check.fix == (
        "Set PANOPTES_TRUSTED_PROXIES to your reverse proxy's address and restart the hub, so "
        "that each connector's own address is seen; connectors are then allowed in Settings, "
        "Access."
    )


async def test_a_short_secret_fails_without_repeating_it(world: World) -> None:
    settings = with_proxy(
        world.settings,
        proxy_user_header="Remote-User",
        proxy_secret=SecretStr("q" * 31),
        trusted_proxies="172.18.0.2",
    )
    check = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["sign-in"]
    assert check.status == "fail" and "PANOPTES_PROXY_SECRET" in check.summary
    assert "q" * 31 not in check.summary


async def test_the_jobs_are_checked_apart_when_their_providers_differ(
    world: World, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"digest": {"preset": None}}, box=box)
    found = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))
    assert found["model triage"].status == "ok"
    assert (found["model digest"].status, found["model digest"].summary) == ("ok", "Off.")


async def test_a_dry_run_is_ok_and_calls_nothing(
    world: World, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"dry_run": True}, box=box)
    found = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))
    model = found["model triage and digest"]
    assert (model.status, model.summary) == ("ok", "Dry run.")
    assert world.model.requests == []


async def test_a_refused_key_fails_with_a_fix(world: World) -> None:
    world.model.script(Status(401))
    checks = await doctor.run_checks(world.settings, now_ms=now_ms())
    model = by_name(checks)["model triage and digest"]
    assert (model.status, model.summary) == ("fail", "The model provider refused the key.")
    assert model.fix and doctor.exit_code(checks) == 1
    assert PROVIDER_KEY not in doctor.render(checks)


async def test_a_provider_without_a_model_list_is_a_warning(
    world: World, fake_openai: FakeOpenAI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def build(preset: Any, job: Any, key: str | None) -> Provider:
        return OpenAIProvider(
            base_url=fake_openai.base_url, key=key, auth="bearer", capability="json_schema"
        )

    monkeypatch.setattr(doctor, "build_provider", build)
    fake_openai.script(Status(404))
    checks = await doctor.run_checks(world.settings, now_ms=now_ms())
    model = by_name(checks)["model triage and digest"]
    assert (model.status, model.summary) == (
        "warn",
        "The model provider does not list its models, so the key could not be checked.",
    )
    assert [r.path for r in fake_openai.requests] == ["/v1/models"]
    assert doctor.exit_code(checks) == 0
    assert PROVIDER_KEY not in doctor.render(checks)


async def test_another_refusal_of_the_model_list_still_fails(world: World) -> None:
    world.model.script(Status(400))
    model = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))[
        "model triage and digest"
    ]
    assert (model.status, model.summary) == ("fail", "The model provider refused the request.")


async def test_missing_database_fails_with_a_fix(settings: Settings) -> None:
    checks = await doctor.run_checks(settings, now_ms=now_ms())
    database = by_name(checks)["database"]
    assert database.status == "fail" and database.fix == "Start the hub once to make it."
    assert doctor.exit_code(checks) == 1
    assert not settings.database_path.exists()


async def test_older_and_newer_databases_fail_with_their_fixes(
    settings: Settings, engine: AsyncEngine
) -> None:
    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE alembic_version SET version_num = '0001'")
    older = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["database"]
    assert (older.status, older.fix) == ("fail", "Start the hub to upgrade it.")

    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE alembic_version SET version_num = '9999'")
    newer = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["database"]
    assert newer.status == "fail" and newer.fix is not None
    assert "9999" in newer.fix and "newer" in newer.fix


async def test_wrong_key_fails_and_writes_nothing(
    settings: Settings, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        await check_key(conn, box)
    await engine.dispose()
    before = fingerprint(settings.database_path)
    other = settings.model_copy(
        update={
            "secret_key": load_settings(
                {"PANOPTES_SECRET_KEY": "another-synthetic-secret-key-0123456789"}
            ).secret_key
        }
    )

    checks = await doctor.run_checks(other, now_ms=now_ms())

    key = by_name(checks)["secret key"]
    assert (key.status, key.fix) == ("fail", KEY_MISMATCH)
    assert doctor.exit_code(checks) == 1
    assert fingerprint(settings.database_path) == before
    assert not (settings.data_dir / KEY_FILE).exists()


async def test_no_key_at_all_fails_and_makes_none(settings: Settings, engine: AsyncEngine) -> None:
    keyless = settings.model_copy(update={"secret_key": None})
    checks = await doctor.run_checks(keyless, now_ms=now_ms())
    key = by_name(checks)["secret key"]
    assert key.status == "fail" and key.fix
    assert not (settings.data_dir / KEY_FILE).exists()


async def test_an_unchecked_key_is_a_warning(settings: Settings, engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(delete(schema.settings).where(schema.settings.c.key == CHECK_KEY))
    key = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["secret key"]
    assert (key.status, key.summary) == ("warn", "The hub has not yet checked this key.")


def writes_seen(watcher: sqlite3.Connection) -> int:
    # SQLite moves this on a connection whenever another connection commits, the hub's writes
    # into the WAL included, which leave the main file as it was.
    version: int = watcher.execute("PRAGMA data_version").fetchone()[0]
    return version


async def quiet(watcher: sqlite3.Connection) -> int:
    """The write counter once the hub has gone a quarter of a second without writing."""
    seen = writes_seen(watcher)
    for _ in range(100):
        await asyncio.sleep(0.25)
        now = writes_seen(watcher)
        if now == seen:
            return now
        seen = now
    raise AssertionError("the hub kept writing")


async def test_does_not_change_the_database(
    world: World, app: FastAPI, engine: AsyncEngine
) -> None:
    async with app.router.lifespan_context(app):
        for _ in range(200):
            async with engine.connect() as conn:
                if (await conn.execute(select(schema.runs.c.id))).first() is not None:
                    break
            await asyncio.sleep(0.05)
        with closing(sqlite3.connect(world.settings.database_path)) as watcher:
            before_writes = await quiet(watcher)
            before = fingerprint(world.settings.database_path)
            await doctor.run_checks(world.settings, now_ms=now_ms())
            after = fingerprint(world.settings.database_path)
            after_writes = writes_seen(watcher)
            # The counter does see a write from another connection, such as doctor's would be.
            async with engine.begin() as conn:
                await set_setting(conn, "doctor.test", True)
            written = writes_seen(watcher)
    assert after == before
    assert after_writes == before_writes
    assert written != after_writes


async def test_a_key_not_compared_is_a_warning(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreadable(conn: Any, box: Any) -> bool:
        raise OperationalError("SELECT", {}, sqlite3.OperationalError("disk I/O error"))

    monkeypatch.setattr(doctor, "key_matches", unreadable)
    found = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))
    assert (found["secret key"].status, found["secret key"].summary) == (
        "warn",
        "Loaded, but not compared: the database could not be read.",
    )
    assert found["reading the database"].status == "fail"


def test_every_settings_page_a_fix_names_is_one_of_the_web_apps() -> None:
    index = Path(__file__).parents[2] / "web" / "src" / "settings" / "index.tsx"
    titles = set(re.findall(r'title: "([^"]+)"', index.read_text()))
    # With string literals split over lines joined again.
    source = re.sub(r'"\n\s*"', "", Path(doctor.__file__).read_text())
    named = [source[at.end() :] for at in re.finditer("in Settings, ", source)]
    assert len(named) == 15
    for rest in named:
        assert any(rest.startswith(title) for title in titles), rest[:40]


async def test_heartbeat_url_and_channel_password_in_no_output(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    checks = await doctor.run_checks(world.settings, now_ms=now_ms())
    said = "\n".join(
        [doctor.render(checks), json.dumps(doctor.as_json(checks))]
        + [record.getMessage() for record in caplog.records]
    )
    for secret in ("test-heartbeat-not-real", CHANNEL_PASSWORD, PROVIDER_KEY, HA_TOKEN):
        assert secret not in said


async def test_unreachable_source_fails_with_its_sentence(world: World) -> None:
    world.home_assistant.refuse_token = True
    checks = await doctor.run_checks(world.settings, now_ms=now_ms())
    source = by_name(checks)["source Home"]
    assert (source.status, source.summary) == ("fail", AUTH) and source.fix
    assert HA_TOKEN not in doctor.render(checks)
    assert doctor.exit_code(checks) == 1


async def test_a_turned_off_source_is_not_checked(world: World, engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        local = await store.get_local_source(conn)
        assert local is not None
        await store.set_source_enabled(conn, local.id, False, now_ms())
    names = [c.name for c in await doctor.run_checks(world.settings, now_ms=now_ms())]
    assert "source fakehost" not in names and "source Home" in names


async def test_a_stale_backup_and_a_failed_heartbeat_warn(
    world: World, engine: AsyncEngine
) -> None:
    later = now_ms() + 40 * 3_600_000
    async with engine.begin() as conn:
        await record_ping(conn, later, "status")
    found = by_name(await doctor.run_checks(world.settings, now_ms=later))
    assert found["backups"].status == "warn" and found["backups"].fix
    heartbeat = found["heartbeat"]
    assert heartbeat.status == "warn"
    assert "The monitor answered with an error status." in heartbeat.summary


async def test_low_space_fails(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = shutil.disk_usage("/")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage._replace(free=100))
    space = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))["free space"]
    assert space.status == "fail" and space.fix


async def test_a_heartbeat_not_set_warns_naming_its_page(
    settings: Settings, engine: AsyncEngine, box: Any
) -> None:
    async with engine.begin() as conn:
        await check_key(conn, box)
    heartbeat = by_name(await doctor.run_checks(settings, now_ms=now_ms()))["heartbeat"]
    assert (heartbeat.status, heartbeat.summary) == (
        "warn",
        "Not set, so nothing would notice if the hub stopped.",
    )
    assert heartbeat.fix is not None and "Settings, Heartbeat" in heartbeat.fix


async def test_registration_left_on_is_a_warning_naming_the_access_page(
    world: World, engine: AsyncEngine
) -> None:
    found = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))["registration"]
    assert (found.status, found.summary) == ("ok", "Clients cannot register themselves.")
    async with engine.begin() as conn:
        await set_registration(conn, on=True)
    found = by_name(await doctor.run_checks(world.settings, now_ms=now_ms()))["registration"]
    assert found.status == "warn"
    assert found.summary == "Clients may register themselves; 0 are registered."
    assert found.fix is not None and "Settings, Access" in found.fix
