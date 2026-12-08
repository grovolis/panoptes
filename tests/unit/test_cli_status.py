import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from accounts import BOX, SECRET_KEY
from fakes.notify import FakeWebhook
from panoptes.cli import main
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.notify.message import Message, Section
from panoptes.store.notify import (
    Assignment,
    add_channel,
    create_notification,
    recent_deliveries,
)

H = 3_600_000


def now_ms() -> int:
    return time.time_ns() // 1_000_000


async def insert(engine: AsyncEngine, table: sa.Table, **values: Any) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(sa.insert(table).values(**values).returning(table.c[0]))
        return int(result.scalar_one())


def stream_row(source_id: int, key: str, **values: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source_id": source_id,
        "key": key,
        "name": key,
        "container_id": "c" * 64,
        "image": "example/app:1.0",
        "image_id": "sha256:" + "ab" * 32,
        "created_ms": 0,
        "log_driver": "json-file",
        "logs_available": True,
        "status": "running",
        "restart_count": 0,
        "restart_samples": [],
        "first_seen_ms": 0,
        "last_listed_ms": 0,
    }
    return row | values


def issue_row(source_id: int, stream_id: int | None, key: str, **values: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source_id": source_id,
        "stream_id": stream_id,
        "kind": "log",
        "key": key,
        "title": "ERROR job <n> failed",
        "status": "untriaged",
        "first_seen_ms": now_ms() - 2 * H,
        "last_seen_ms": now_ms() - 60_000,
        "count": 7,
        "episode_started_ms": 0,
        "returns": [],
    }
    return row | values


@pytest.fixture
def data_dir(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(settings.data_dir))
    # Never the Docker of the machine running the tests.
    monkeypatch.setenv("PANOPTES_DOCKER_HOST", "none")
    monkeypatch.setenv("PANOPTES_SECRET_KEY", SECRET_KEY)
    return settings.data_dir


@pytest.fixture
async def watched(engine: AsyncEngine) -> None:
    t = now_ms()
    source = await insert(
        engine,
        schema.sources,
        kind="docker_local",
        name="dockerhost",
        config={},
        created_ms=t - 48 * H,
        first_read_ms=None,
        last_ok_ms=t - 60_000,
    )
    app = await insert(engine, schema.streams, **stream_row(source, "shop/app", last_event_ms=t))
    await insert(
        engine,
        schema.streams,
        **stream_row(source, "syslogged", logs_available=False, log_driver="syslog"),
    )
    await insert(engine, schema.streams, **stream_row(source, "quiet", ignored=True))
    await insert(engine, schema.streams, **stream_row(source, "old", gone=True, status="exited"))
    hour = t - t % H
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_hours),
            [
                {"stream_id": app, "hour_ms": hour, "events": 40, "candidates": 1},
                {"stream_id": app, "hour_ms": hour - 5 * H, "events": 1000, "candidates": 9},
            ],
        )
    await insert(engine, schema.issues, **issue_row(source, app, "f" * 32))
    await insert(
        engine,
        schema.issues,
        **issue_row(
            source,
            app,
            "obs:restart_loop",
            kind="observation",
            title="The container keeps restarting",
            hard_rule=True,
        ),
    )
    await insert(engine, schema.issues, **issue_row(source, app, "e" * 32, status="resolved"))
    await insert(
        engine,
        schema.runs,
        started_ms=t - 5_000,
        finished_ms=t - 3_000,
        events_read=120,
        candidates=4,
        patterns=3,
        known_or_ignored=1,
        new_issues=2,
        truncated_streams=0,
        error="dockerhost, shop/app: something plain went wrong",
    )


async def cli(*args: str) -> int:
    # In a thread of its own, since each command runs its own event loop.
    return await asyncio.to_thread(main, list(args))


async def status(capsys: pytest.CaptureFixture[str], *args: str) -> str:
    capsys.readouterr()
    assert await cli("status", *args) == 0
    return capsys.readouterr().out


async def test_status_json_shape(
    data_dir: Path, watched: None, capsys: pytest.CaptureFixture[str]
) -> None:
    out = json.loads(await status(capsys, "--json"))
    assert set(out) == {"sources", "streams", "last_run", "issues"}
    [source] = out["sources"]
    assert source["name"] == "dockerhost" and source["error"] is None
    streams = {s["key"]: s for s in out["streams"]}
    assert set(streams) == {"shop/app", "syslogged", "quiet", "old"}
    app = streams["shop/app"]
    assert app["state"] == "running" and app["no_logs"] is None
    assert 40 <= app["events_last_hour"] <= 1040 and app["last_event_age_s"] is not None
    assert "syslog" in streams["syslogged"]["no_logs"]
    assert "ignored" in streams["quiet"]["no_logs"] and streams["old"]["state"] == "gone"
    run = out["last_run"]
    assert (run["events_read"], run["new_issues"]) == (120, 2)
    assert run["errors"] == ["dockerhost, shop/app: something plain went wrong"]
    issues = {i["key"]: i for i in out["issues"]}
    assert set(issues) == {"f" * 32, "obs:restart_loop"}
    assert issues["obs:restart_loop"]["hard_rule"] is True
    assert issues["f" * 32]["stream"] == "shop/app" and issues["f" * 32]["count"] == 7


async def test_status_text_lists_what_it_knows(
    data_dir: Path, watched: None, capsys: pytest.CaptureFixture[str]
) -> None:
    out = await status(capsys)
    for expected in (
        "dockerhost (Docker)",
        "shop/app",
        "logs unavailable",
        "something plain went wrong",
        "ERROR job <n> failed",
        "The container keeps restarting",
        "untriaged",
    ):
        assert expected in out
    assert "e" * 32 not in out


async def test_status_text_counts_the_gone_streams_without_listing_them(
    data_dir: Path, watched: None, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    out = await status(capsys)
    assert "dockerhost / quiet" in out
    assert "dockerhost / old" not in out
    assert "  1 gone and not listed.\n" in out
    async with engine.begin() as conn:
        await conn.execute(sa.update(schema.streams).values(gone=True))
    out = await status(capsys)
    assert "dockerhost /" not in out.split("Last run")[0]
    assert "  4 gone and not listed.\n" in out and "No streams yet." not in out
    async with engine.begin() as conn:
        await conn.execute(sa.update(schema.streams).values(gone=False))
    assert "gone" not in await status(capsys)


async def test_status_escapes_control_characters(
    data_dir: Path, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    source = await insert(
        engine,
        schema.sources,
        kind="docker_local",
        name="host\x1b[2J",
        config={},
        created_ms=0,
        first_read_ms=0,
        first_look_ms=0,
    )
    await insert(engine, schema.issues, **issue_row(source, None, "k", title="bad\x07\x1b]0;x"))
    out = await status(capsys)
    assert "\x1b" not in out and "\x07" not in out and "host\\x1b[2J" in out


async def test_status_on_a_database_with_no_runs_says_so(
    data_dir: Path, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    out = await status(capsys)
    assert "No run has finished yet" in out
    assert json.loads(await status(capsys, "--json")) == {
        "sources": [],
        "streams": [],
        "last_run": None,
        "issues": [],
    }


def test_status_without_a_database_is_one_plain_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PANOPTES_DATA_DIR", str(tmp_path))
    assert main(["status"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("panoptes: error: ") and str(tmp_path) in err and err.count("\n") == 1
    assert not (tmp_path / "panoptes.db").exists()


async def test_status_leaves_the_database_as_it_was(
    data_dir: Path, engine: AsyncEngine, watched: None, capsys: pytest.CaptureFixture[str]
) -> None:
    await engine.dispose()
    database = data_dir / "panoptes.db"
    before = database.read_bytes()
    database.chmod(0o444)
    try:
        assert "shop/app" in await status(capsys)
    finally:
        database.chmod(0o644)
    assert database.read_bytes() == before


async def test_run_once_prints_the_summary(
    data_dir: Path, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert await cli("run-once", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run_id"] == 1 and out["events_read"] == 0 and out["errors"] == []
    assert await cli("run-once") == 0
    text = capsys.readouterr().out
    assert "Run 2" in text and "events read" in text
    assert "No run has finished yet" not in await status(capsys)


async def test_run_once_reports_another_run_in_progress(
    data_dir: Path, engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.settings).values(
                key="lease.run", value={"holder": "other", "expires_ms": now_ms() + 600_000}
            )
        )
    capsys.readouterr()
    assert await cli("run-once") == 1
    out = capsys.readouterr().out
    assert "not recorded" in out and "Another run is in progress" in out
    # A dry run that did not happen has no report of what it would have sent.
    assert await cli("run-once", "--dry-run") == 1
    out = capsys.readouterr().out
    assert "Another run is in progress" in out and "request" not in out.lower()
    assert await cli("run-once", "--dry-run", "--json") == 1
    found = json.loads(capsys.readouterr().out)
    assert found["run_id"] is None and found["dry_run"] is None


# The commands that read the database must not slow down the health check, which shares the
# module they are defined in.
def test_status_and_run_once_import_lazily() -> None:
    script = (
        "import sys\n"
        "import panoptes.cli\n"
        "heavy = ('fastapi', 'sqlalchemy', 'uvicorn', 'alembic', 'pydantic', 'pydantic_settings',\n"
        "         'httpx', 'panoptes.pipeline', 'panoptes.store', 'panoptes.sources')\n"
        "print('imported:', *[name for name in heavy if name in sys.modules])\n"
    )
    result = subprocess.run(  # noqa: S603  (runs this interpreter on a fixed script)
        [sys.executable, "-c", script],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert result.stdout.splitlines()[-1] == "imported:"


async def channel_with_a_notification(
    engine: AsyncEngine, url: str, *, made_by_the_pass: bool = False
) -> None:
    async with engine.begin() as conn:
        found = await add_channel(
            conn,
            BOX,
            name="Phone",
            kind="apprise",
            assignment=Assignment(True, False, False),
            url=url,
            now_ms=now_ms(),
        )
        await notification(conn, found.id, "Disk full on web", made_by_the_pass=made_by_the_pass)


async def notification(
    conn: AsyncConnection, channel_id: int, title: str, *, made_by_the_pass: bool
) -> None:
    # Until the pass makes notifications of its own, one made during it is one made later than
    # the command starts, and due by then.
    made_ms = now_ms() + (60_000 if made_by_the_pass else -60_000)
    message = Message(title, (Section("Summary", "No space @here", True),), None)
    found = await create_notification(conn, "alert", message, now_ms=made_ms, channels=[channel_id])
    await conn.execute(
        sa.update(schema.deliveries)
        .where(schema.deliveries.c.notification_id == found)
        .values(next_attempt_ms=now_ms() - 60_000)
    )


async def test_run_once_delivers_what_is_due(
    data_dir: Path,
    engine: AsyncEngine,
    fake_webhook: FakeWebhook,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await channel_with_a_notification(engine, fake_webhook.url())
    assert await cli("run-once") == 0
    [posted] = fake_webhook.posts
    assert posted.body["title"] == "Disk full on web"


async def test_run_once_dry_run_prints_notifications(
    data_dir: Path,
    engine: AsyncEngine,
    fake_webhook: FakeWebhook,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await channel_with_a_notification(engine, fake_webhook.url(), made_by_the_pass=True)
    capsys.readouterr()
    assert await cli("run-once", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Notification to Phone, not sent:" in out
    assert "Disk full on web\nSummary\nNo space @\\u200bhere" in out
    assert "1 notification would have been sent." in out
    assert fake_webhook.posts == []
    async with engine.connect() as conn:
        [row] = await recent_deliveries(conn)
    assert row.status == "logged"


async def test_run_once_dry_run_leaves_older_deliveries_for_the_hub(
    data_dir: Path,
    engine: AsyncEngine,
    fake_webhook: FakeWebhook,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await channel_with_a_notification(engine, fake_webhook.url())
    async with engine.begin() as conn:
        await notification(conn, 1, "Made by the pass", made_by_the_pass=True)
    capsys.readouterr()
    assert await cli("run-once", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Made by the pass" in out and "Disk full on web" not in out
    assert "1 notification would have been sent." in out
    async with engine.connect() as conn:
        rows = {row.title: row.status for row in await recent_deliveries(conn)}
    assert rows == {"Made by the pass": "logged", "Disk full on web": "pending"}
    assert fake_webhook.posts == []


async def test_run_once_dry_run_json_holds_the_notifications(
    data_dir: Path,
    engine: AsyncEngine,
    fake_webhook: FakeWebhook,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await channel_with_a_notification(engine, fake_webhook.url(), made_by_the_pass=True)
    capsys.readouterr()
    assert await cli("run-once", "--dry-run", "--json") == 0
    found = json.loads(capsys.readouterr().out)
    assert found["dry_run"]["notifications"] == [
        {"channel": "Phone", "text": "Disk full on web\nSummary\nNo space @\u200bhere"}
    ]
    assert fake_webhook.posts == []
