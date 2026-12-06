"""What an assistant may add to an issue: a note, once for each of its keys, and an
acknowledgement, once for each episode; neither touches anything an alert depends on, and the
owner's reason still finds the owner's own last action."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store import actions
from panoptes.store.actions import MAX_NOTES, Acknowledgement, Noted, NoteRefused
from panoptes.store.views import MAX_ASSISTANT_EVENTS, MAX_EVENTS, issue_detail
from seed import MIN, H, Seed

T = 1_800_000_000_000


async def issue(seed: Seed, **values: Any) -> int:
    source = await seed.source()
    return await seed.issue(source, await seed.stream(source, "app"), "ERROR a", **values)


async def events(engine: AsyncEngine, issue_id: int) -> list[tuple[str, dict[str, Any]]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue_id).order_by(e.id)
        )
        return [(row.type, row.detail) for row in rows]


async def note(
    engine: AsyncEngine,
    issue_id: int,
    text: str = "Looked at the disk.",
    *,
    grant_id: int = 1,
    key: str = "k1",
    now_ms: int = T,
) -> Noted | NoteRefused:
    async with engine.begin() as conn:
        return await actions.add_assistant_note(
            conn, issue_id, grant_id, key, text, name="Laptop agent", now_ms=now_ms
        )


async def acknowledge(
    engine: AsyncEngine, issue_id: int, *, grant_id: int = 1, now_ms: int = T
) -> Acknowledgement | None:
    async with engine.begin() as conn:
        return await actions.acknowledge(
            conn, issue_id, grant_id, name="Laptop agent", now_ms=now_ms
        )


async def test_a_note_is_an_event_of_the_assistant_s_own(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(seed, episode_started_ms=T - H)
    assert await note(engine, found) == Noted(at_ms=T, again=False)
    assert await events(engine, found) == [
        (
            "noted",
            {
                "by": "assistant",
                "grant": 1,
                "name": "Laptop agent",
                "key": "k1",
                "episode": T - H,
                "text": "Looked at the disk.",
            },
        )
    ]


async def test_a_note_sent_again_with_its_key_is_kept_once(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(seed)
    await note(engine, found)
    again = await note(engine, found, "Sent again, worded otherwise.", now_ms=T + MIN)
    assert again == Noted(at_ms=T, again=True)
    assert len(await events(engine, found)) == 1
    # A key is the grant's own, and each issue's.
    await note(engine, found, grant_id=2)
    await note(engine, await issue(seed), key="k1")
    assert len(await events(engine, found)) == 2


async def test_a_grant_s_notes_in_an_episode_are_bounded(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(seed, episode_started_ms=T - H)
    for n in range(MAX_NOTES):
        assert isinstance(await note(engine, found, key=f"k{n}"), Noted)
    assert await note(engine, found, key="one-more") is NoteRefused.FULL
    # A retry is still answered, and another grant still has room.
    assert await note(engine, found, key="k0") == Noted(T, again=True)
    assert isinstance(await note(engine, found, key="k0", grant_id=2), Noted)
    assert len(await events(engine, found)) == MAX_NOTES + 1
    # The issue came back: the new episode has room of its own.
    await seed.update(schema.issues, found, episode_started_ms=T + H, status="returned")
    assert await note(engine, found, key="back", now_ms=T + 2 * H) == Noted(T + 2 * H, again=False)


async def test_the_issue_page_keeps_the_hub_s_events_whatever_assistants_add(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    found = await issue(seed)
    for n in range(60):
        await seed.insert(
            schema.issue_events, issue_id=found, at_ms=T - (100 - n) * MIN, type="pinned", detail={}
        )
    for grant_id in range(1, 5):
        for n in range(MAX_NOTES):
            await note(engine, found, grant_id=grant_id, key=f"k{n}", now_ms=T + n)
        await acknowledge(engine, found, grant_id=grant_id, now_ms=T + MIN)
    async with engine.connect() as conn:
        detail = await issue_detail(conn, found, now_ms=T + H)
    assert detail is not None
    kinds = [event.type for event in detail.events]
    assert kinds.count("pinned") == MAX_EVENTS
    assert len(kinds) - kinds.count("pinned") == MAX_ASSISTANT_EVENTS
    # Newest first, as one history.
    times = [event.at_ms for event in detail.events]
    assert times == sorted(times, reverse=True)


async def test_a_note_on_no_issue_is_refused(engine: AsyncEngine) -> None:
    assert await note(engine, 999) is NoteRefused.NO_SUCH_ISSUE
    assert await acknowledge(engine, 999) is None


async def test_an_acknowledgement_is_kept_once_for_each_episode(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(seed, episode_started_ms=T - H)
    first = await acknowledge(engine, found)
    assert first == Acknowledgement(at_ms=T, episode_ms=T - H, again=False)
    assert await acknowledge(engine, found, now_ms=T + MIN) == Acknowledgement(
        at_ms=T, episode_ms=T - H, again=True
    )
    await acknowledge(engine, found, grant_id=2)
    # The issue came back: a new episode, which is acknowledged anew.
    await seed.update(schema.issues, found, episode_started_ms=T + H, status="returned")
    assert await acknowledge(engine, found, now_ms=T + 2 * H) == Acknowledgement(
        at_ms=T + 2 * H, episode_ms=T + H, again=False
    )
    assert await events(engine, found) == [
        ("acknowledged", {"by": "assistant", "grant": 1, "name": "Laptop agent", "episode": T - H}),
        ("acknowledged", {"by": "assistant", "grant": 2, "name": "Laptop agent", "episode": T - H}),
        ("acknowledged", {"by": "assistant", "grant": 1, "name": "Laptop agent", "episode": T + H}),
    ]


async def snapshot(engine: AsyncEngine) -> tuple[list[Any], list[Any]]:
    async with engine.connect() as conn:
        found = list(await conn.execute(sa.select(schema.issues).order_by(schema.issues.c.id)))
        queued = list(await conn.execute(sa.select(schema.alert_queue)))
    return found, queued


async def test_neither_touches_what_an_alert_depends_on(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(
        seed, status="new", severity="alert", pin="alert", muted_until_ms=T - MIN, hard_rule=True
    )
    await seed.put(schema.alert_queue, issue_id=found, queued_ms=T - MIN)
    before = await snapshot(engine)
    await note(engine, found)
    await acknowledge(engine, found)
    assert await snapshot(engine) == before


async def test_the_owner_s_reason_skips_what_an_assistant_added(engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    found = await issue(seed, status="open")
    async with engine.begin() as conn:
        await actions.resolve(conn, found, T)
    await note(engine, found, now_ms=T + MIN)
    await acknowledge(engine, found, now_ms=T + 2 * MIN)
    async with engine.begin() as conn:
        assert await actions.give_reason(conn, found, "Replaced the disk.") is True
    assert [kind for kind, _ in await events(engine, found)] == [
        "resolved",
        "noted",
        "acknowledged",
    ]
    resolved, noted, acked = await events(engine, found)
    assert resolved[1]["reason"] == "Replaced the disk."
    assert "reason" not in noted[1] and "reason" not in acked[1]


async def test_an_assistant_s_events_alone_give_the_owner_nothing_to_explain(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, T)
    found = await issue(seed, status="open")
    await note(engine, found)
    await acknowledge(engine, found)
    async with engine.begin() as conn:
        assert await actions.give_reason(conn, found, "Why") is False
    # And what came after the owner's own action, other than an assistant's, still closes it.
    async with engine.begin() as conn:
        await actions.resolve(conn, found, T + MIN)
    await seed.insert(
        schema.issue_events, issue_id=found, at_ms=T + 2 * MIN, type="returned", detail={}
    )
    await note(engine, found, key="k2", now_ms=T + 3 * MIN)
    async with engine.begin() as conn:
        assert await actions.give_reason(conn, found, "Why") is False
