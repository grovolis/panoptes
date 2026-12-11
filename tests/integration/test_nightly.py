"""The nightly step: a copy, the pruning, then housekeeping, once a day."""

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock
from panoptes import nightly as nightly_module
from panoptes.api.app import hub_notifier
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.db.migrate import head_revision
from panoptes.nightly import LAST_DAY, Nightly
from panoptes.store.notify import set_notification_settings
from panoptes.triage.dryrun import DryRunLog
from seed import DAY as DAY_MS
from seed import Seed

DAY = date(2027, 1, 15)


@pytest.fixture(autouse=True)
async def utc(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "UTC"})


async def last_day(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                sa.select(schema.settings.c.value).where(schema.settings.c.key == LAST_DAY)
            )
        ).scalar()


async def notices(engine: AsyncEngine) -> list[str | None]:
    n = schema.notifications.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(n.dedupe_key).where(n.kind == "notice"))
        return list(rows.scalars())


async def test_writes_a_named_copy_and_records_the_day(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    nightly = Nightly(engine, settings.database_path)
    assert await nightly(clock()) is True
    name = f"panoptes-nightly-{DAY.isoformat()}-r{head_revision()}.db"
    assert (settings.database_path.parent / "backups" / name).is_file()
    assert await last_day(engine) == DAY.isoformat()
    assert await notices(engine) == []


async def test_a_second_tick_the_same_day_does_nothing(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    nightly = Nightly(engine, settings.database_path)
    assert await nightly(clock()) is True
    assert await nightly(clock() + 60_000) is False


async def test_waits_until_half_past_three(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    clock.now_ms = 1_799_999_999_000 - 5 * 3_600_000  # 02:59:59 on the 15th, UTC
    nightly = Nightly(engine, settings.database_path)
    assert await nightly(clock()) is False
    assert await last_day(engine) is None
    assert not (settings.database_path.parent / "backups").exists()


async def test_a_failed_copy_is_one_attempt_and_raises_the_notice(
    engine: AsyncEngine, settings: Settings, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    # A file where the folder should be, so that the copy cannot be made.
    (settings.database_path.parent / "backups").write_text("not a folder")
    nightly = Nightly(engine, settings.database_path)
    with caplog.at_level(logging.WARNING):
        assert await nightly(clock()) is True
    assert await notices(engine) == [f"backup:{DAY.isoformat()}"]
    assert await last_day(engine) == DAY.isoformat()
    assert "backups" not in caplog.text
    assert await nightly(clock() + 60_000) is False
    assert await notices(engine) == [f"backup:{DAY.isoformat()}"]


async def test_housekeeping_runs_after_the_copy(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    calls: list[tuple[AsyncEngine, int, bool]] = []
    folder = settings.database_path.parent / "backups"

    async def housekeep(given: AsyncEngine, now_ms: int, **_: object) -> None:
        calls.append((given, now_ms, any(folder.glob("panoptes-nightly-*.db"))))

    assert await Nightly(engine, settings.database_path, housekeep=housekeep)(clock()) is True
    assert calls == [(engine, clock(), True)]


async def test_the_night_leaves_the_query_planner_its_statistics(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    async with engine.connect() as conn:
        before = (
            await conn.exec_driver_sql(
                "SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_stat1'"
            )
        ).scalar()
    assert before == 0
    assert await Nightly(engine, settings.database_path)(clock()) is True
    async with engine.connect() as conn:
        stats = (await conn.exec_driver_sql("SELECT count(*) FROM sqlite_stat1")).scalar()
    assert stats is not None and stats > 0


async def test_learning_is_started_after_housekeeping(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    order: list[str] = []

    async def housekeep(_engine: AsyncEngine, _now_ms: int, **_: object) -> None:
        order.append("housekeep")

    def learn(now_ms: int) -> bool:
        order.append("learn")
        assert now_ms == clock()
        return True

    nightly = Nightly(engine, settings.database_path, housekeep=housekeep, learn=learn)
    assert await nightly(clock()) is True
    assert order == ["housekeep", "learn"]


async def test_a_failing_learn_step_still_counts_as_run(
    engine: AsyncEngine, settings: Settings, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    def learn(_now_ms: int) -> bool:
        raise RuntimeError("a message that could quote a log line")

    nightly = Nightly(engine, settings.database_path, learn=learn)
    with caplog.at_level(logging.WARNING):
        assert await nightly(clock()) is True
    assert await last_day(engine) == DAY.isoformat()
    assert "RuntimeError" in caplog.text
    assert "could quote" not in caplog.text
    assert await nightly(clock() + 60_000) is False


async def test_housekeeping_runs_even_when_the_copy_fails(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    (settings.database_path.parent / "backups").write_text("not a folder")
    calls: list[int] = []

    async def housekeep(_engine: AsyncEngine, now_ms: int, **_: object) -> None:
        calls.append(now_ms)

    assert await Nightly(engine, settings.database_path, housekeep=housekeep)(clock()) is True
    assert calls == [clock()]


async def test_a_long_copy_marks_progress_for_a_bounded_time(
    engine: AsyncEngine, settings: Settings, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow_copy(_path: object, _day: date) -> None:
        time.sleep(0.4)

    monkeypatch.setattr(nightly_module, "_copy", slow_copy)
    monkeypatch.setattr(nightly_module, "COPY_PROGRESS_SECONDS", 0.02)
    # A copy that never ends must not keep the heartbeat going for ever.
    monkeypatch.setattr(nightly_module, "COPY_MARKS", 3)
    marks: list[None] = []
    nightly = Nightly(engine, settings.database_path, progress=lambda: marks.append(None))
    assert await nightly(clock()) is True
    assert len(marks) == 3


async def test_housekeeping_marks_progress_between_chunks(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    marks: list[None] = []

    async def housekeep(
        _engine: AsyncEngine,
        _now_ms: int,
        *,
        between_chunks: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        assert between_chunks is not None
        await between_chunks()
        await between_chunks()

    nightly = Nightly(
        engine, settings.database_path, housekeep=housekeep, progress=lambda: marks.append(None)
    )
    assert await nightly(clock()) is True
    assert len(marks) == 2


async def test_old_copies_are_pruned(engine: AsyncEngine, settings: Settings, clock: Clock) -> None:
    folder = settings.database_path.parent / "backups"
    folder.mkdir()
    old = [f"panoptes-nightly-2027-01-0{n}-r0001.db" for n in range(1, 8)]
    for name in old:
        (folder / name).write_bytes(b"")
    await Nightly(engine, settings.database_path)(clock())
    names = sorted(path.name for path in folder.iterdir())
    assert len(names) == 7
    assert old[0] not in names
    assert f"panoptes-nightly-{DAY.isoformat()}-r{head_revision()}.db" in names


async def test_housekeeping_runs_even_when_the_notice_fails(
    engine: AsyncEngine,
    settings: Settings,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (settings.database_path.parent / "backups").write_text("not a folder")

    async def unrecordable(*_args: object) -> None:
        raise RuntimeError("a message that could name /data/backups")

    monkeypatch.setattr(nightly_module, "backup_failed", unrecordable)
    calls: list[int] = []

    async def housekeep(_engine: AsyncEngine, now_ms: int, **_: object) -> None:
        calls.append(now_ms)

    nightly = Nightly(engine, settings.database_path, housekeep=housekeep)
    with caplog.at_level(logging.WARNING):
        assert await nightly(clock()) is True
    assert calls == [clock()]
    assert "RuntimeError" in caplog.text
    assert "a message that could name" not in caplog.text
    # Still one attempt for the day.
    assert await nightly(clock() + 60_000) is False
    assert calls == [clock()]


async def test_the_hub_notifier_copies_and_housekeeps_at_half_past_three(
    engine: AsyncEngine, settings: Settings, clock: Clock
) -> None:
    seed = Seed(engine, clock())
    await seed.run(clock() - 100 * DAY_MS)
    kept = await seed.run(clock() - DAY_MS)
    clock.now_ms = 1_799_999_999_000 - 5 * 3_600_000  # 02:59:59 on the 15th, UTC
    notifier = hub_notifier(engine, BOX, clock, DryRunLog(), database_path=settings.database_path)
    folder = settings.database_path.parent / "backups"
    await notifier.tick()
    assert not folder.exists()
    assert await last_day(engine) is None

    clock.now_ms = 1_800_000_000_000 - 4 * 3_600_000 - 30 * 60_000  # 03:30, UTC
    await notifier.tick()

    assert any(folder.glob(f"panoptes-nightly-{DAY.isoformat()}-r*.db"))
    async with engine.connect() as conn:
        runs = (await conn.execute(sa.select(schema.runs.c.id))).scalars().all()
    assert runs == [kept]
