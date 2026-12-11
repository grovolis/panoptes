import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine


async def test_engine_applies_pragmas(engine: AsyncEngine) -> None:
    async with engine.connect() as c:
        assert (await c.exec_driver_sql("PRAGMA journal_mode")).scalar() == "wal"
        assert (await c.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
        assert (await c.exec_driver_sql("PRAGMA busy_timeout")).scalar() == 5000
        # NORMAL: under WAL a crash may lose the last commits but never corrupts the file.
        assert (await c.exec_driver_sql("PRAGMA synchronous")).scalar() == 1
        assert (await c.exec_driver_sql("PRAGMA cache_size")).scalar() == -8000
        assert (await c.exec_driver_sql("PRAGMA temp_store")).scalar() == 2
        assert (await c.exec_driver_sql("PRAGMA mmap_size")).scalar() == 128 * 1024 * 1024


async def test_a_failed_statement_does_not_carry_its_values(engine: AsyncEngine) -> None:
    # Uvicorn logs an unhandled error's text, and a bound value may be a secret or a token.
    value = "a bound value that must stay out of the message"
    with pytest.raises(OperationalError) as caught:
        async with engine.connect() as c:
            await c.execute(text("INSERT INTO no_such_table (x) VALUES (:x)"), {"x": value})
    assert value not in str(caught.value)
    assert "no_such_table" in str(caught.value)
