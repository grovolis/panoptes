"""Rows written straight into a migrated database, for the tests of what the dashboard and the
issue pages read. Every name and value is synthetic."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from panoptes.db import schema

MIN = 60_000
H = 60 * MIN
DAY = 24 * H


async def watched(conn: AsyncConnection, source_id: int, now_ms: int) -> int:
    """The source as one Panoptes has watched for a week: its first read and its first look are
    behind it, so that what a pass finds now is news. The journeys start from here."""
    week_ago = now_ms - 7 * DAY
    await conn.execute(
        sa.update(schema.sources)
        .where(schema.sources.c.id == source_id)
        .values(first_read_ms=week_ago, first_look_ms=week_ago)
    )
    return source_id


class Seed:
    def __init__(self, engine: AsyncEngine, now_ms: int) -> None:
        self.engine = engine
        self.now_ms = now_ms

    async def insert(self, table: sa.Table, **values: Any) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(sa.insert(table).values(**values).returning(table.c[0]))
            return int(result.scalar_one())

    async def put(self, table: sa.Table, **values: Any) -> None:
        """A row of a table not keyed by an id."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(table).values(**values))

    async def update(self, table: sa.Table, row_id: int, **values: Any) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(table).where(table.c.id == row_id).values(**values))

    async def source(self, name: str = "nas", **values: Any) -> int:
        row: dict[str, Any] = {
            "kind": "docker_local",
            "name": name,
            "config": {},
            "created_ms": self.now_ms - 10 * DAY,
            "first_read_ms": self.now_ms - 10 * DAY,
            "first_look_ms": self.now_ms - 10 * DAY,
            "last_ok_ms": self.now_ms - MIN,
        }
        return await self.insert(schema.sources, **(row | values))

    async def stream(self, source_id: int, name: str, **values: Any) -> int:
        row: dict[str, Any] = {
            "source_id": source_id,
            "key": f"name:{name}",
            "name": name,
            "container_id": "0" * 64,
            "image": "example/app:1.0",
            "image_id": "sha256:" + "ab" * 32,
            "created_ms": self.now_ms - 9 * DAY,
            "log_driver": "json-file",
            "logs_available": True,
            "status": "running",
            "restart_count": 0,
            "restart_samples": [],
            "first_seen_ms": self.now_ms - 9 * DAY,
            "last_listed_ms": self.now_ms - MIN,
            "last_event_ms": self.now_ms - 2 * MIN,
            "checkpoint": "{}",
        }
        if values.get("pin") is not None:
            row["pin_origin"] = "owner"
        return await self.insert(schema.streams, **(row | values))

    async def issue(self, source_id: int, stream_id: int | None, title: str, **values: Any) -> int:
        seen = values.pop("last_seen_ms", self.now_ms - 5 * MIN)
        row: dict[str, Any] = {
            "source_id": source_id,
            "stream_id": stream_id,
            "kind": "log",
            "key": f"log:{title}",
            "title": title,
            "level": 40,
            "status": "untriaged",
            "first_seen_ms": seen - H,
            "last_seen_ms": seen,
            "count": 1,
            "episode_started_ms": seen - H,
            "returns": [],
        }
        return await self.insert(schema.issues, **(row | values))

    async def observation(
        self, source_id: int, stream_id: int | None, key: str, **values: Any
    ) -> int:
        row = {"kind": "observation", "key": f"obs:{key}", "level": None}
        title = values.pop("title", f"observation {key}")
        return await self.issue(source_id, stream_id, title, **(row | values))

    async def spell(
        self, issue_id: int, started_ms: int, last_seen_ms: int, *, open: bool = False
    ) -> int:
        """An episode of an observation."""
        return await self.insert(
            schema.observation_spells,
            issue_id=issue_id,
            started_ms=started_ms,
            last_seen_ms=last_seen_ms,
            open=open,
        )

    async def run(self, started_ms: int, **values: Any) -> int:
        row: dict[str, Any] = {
            "started_ms": started_ms,
            "finished_ms": started_ms + 2_000,
            "events_read": 0,
            "candidates": 0,
            "patterns": 0,
            "known_or_ignored": 0,
            "new_issues": 0,
            "truncated_streams": 0,
        }
        return await self.insert(schema.runs, **(row | values))

    async def call(
        self, at_ms: int, run_id: int | None, cost_source: str, cost_micro: int = 0
    ) -> int:
        """A settled request to a model, with what its cost is known from."""
        return await self.insert(
            schema.model_calls,
            at_ms=at_ms,
            job="triage",
            preset="openai",
            model="test-model",
            run_id=run_id,
            outcome="ok",
            input_tokens=100,
            output_tokens=10,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost_micro=cost_micro,
            cost_source=cost_source,
        )

    async def hours(self, stream_id: int, hour_ms: int, events: int, candidates: int = 0) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                sa.insert(schema.stream_hours).values(
                    stream_id=stream_id, hour_ms=hour_ms, events=events, candidates=candidates
                )
            )

    async def digest(self, created_ms: int) -> int:
        return await self.insert(
            schema.digests,
            period_start_ms=created_ms - DAY,
            period_end_ms=created_ms,
            created_ms=created_ms,
            kind="list",
            items=[],
            counts={},
        )

    async def notification(self, kind: str, created_ms: int, **values: Any) -> int:
        row: dict[str, Any] = {
            "kind": kind,
            "created_ms": created_ms,
            "title": f"a {kind}",
            "message": {"title": f"a {kind}", "sections": []},
        }
        return await self.insert(schema.notifications, **(row | values))

    async def delivery(self, notification_id: int, status: str, **values: Any) -> int:
        row: dict[str, Any] = {"notification_id": notification_id, "status": status}
        return await self.insert(schema.deliveries, **(row | values))

    async def suggestion(self, kind: str = "test", key: str = "k1", **values: Any) -> int:
        row: dict[str, Any] = {
            "kind": kind,
            "dedupe_key": key,
            "title": "Test suggestion",
            "why": "Because.",
            "proposal": {},
            "evidence": {},
            "status": "open",
            "created_ms": self.now_ms,
        }
        return await self.insert(schema.suggestions, **(row | values))
