from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store import watches
from panoptes.store.triage import merge_topics
from seed import Seed

T = 1_800_000_000_000
LOUD = watches.Choice(loud="alert", cadence="once")


class Hub:
    """A host with a backup service whose judged issue was put in the digest."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.seed = Seed(engine, T)

    async def start(self) -> Hub:
        self.source = await self.seed.source("db-1")
        self.stream = await self.seed.stream(self.source, "backup")
        self.issue = await self.judged("Backup finished with skipped files")
        return self

    async def judged(self, title: str, **values: Any) -> int:
        row: dict[str, Any] = {
            "status": "open",
            "severity": "digest",
            "verdict": {"base": "digest", "summary": ""},
            "topic": "Backup warnings",
        }
        return await self.seed.issue(self.source, self.stream, title, **(row | values))

    async def severity(self, issue_id: int) -> str | None:
        async with self.engine.connect() as conn:
            found: str | None = await conn.scalar(
                sa.select(schema.issues.c.severity).where(schema.issues.c.id == issue_id)
            )
            return found

    async def make(
        self, scope: str = "issue", choice: watches.Choice = LOUD, issue_id: int | None = None
    ) -> watches.Watch:
        async with self.engine.begin() as conn:
            made = await watches.make(conn, issue_id or self.issue, scope, choice, T)
        assert made is not None
        return made


@pytest.fixture
async def hub(engine: AsyncEngine) -> Hub:
    return await Hub(engine).start()


async def test_the_ways_an_issue_can_be_watched(hub: Hub) -> None:
    async with hub.engine.connect() as conn:
        found = await watches.options(conn, hub.issue)
        missing = await watches.options(conn, 999)
    assert found == [
        watches.Option("issue", "Backup warnings"),
        watches.Option("topic_host", "Backup warnings"),
        watches.Option("topic", "Backup warnings"),
        watches.Option("stream", "backup"),
    ]
    assert missing is None


async def test_an_issue_without_a_topic_offers_no_topic(hub: Hub) -> None:
    bare = await hub.judged("Disk nearly full", topic="")
    async with hub.engine.connect() as conn:
        found = await watches.options(conn, bare)
    assert [(option.scope, option.title) for option in found or []] == [
        ("issue", "Disk nearly full"),
        ("stream", "backup"),
    ]
    with pytest.raises(ValueError, match="cannot be watched that way"):
        await hub.make("topic", issue_id=bare)


@pytest.mark.parametrize(
    ("scope", "columns"),
    [
        ("issue", {"kind": "log", "key": "log:Backup finished with skipped files", "topic": None}),
        ("topic_host", {"kind": None, "key": None, "stream_id": None, "topic": "Backup warnings"}),
        ("topic", {"source_id": None, "stream_id": None, "topic": "Backup warnings"}),
        ("stream", {"kind": None, "key": None, "topic": None}),
    ],
)
async def test_each_scope_keeps_what_it_matches_by(
    hub: Hub, scope: str, columns: dict[str, Any]
) -> None:
    made = await hub.make(scope)
    async with hub.engine.connect() as conn:
        row = (
            await conn.execute(sa.select(schema.watches).where(schema.watches.c.id == made.id))
        ).one()
    assert {name: getattr(row, name) for name in columns} == columns
    assert made.scope == scope
    assert made.from_issue_id == hub.issue
    assert made.origin == "owner"


async def test_making_one_raises_what_it_matches_at_once_and_sends_nothing(hub: Hub) -> None:
    sibling = await hub.judged("Backup took twice as long")
    unrelated = await hub.judged("Disk nearly full", topic="Disk space")
    resolved = await hub.judged("Backup failed", status="resolved")
    await hub.make("topic_host")
    assert await hub.severity(hub.issue) == "alert"
    assert await hub.severity(sibling) == "alert"
    assert await hub.severity(unrelated) == "digest"
    # Not judged again: a watch is about what comes next.
    assert await hub.severity(resolved) == "digest"
    async with hub.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(schema.alert_queue)) == 0


async def test_removing_and_changing_one_judges_again(hub: Hub) -> None:
    made = await hub.make()
    assert await hub.severity(hub.issue) == "alert"
    async with hub.engine.begin() as conn:
        changed = await watches.change(
            conn, made.id, watches.Choice(loud="digest", cadence="back", reason="  Mine.  "), T + 1
        )
    assert changed is not None
    assert (changed.loud, changed.cadence, changed.reason, changed.changed_ms) == (
        "digest",
        "back",
        "Mine.",
        T + 1,
    )
    assert await hub.severity(hub.issue) == "digest"
    async with hub.engine.begin() as conn:
        assert await watches.change(conn, made.id, LOUD, T + 2) is not None
        assert await watches.remove(conn, made.id)
        assert not await watches.remove(conn, made.id)
        assert await watches.change(conn, made.id, LOUD, T + 3) is None
    assert await hub.severity(hub.issue) == "digest"


async def test_a_watch_outlives_its_issue(hub: Hub) -> None:
    await hub.make()
    async with hub.engine.begin() as conn:
        await conn.execute(sa.delete(schema.issues).where(schema.issues.c.id == hub.issue))
    found_again = await hub.judged("Backup finished with skipped files")
    async with hub.engine.connect() as conn:
        listed = await watches.listing(conn)
        of_it = await watches.of_issue(conn, found_again)
    assert [watch.from_issue_id for watch in listed] == [None]
    assert [watch.id for watch in of_it] == [listed[0].id]


async def test_the_list_names_host_and_service(hub: Hub) -> None:
    await hub.make("stream")
    await hub.make("topic")
    async with hub.engine.connect() as conn:
        listed = await watches.listing(conn)
    assert [(w.scope, w.host, w.service) for w in listed] == [
        ("topic", None, None),
        ("stream", "db-1", "backup"),
    ]


@pytest.mark.parametrize(
    ("choice", "sentence"),
    [
        (watches.Choice(loud="shout", cadence="once"), watches.BAD_CHOICE),
        (watches.Choice(loud="alert", cadence="sometimes"), watches.BAD_CHOICE),
        (watches.Choice(loud="alert", cadence="once", every_minutes=60), watches.BAD_CHOICE),
        (watches.Choice(loud="alert", cadence="again"), watches.BAD_CHOICE),
        (watches.Choice(loud="alert", cadence="lasts", every_minutes=120), watches.BAD_CHOICE),
        (watches.Choice(loud="alert", cadence="once", reason="x" * 501), watches.REASON_TOO_LONG),
        (
            watches.Choice(loud="alert", cadence="once", reason="token ghp_" + "a" * 36),
            watches.REASON_SECRET,
        ),
    ],
)
async def test_a_wrong_choice_is_refused_in_a_sentence(
    hub: Hub, choice: watches.Choice, sentence: str
) -> None:
    with pytest.raises(ValueError) as refused:
        await hub.make(choice=choice)
    assert str(refused.value) == sentence


async def test_an_empty_reason_is_none(hub: Hub) -> None:
    made = await hub.make(choice=watches.Choice(loud="alert", cadence="once", reason="   "))
    assert made.reason is None


async def test_there_is_a_most(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watches, "MAX_WATCHES", 1)
    await hub.make()
    with pytest.raises(ValueError, match="Remove one first"):
        await hub.make("stream")


async def test_a_topic_watch_follows_a_merge(hub: Hub) -> None:
    other = await hub.judged("Backup slow", topic="Slow backups")
    await hub.make("topic")
    assert await hub.severity(other) == "digest"
    async with hub.engine.begin() as conn:
        await merge_topics(conn, {"backup warnings": "Slow backups"})
    async with hub.engine.connect() as conn:
        listed = await watches.listing(conn)
    assert [watch.topic for watch in listed] == ["Slow backups"]
    assert await hub.severity(other) == "alert"
    assert await hub.severity(hub.issue) == "alert"


async def test_what_a_watch_adds_is_counted_from_the_base_of_what_it_matched(hub: Hub) -> None:
    anyway = await hub.judged("Backup failed", verdict={"base": "alert", "summary": ""})
    await hub.judged("Backup slow", last_seen_ms=T - 31 * 86_400_000)
    made = await hub.make("topic_host")
    async with hub.engine.connect() as conn:
        found = await watches.adds(conn, T)
    # The judged issue and the one that alerted anyway; the slow one was seen too long ago.
    assert found == {made.id: (2, 1)}
    assert anyway
