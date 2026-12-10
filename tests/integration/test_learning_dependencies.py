"""The nightly proposal of a dependency: two hosts that keep beginning stories in the same order."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.learning.dependencies import AddDependency, proposals
from panoptes.store import dependencies
from panoptes.store.suggestions import NotApplicable, Status, Suggestion
from seed import DAY, MIN, Seed

NOW = 1_800_000_000_000


async def told(seed: Seed, at: int, *members: tuple[int, int, dict[str, Any]]) -> int:
    """A story of members (host, minutes after `at`, issue values)."""
    story = await seed.insert(schema.stories, began_ms=at, created_ms=at)
    for n, (host, minutes, values) in enumerate(members):
        onset = at + minutes * MIN
        values = {"key": f"k{story}-{n}", **values}
        issue = await seed.issue(host, None, f"problem {story}-{n}", onset_ms=onset, **values)
        await seed.put(
            schema.story_members,
            story_id=story,
            issue_id=issue,
            onset_ms=onset,
            joined_by="together",
        )
    return story


async def test_a_host_that_always_follows_another_is_proposed_as_depending_on_it(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    files = await seed.source("files")
    media = await seed.source("media")
    for d in range(3):
        await told(seed, NOW - (d + 1) * DAY, (files, 0, {}), (media, 2, {}))

    async with engine.connect() as conn:
        [found] = await proposals(conn, NOW)

    assert found.title == "media depends on files"
    assert found.proposal == {
        "source_id": media,
        "on_source_id": files,
        "host": "media",
        "on": "files",
    }
    assert found.why == (
        "In 3 stories in the last 30 days, problems on files came first and problems on media "
        "followed."
    )
    assert len(found.evidence["story_ids"]) == 3


async def test_a_host_that_went_down_counts_as_first_even_when_it_began_later(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    files = await seed.source("files")
    media = await seed.source("media")
    # One issue per key on a host, so each time it went down in a different way.
    for d, key in enumerate(("obs:unreachable", "obs:exited", "obs:oom_killed")):
        down = {"kind": "observation", "key": key}
        await told(seed, NOW - (d + 1) * DAY, (media, 0, {}), (files, 3, down))

    async with engine.connect() as conn:
        [found] = await proposals(conn, NOW)

    assert found.title == "media depends on files"


async def test_too_few_or_mixed_stories_or_one_already_set_propose_nothing(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, NOW)
    files = await seed.source("files")
    media = await seed.source("media")
    web = await seed.source("web")
    for d in range(2):
        await told(seed, NOW - (d + 1) * DAY, (files, 0, {}), (media, 2, {}))
    # Either way round, so neither leads in most.
    for d in range(3):
        await told(seed, NOW - (d + 1) * DAY, (web, 0, {}), (files, 2, {}))
        await told(seed, NOW - (d + 4) * DAY, (files, 0, {}), (web, 2, {}))
    # Long ago.
    for d in range(3):
        await told(seed, NOW - (40 + d) * DAY, (media, 0, {}), (web, 1, {}))

    async with engine.connect() as conn:
        assert await proposals(conn, NOW) == []


async def test_a_pair_already_set_is_not_proposed(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    files = await seed.source("files")
    media = await seed.source("media")
    for d in range(3):
        await told(seed, NOW - (d + 1) * DAY, (files, 0, {}), (media, 2, {}))
    async with engine.begin() as conn:
        await dependencies.add(conn, files, media, NOW)
        assert await proposals(conn, NOW) == []


async def test_accepting_adds_the_dependency_and_undo_removes_it(engine: AsyncEngine) -> None:
    seed = Seed(engine, NOW)
    files = await seed.source("files")
    media = await seed.source("media")
    row = await seed.suggestion("dependency", f"depends:{media}:{files}")
    suggestion = Suggestion(
        id=row,
        kind="dependency",
        dedupe_key=f"depends:{media}:{files}",
        title="media depends on files",
        why="",
        proposal={"source_id": media, "on_source_id": files},
        evidence={},
        status=Status.OPEN,
        created_ms=NOW,
        decided_ms=None,
        applied=None,
        revision=1,
        source_id=media,
        stream_id=None,
        issue_id=None,
        rule_id=None,
    )
    applier = AddDependency()
    async with engine.begin() as conn:
        applied = await applier.apply(conn, suggestion, NOW)
        [kept] = await dependencies.every(conn)
        assert (kept.source_id, kept.on_source_id, kept.origin) == (media, files, "suggestion")
        await applier.undo(conn, suggestion, applied, NOW)
        assert await dependencies.every(conn) == []
        try:
            await applier.undo(conn, suggestion, applied, NOW)
        except NotApplicable as gone:
            assert str(gone) == "This dependency has already been removed."
        else:
            raise AssertionError("an undo of what is gone must say so")
