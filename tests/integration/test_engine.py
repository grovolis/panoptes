from sqlalchemy.ext.asyncio import AsyncEngine


async def test_engine_applies_pragmas(engine: AsyncEngine) -> None:
    async with engine.connect() as c:
        assert (await c.exec_driver_sql("PRAGMA journal_mode")).scalar() == "wal"
        assert (await c.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
        assert (await c.exec_driver_sql("PRAGMA busy_timeout")).scalar() == 5000
