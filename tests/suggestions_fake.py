"""An applier for suggestions of kind `test`, which writes one row of `settings` when accepted and
removes it when undone, so that a test can tell whether what it wrote survived."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db import schema
from panoptes.store.suggestions import APPLIERS, Suggestion

KIND = "test"
KEY = "test.applied"


class FakeApplier:
    def __init__(self) -> None:
        self.applied = 0
        self.undone = 0
        # Raised after the write, so that a test sees whether the write was rolled back.
        self.fail_apply: Exception | None = None
        self.fail_undo: Exception | None = None

    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        self.applied += 1
        await conn.execute(
            sa.insert(schema.settings).values(key=KEY, value={"suggestion": suggestion.id})
        )
        if self.fail_apply is not None:
            raise self.fail_apply
        return {"key": KEY, "at": now_ms}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        self.undone += 1
        await conn.execute(
            sa.delete(schema.settings).where(schema.settings.c.key == applied["key"])
        )
        if self.fail_undo is not None:
            raise self.fail_undo


def register(monkeypatch: pytest.MonkeyPatch) -> FakeApplier:
    fake = FakeApplier()
    monkeypatch.setitem(APPLIERS, KIND, fake)
    return fake


async def written(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        found = await conn.scalar(
            sa.select(schema.settings.c.key).where(schema.settings.c.key == KEY)
        )
    return found is not None
