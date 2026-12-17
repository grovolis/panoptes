"""The severity a watch gives, as SQL kept with a verdict, agrees with the Python order case for
case, and a watch on a topic matches the topic the same verdict writes."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store.triage import Verdict, refresh_severity, write_verdict
from panoptes.triage.severity import Severity, base_severity
from seed import Seed
from watch_cases import WATCH_CASES

T = 1_800_000_000_000


def _verdict(base: Severity, topic: str | None = None) -> Verdict:
    return Verdict(
        severity=base,
        model_severity=base,
        summary="The job stopped.",
        cause="",
        next_step="",
        by="model",
        note=None,
        model="example-model",
        base=base,
        topic=topic,
    )


async def _watch(seed: Seed, issue: dict[str, Any], loud: str, cadence: str) -> None:
    await seed.insert(
        schema.watches,
        scope="issue",
        source_id=issue["source_id"],
        stream_id=issue["stream_id"],
        kind="log",
        key=issue["key"],
        title="A job",
        loud=loud,
        cadence=cadence,
        every_minutes=60 if cadence in ("again", "lasts", "escalate") else None,
        origin="owner",
        created_ms=T,
        changed_ms=T,
    )


async def _severity(engine: AsyncEngine, issue_id: int) -> Severity:
    async with engine.connect() as conn:
        found = await conn.scalar(
            sa.select(schema.issues.c.severity).where(schema.issues.c.id == issue_id)
        )
    assert isinstance(found, str)
    return Severity(found)


@pytest.mark.parametrize(("changes", "expected"), WATCH_CASES)
async def test_the_kept_severity_follows_the_same_table(
    engine: AsyncEngine, changes: dict[str, Any], expected: Severity
) -> None:
    seed = Seed(engine, T)
    source = await seed.source()
    stream = await seed.stream(source, "worker", pin=changes.get("stream_pin"))
    flapping = changes.get("flapping", False)
    issue_id = await seed.issue(
        source,
        stream,
        "A job",
        status="new",
        pin=changes.get("issue_pin"),
        flapping=flapping,
        hard_rule=changes.get("hard_rule", False),
    )
    issue = {"source_id": source, "stream_id": stream, "key": "log:A job"}
    for loud, cadence in changes.get("watched", []):
        await _watch(seed, issue, loud, cadence)
    base = base_severity(
        model=changes.get("model"),
        hard_rule=changes.get("hard_rule", False),
        silent=changes.get("silent", False),
        flapping=flapping,
        below_triage_level=changes.get("below_triage_level", False),
    )
    async with engine.begin() as conn:
        await write_verdict(
            conn, issue_id, "new", _verdict(base), reason="new", baseline=False, now_ms=T
        )
    assert await _severity(engine, issue_id) is expected
    # Judged again from the kept base, as after a pin or a watch changes, it comes to the same.
    async with engine.begin() as conn:
        await refresh_severity(conn, [issue_id])
    assert await _severity(engine, issue_id) is expected


async def test_a_topic_watch_matches_the_topic_its_verdict_writes(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    source = await seed.source()
    other = await seed.source("other")
    stream = await seed.stream(source, "backup")
    issue_id = await seed.issue(source, stream, "Skipped 3 files", status="new")
    elsewhere = await seed.issue(other, None, "Skipped 2 files", status="new")
    for scope, source_id in (("topic_host", source), ("topic", None)):
        await seed.insert(
            schema.watches,
            scope=scope,
            source_id=source_id,
            topic="Disk warnings" if scope == "topic" else "BACKUP WARNINGS",
            title="Backup warnings",
            loud="digest" if scope == "topic" else "alert",
            cadence="once",
            origin="owner",
            created_ms=T,
            changed_ms=T,
        )
    async with engine.begin() as conn:
        written = await write_verdict(
            conn,
            issue_id,
            "new",
            _verdict(Severity.IGNORE, topic="backup warnings"),
            reason="new",
            baseline=False,
            now_ms=T,
        )
        quiet = await write_verdict(
            conn,
            elsewhere,
            "new",
            _verdict(Severity.IGNORE, topic="Backup warnings"),
            reason="new",
            baseline=False,
            now_ms=T,
        )
    assert written is not None and written.severity is Severity.ALERT and written.alert
    # The host's watch is on another host, and the one anywhere is on another topic.
    assert quiet is not None and quiet.severity is Severity.IGNORE


async def test_an_issue_with_no_topic_matches_no_topic_watch(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    source = await seed.source()
    issue_id = await seed.issue(source, None, "A job", status="new", topic="")
    await seed.insert(
        schema.watches,
        scope="topic",
        topic="Anything",
        title="Anything",
        loud="alert",
        cadence="once",
        origin="owner",
        created_ms=T,
        changed_ms=T,
    )
    async with engine.begin() as conn:
        written = await write_verdict(
            conn,
            issue_id,
            "new",
            _verdict(Severity.DIGEST, topic=""),
            reason="new",
            baseline=False,
            now_ms=T,
        )
    assert written is not None and written.severity is Severity.DIGEST
