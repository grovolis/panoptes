"""Stories as the hub keeps them: judging what began, the story an issue belongs to, when a story
is over, the first pass after the upgrade, housekeeping and the routes that read them."""

from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, sign_in
from panoptes.db import schema
from panoptes.pipeline.stories import names_in
from panoptes.store import dependencies, stories
from panoptes.store.housekeeping import housekeep
from seed import DAY, MIN, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def began(seed: Seed, source: int, title: str, onset_ms: int, **values: Any) -> int:
    values.setdefault("last_seen_ms", seed.now_ms - MIN)
    return await seed.issue(
        source, None, title, onset_ms=onset_ms, episode_started_ms=onset_ms, **values
    )


async def sample(seed: Seed, issue_id: int, text: str) -> None:
    await seed.insert(
        schema.issue_samples, issue_id=issue_id, at_ms=seed.now_ms, slot="first", text=text
    )


async def judge(seed: Seed, *ids: int) -> set[int]:
    async with seed.engine.begin() as conn:
        return await stories.judge_began(conn, ids, now_ms=seed.now_ms)


async def settle(seed: Seed) -> None:
    async with seed.engine.begin() as conn:
        await stories.settle(conn, now_ms=seed.now_ms)


async def members(seed: Seed) -> list[tuple[int, int, str, int | None]]:
    async with seed.engine.connect() as conn:
        m = schema.story_members.c
        rows = await conn.execute(
            sa.select(m.story_id, m.issue_id, m.joined_by, m.named_source_id).order_by(
                m.story_id, m.issue_id
            )
        )
        return [(row[0], row[1], row[2], row[3]) for row in rows]


async def test_three_on_one_host_that_name_another_are_one_story(seed: Seed) -> None:
    web = await seed.source("web-1")
    db = await seed.source("db-1")
    t = seed.now_ms - 2 * DAY
    stopped = {"status": "open", "severity": "digest", "last_seen_ms": t + 30 * MIN}
    refused = await began(seed, web, "Database connection refused", t, **stopped)
    paused = await began(seed, web, "Jobs paused: database unavailable", t + 2_000, **stopped)
    missed = await began(seed, web, "Scheduler missed two runs", t + 29_000, **stopped)
    await sample(seed, refused, "could not connect to server: Connection refused (db-1:5432)")
    await sample(seed, paused, "pausing all queues: database unavailable (db-1)")
    await sample(seed, missed, "skipped run nightly_cleanup: no database connection to db-1")
    # Judged in any order, they chain by onset.
    assert await judge(seed, missed, refused, paused) == {1}
    assert await members(seed) == [
        (1, refused, "together", db),
        (1, paused, "together", db),
        (1, missed, "together", db),
    ]
    async with seed.engine.connect() as conn:
        listed = await stories.list_stories(conn, now_ms=seed.now_ms)
    assert len(listed) == 1
    story = listed[0]
    assert story.title == "3 issues began together on web-1"
    assert story.hosts == ["web-1"]
    assert story.rule == {
        "together": 3,
        "together_ids": [refused, paused, missed],
        "within_ms": 29_000,
        "began_ms": t,
        "hosts": ["web-1"],
        "named": "db-1",
        "late": [],
    }
    assert story.group == "stopped"
    assert [m.issue_id for m in story.members] == [refused, paused, missed]


async def test_judging_again_changes_nothing(seed: Seed) -> None:
    web = await seed.source("web-1")
    a = await began(seed, web, "a", seed.now_ms - 10 * MIN)
    b = await began(seed, web, "b", seed.now_ms - 9 * MIN)
    assert await judge(seed, a, b) == {1}
    assert await judge(seed, a, b) == set()
    assert len(await members(seed)) == 2


async def test_a_late_member_joins_while_two_are_going(seed: Seed) -> None:
    db = await seed.source("db-1")
    t = seed.now_ms - 3 * 60 * MIN
    disk = await began(seed, db, "Disk nearly full", t)
    backup = await began(seed, db, "Backup running far longer than usual", t + 20_000)
    lag = await began(seed, db, "Replication lag over 30 seconds", t + 55 * MIN)
    assert await judge(seed, disk, backup, lag) == {1}
    assert [(row[1], row[2]) for row in await members(seed)] == [
        (disk, "together"),
        (backup, "together"),
        (lag, "late"),
    ]
    async with seed.engine.connect() as conn:
        story = (await stories.list_stories(conn, now_ms=seed.now_ms))[0]
    assert story.rule["late"] == [
        {"issue_id": lag, "title": "Replication lag over 30 seconds", "after_ms": 55 * MIN}
    ]
    assert story.rule["together"] == 2


async def test_left_out_are_a_windows_issues(seed: Seed, clock: Clock) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 30 * MIN
    window = await seed.insert(
        schema.maintenance_windows, start_ms=t - MIN, end_ms=t + 10 * MIN, limit_ms=t + 60 * MIN
    )
    explained = await began(seed, web, "restarted", t, maintenance_id=window)
    other = await began(seed, web, "other", t + MIN)
    assert await judge(seed, explained, other) == set()
    assert await members(seed) == []


async def test_an_issue_that_begins_again_leaves_its_story(seed: Seed) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 5 * 60 * MIN
    a = await began(seed, web, "a", t)
    b = await began(seed, web, "b", t + MIN)
    c = await began(seed, web, "c", t + 2 * MIN)
    await judge(seed, a, b, c)
    await seed.update(schema.issues, c, onset_ms=seed.now_ms - MIN)
    async with seed.engine.connect() as conn:
        story = (await stories.list_stories(conn, now_ms=seed.now_ms))[0]
        refs = await stories.story_refs(conn, [a, b, c], now_ms=seed.now_ms)
    assert [m.issue_id for m in story.members] == [a, b]
    assert set(refs) == {a, b} and refs[a].shown == 2


async def test_a_story_with_one_member_shown_is_not_listed(seed: Seed) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 60 * MIN
    a = await began(seed, web, "a", t)
    b = await began(seed, web, "b", t + MIN, muted_until_ms=seed.now_ms + DAY)
    await judge(seed, a, b)
    async with seed.engine.connect() as conn:
        assert await stories.list_stories(conn, now_ms=seed.now_ms) == []
        assert await stories.story_refs(conn, [a, b], now_ms=seed.now_ms) == {}
        story = await stories.read_story(conn, 1, now_ms=seed.now_ms)
    assert story is not None and story.group is None
    assert [(m.issue_id, m.shown) for m in story.members] == [(a, True), (b, False)]


async def test_a_story_is_over_when_its_last_member_resolves_and_open_again_if_reopened(
    seed: Seed,
) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 60 * MIN
    a = await began(seed, web, "a", t)
    b = await began(seed, web, "b", t + MIN)
    await judge(seed, a, b)
    await seed.update(schema.issues, a, status="resolved", resolved_ms=seed.now_ms)
    await settle(seed)
    assert await resolved_ms(seed) is None
    await seed.update(schema.issues, b, status="resolved", resolved_ms=seed.now_ms)
    await settle(seed)
    assert await resolved_ms(seed) == seed.now_ms
    await seed.update(schema.issues, b, status="open", resolved_ms=None)
    await settle(seed)
    assert await resolved_ms(seed) is None


async def resolved_ms(seed: Seed) -> int | None:
    async with seed.engine.connect() as conn:
        return await conn.scalar(sa.select(schema.stories.c.resolved_ms))


async def test_the_first_pass_judges_the_last_days_open_issues_once(seed: Seed) -> None:
    web = await seed.source("web-1")
    old = seed.now_ms - 2 * DAY
    t = seed.now_ms - 60 * MIN
    await began(seed, web, "a", t)
    await began(seed, web, "b", t + MIN)
    await began(seed, web, "c", old)
    await began(seed, web, "d", old + MIN)
    async with seed.engine.begin() as conn:
        assert await stories.first_pass(conn, now_ms=seed.now_ms) == {1}
        assert await stories.first_pass(conn, now_ms=seed.now_ms) == set()
    assert len(await members(seed)) == 2


async def test_housekeeping_deletes_a_story_kept_resolved_days_after_it_ended(
    seed: Seed,
) -> None:
    web = await seed.source("web-1")
    a = await began(seed, web, "a", seed.now_ms - 100 * DAY, status="resolved")
    gone = await seed.insert(
        schema.stories, began_ms=0, created_ms=0, resolved_ms=seed.now_ms - 91 * DAY
    )
    await seed.put(
        schema.story_members, story_id=gone, issue_id=a, onset_ms=0, joined_by="together"
    )
    kept = await seed.insert(
        schema.stories, began_ms=0, created_ms=0, resolved_ms=seed.now_ms - 89 * DAY
    )
    going = await seed.insert(schema.stories, began_ms=0, created_ms=0)
    pruned = await housekeep(seed.engine, seed.now_ms)
    assert pruned.stories == 1
    async with seed.engine.connect() as conn:
        left = set(await conn.scalars(sa.select(schema.stories.c.id)))
        assert await conn.scalar(sa.select(sa.func.count()).select_from(schema.story_members)) == 0
    assert left == {kept, going}


async def test_the_routes_read_the_stories_and_an_issue_says_its_story(
    seed: Seed, signed_in: AsyncClient
) -> None:
    web = await seed.source("web-1")
    db = await seed.source("db-1")
    t = seed.now_ms - 30 * MIN
    quiet = {"status": "open", "severity": "digest"}
    a = await began(seed, web, "a names db-1", t, **quiet)
    b = await began(seed, db, "b", t + MIN, **quiet)
    await judge(seed, a, b)
    listed = (await signed_in.get("/api/stories")).json()
    assert [s["id"] for s in listed["stories"]] == [1]
    story = listed["stories"][0]
    assert story["title"] == "2 issues began together on web-1 and db-1"
    assert story["group"] == "live"
    assert [(m["issue_id"], m["joined_by"]) for m in story["members"]] == [
        (a, "names"),
        (b, "names"),
    ]
    one = await signed_in.get("/api/stories/1")
    assert one.status_code == 200 and one.json()["id"] == 1
    assert (await signed_in.get("/api/stories/2")).status_code == 404
    assert (await signed_in.get("/api/stories/x")).status_code == 404
    issue = (await signed_in.get(f"/api/issues/{a}")).json()
    assert issue["story"] == {"id": 1, "shown": 2, "title": story["title"]}
    rows = (await signed_in.get("/api/issues")).json()["issues"]
    assert {row["id"]: row["story"] for row in rows}[b]["id"] == 1


async def test_the_routes_need_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/stories")).status_code == 401
    assert (await client.get("/api/stories/1")).status_code == 401


async def test_a_story_read_carries_each_members_row(seed: Seed, signed_in: AsyncClient) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 30 * MIN
    a = await began(seed, web, "a", t, topic="The first problem")
    b = await began(seed, web, "b", t + MIN)
    await judge(seed, a, b)
    story = (await signed_in.get("/api/stories/1")).json()
    assert [m["issue"]["id"] for m in story["members"]] == [a, b]
    assert story["members"][0]["title"] == "The first problem"
    assert story["members"][1]["issue"]["story"]["shown"] == 2


async def test_the_list_carries_rows_only_for_the_members_it_draws(
    seed: Seed, signed_in: AsyncClient
) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 30 * MIN
    quiet = {"status": "open", "severity": "digest"}
    a = await began(seed, web, "a", t, **quiet)
    b = await began(seed, web, "b", t + MIN, **quiet)
    aside = await began(seed, web, "c", t + 2 * MIN, status="open", severity="ignore")
    await judge(seed, a, b, aside)
    [story] = (await signed_in.get("/api/stories")).json()["stories"]
    members = {m["issue_id"]: m for m in story["members"]}
    assert [members[i]["shown"] for i in (a, b, aside)] == [True, True, False]
    assert [members[i]["issue"] is None for i in (a, b, aside)] == [False, False, True]
    one = (await signed_in.get("/api/stories/1")).json()
    assert all(m["issue"] is not None for m in one["members"])


async def test_a_storys_words_are_written_at_most_twice(seed: Seed) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 60 * MIN
    a = await began(seed, web, "a", t)
    b = await began(seed, web, "b", t + MIN)
    [story_id] = await judge(seed, a, b)

    async def wanted() -> list[int]:
        async with seed.engine.connect() as conn:
            return await stories.to_word(conn, created_ms=seed.now_ms, grew=(), limit=5)

    async def worded(members: int) -> None:
        async with seed.engine.begin() as conn:
            await stories.keep_words(
                conn,
                story_id,
                title="t",
                cause="c",
                related=True,
                members=members,
                now_ms=seed.now_ms,
            )

    assert await wanted() == [story_id]
    await worded(2)
    assert await wanted() == []
    c = await began(seed, web, "c", t + 2 * MIN)
    await judge(seed, c)
    assert await wanted() == [story_id]
    await worded(3)
    d = await began(seed, web, "d", t + 3 * MIN)
    await judge(seed, d)
    assert await wanted() == []


async def test_the_hosts_an_issue_names_are_worked_once_for_each_issue(
    seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = await seed.source("web-1")
    await seed.source("db-1")
    t = seed.now_ms - 60 * MIN
    ids = [await began(seed, web, f"lost db-1 ({n})", t + n * 1_000) for n in range(30)]
    calls = 0

    def counted(texts: Any, hosts: Any) -> set[int]:
        nonlocal calls
        calls += 1
        return names_in(texts, hosts)

    monkeypatch.setattr(stories, "names_in", counted)
    async with seed.engine.connect() as conn:
        texts = await stories.read_texts(conn, ids, now_ms=seed.now_ms)
    named = stories.name_hosts(texts)
    assert calls == 30
    async with seed.engine.begin() as conn:
        assert await stories.judge_began(conn, ids, now_ms=seed.now_ms, named=named) == {1}
    assert calls == 30
    # Without them, each issue's are worked once in the transaction, not once for each issue
    # judged beside it.
    async with seed.engine.begin() as conn:
        await conn.execute(sa.delete(schema.stories))
        assert await stories.judge_began(conn, ids, now_ms=seed.now_ms) == {2}
    assert calls == 60
    assert len(await members(seed)) == 30


async def test_the_rules_facts_are_true_of_the_members_shown(seed: Seed) -> None:
    db = await seed.source("db-1")
    t = seed.now_ms - 3 * 60 * MIN
    disk = await began(seed, db, "Disk nearly full", t)
    backup = await began(seed, db, "Backup running long", t + 20_000)
    slow = await began(seed, db, "Slow queries", t + 30 * MIN)
    lag = await began(seed, db, "Replication lag", t + 55 * MIN)
    await judge(seed, disk, backup, slow, lag)

    async def rule() -> dict[str, Any]:
        async with seed.engine.connect() as conn:
            [story] = await stories.list_stories(conn, now_ms=seed.now_ms)
        return story.rule

    await seed.update(schema.issues, disk, muted_until_ms=seed.now_ms + DAY)
    one = await rule()
    assert (one["together"], one["together_ids"], one["began_ms"]) == (1, [backup], t + 20_000)
    assert [late["after_ms"] for late in one["late"]] == [30 * MIN - 20_000, 55 * MIN - 20_000]
    await seed.update(schema.issues, backup, muted_until_ms=seed.now_ms + DAY)
    none = await rule()
    assert (none["together"], none["together_ids"], none["hosts"]) == (0, [], [])
    # Counted from when the story began, which is no shown member's onset.
    assert none["began_ms"] == t
    assert [late["after_ms"] for late in none["late"]] == [30 * MIN, 55 * MIN]


async def test_a_member_a_window_explains_since_leaves_its_story(seed: Seed) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 60 * MIN
    a = await began(seed, web, "a", t)
    b = await began(seed, web, "b", t + MIN)
    c = await began(seed, web, "c", t + 2 * MIN)
    await judge(seed, a, b, c)
    # A window found late, as a change read after the pass, links the issue that began in it.
    window = await seed.insert(
        schema.maintenance_windows, start_ms=t + MIN, end_ms=t + 3 * MIN, limit_ms=t + 30 * MIN
    )
    await seed.update(schema.issues, c, maintenance_id=window)
    async with seed.engine.connect() as conn:
        [story] = await stories.list_stories(conn, now_ms=seed.now_ms)
        refs = await stories.story_refs(conn, [a, b, c], now_ms=seed.now_ms)
    assert [m.issue_id for m in story.members] == [a, b]
    assert story.rule["together"] == 2
    assert set(refs) == {a, b} and refs[a].shown == 2
    await seed.update(schema.issues, b, maintenance_id=window)
    async with seed.engine.connect() as conn:
        assert await stories.list_stories(conn, now_ms=seed.now_ms) == []
    # Nor does a story of explained members take a late one.
    late = await began(seed, web, "late", t + 40 * MIN)
    await seed.update(schema.issues, a, maintenance_id=window)
    assert await judge(seed, late) == set()


async def test_issues_on_a_host_and_one_it_depends_on_are_one_story(seed: Seed) -> None:
    media = await seed.source("media")
    files = await seed.source("files")
    t = seed.now_ms - 2 * DAY
    going = {"status": "open", "severity": "digest"}
    share = await began(seed, files, "Share offline", t, **going)
    player = await began(seed, media, "Library scan failed", t + 2 * MIN, **going)
    assert await judge(seed, share, player) == set()
    async with seed.engine.begin() as conn:
        await dependencies.add(conn, media, files, seed.now_ms)
        await conn.execute(sa.delete(schema.story_members))

    assert await judge(seed, share, player) == {1}
    assert await members(seed) == [(1, share, "depends", None), (1, player, "depends", None)]


async def test_a_dependency_is_kept_once_one_way_and_never_on_itself(seed: Seed) -> None:
    media = await seed.source("media")
    files = await seed.source("files")
    async with seed.engine.begin() as conn:
        await dependencies.add(conn, media, files, seed.now_ms)
        for source_id, on in ((media, files), (files, media), (media, media), (media, 999)):
            with pytest.raises(dependencies.Refused):
                await dependencies.add(conn, source_id, on, seed.now_ms)
        [kept] = await dependencies.every(conn)
    assert (kept.source, kept.on_source, kept.origin) == ("media", "files", "owner")


async def test_a_story_names_its_cause_and_why(seed: Seed, signed_in: AsyncClient) -> None:
    media = await seed.source("media")
    files = await seed.source("files")
    t = seed.now_ms - 2 * DAY
    going = {"status": "open", "severity": "digest"}
    player = await began(seed, media, "Library scan failed", t, **going)
    share = await began(seed, files, "Share offline", t + 2 * MIN, **going)
    async with seed.engine.begin() as conn:
        await dependencies.add(conn, media, files, seed.now_ms)
    [story_id] = await judge(seed, player, share)

    body = (await signed_in.get(f"/api/stories/{story_id}")).json()

    assert (body["cause_issue_id"], body["cause_by"]) == (share, "depended_on")


async def test_a_host_out_of_reach_is_a_storys_cause(seed: Seed) -> None:
    web = await seed.source("web-1")
    t = seed.now_ms - 2 * DAY
    going = {"status": "open", "severity": "digest"}
    slow = await began(seed, web, "Requests slow", t, **going)
    down = await began(
        seed, web, "Host out of reach", t + MIN, kind="observation", key="obs:unreachable", **going
    )
    [story_id] = await judge(seed, slow, down)

    async with seed.engine.connect() as conn:
        view = await stories.read_story(conn, story_id, now_ms=seed.now_ms)

    assert view is not None
    assert (view.cause_issue_id, view.cause_by) == (down, "unreachable")


# --- what a story may claim ---------------------------------------------------------------------
# A story claims a cause only with evidence that ties the member Panoptes's rule looks at first to
# another; one without is told as issues that began together, whatever words a model wrote for it.

GOING = {"status": "open", "severity": "digest"}


async def began_on(
    seed: Seed, source: int, stream: int | None, title: str, onset_ms: int, **values: Any
) -> int:
    values.setdefault("last_seen_ms", seed.now_ms - MIN)
    return await seed.issue(
        source, stream, title, onset_ms=onset_ms, episode_started_ms=onset_ms, **(GOING | values)
    )


async def worded(seed: Seed, story_id: int, title: str, cause: str) -> stories.StoryView:
    async with seed.engine.begin() as conn:
        await stories.keep_words(
            conn, story_id, title=title, cause=cause, related=True, members=2, now_ms=seed.now_ms
        )
    async with seed.engine.connect() as conn:
        view = await stories.read_story(conn, story_id, now_ms=seed.now_ms)
    assert view is not None
    return view


async def test_issues_that_only_began_together_claim_no_cause(
    seed: Seed, signed_in: AsyncClient
) -> None:
    db = await seed.source("db-1")
    backup = await seed.stream(db, "backup")
    postgres = await seed.stream(db, "postgres")
    t = seed.now_ms - 2 * DAY
    a = await began_on(seed, db, backup, "Backup slow", t)
    b = await began_on(seed, db, postgres, "Disk nearly full", t + MIN)
    [story_id] = await judge(seed, a, b)

    view = await worded(
        seed, story_id, "Disk filling because of the backup", "The backup fills the disk."
    )

    assert (view.link, view.evidence) == ("related", None)
    assert (view.title, view.cause) == ("2 issues began together on db-1", None)
    # A title that states no cause is still the model's.
    view = await worded(seed, story_id, "Backup and disk trouble on db-1", "It fills the disk.")
    assert (view.title, view.cause) == ("Backup and disk trouble on db-1", None)
    body = (await signed_in.get(f"/api/stories/{story_id}")).json()
    assert (body["link"], body["evidence"], body["cause"]) == ("related", None, None)


async def test_a_host_named_by_another_is_evidence(seed: Seed) -> None:
    web = await seed.source("web-1")
    db = await seed.source("db-1")
    t = seed.now_ms - 2 * DAY
    down = await began_on(seed, db, None, "Database stopped answering", t)
    refused = await began_on(seed, web, None, "Database connection refused", t + MIN)
    await sample(seed, refused, "could not connect to server (db-1:5432)")
    [story_id] = await judge(seed, down, refused)

    view = await worded(seed, story_id, "db-1 went away", "web-1 lost db-1.")

    assert (view.link, view.evidence, view.cause_issue_id) == ("caused", "names", down)
    assert view.cause == "web-1 lost db-1."


async def test_a_dependency_the_owner_declared_is_evidence(seed: Seed) -> None:
    media = await seed.source("media")
    files = await seed.source("files")
    t = seed.now_ms - 2 * DAY
    player = await began_on(seed, media, None, "Library scan failed", t)
    share = await began_on(seed, files, None, "Share offline", t + 2 * MIN)
    async with seed.engine.begin() as conn:
        await dependencies.add(conn, media, files, seed.now_ms)
    [story_id] = await judge(seed, player, share)

    view = await worded(seed, story_id, "The share went away", "media lost its share.")

    assert (view.link, view.evidence, view.cause_issue_id) == ("caused", "depends", share)


async def test_a_container_that_stopped_before_errors_on_its_stream_is_evidence(
    seed: Seed,
) -> None:
    web = await seed.source("web-1")
    app = await seed.stream(web, "app")
    t = seed.now_ms - 2 * DAY
    stopped = await began_on(
        seed, web, app, "Container stopped", t, kind="observation", key="obs:exited"
    )
    errors = await began_on(seed, web, app, "Migrations failed", t + MIN)
    [story_id] = await judge(seed, stopped, errors)

    view = await worded(seed, story_id, "The app stopped", "It exited and came back failing.")

    assert (view.link, view.evidence, view.cause_issue_id) == ("caused", "restart", stopped)


async def test_a_line_naming_the_first_ones_stream_is_an_error_chain(seed: Seed) -> None:
    web = await seed.source("web-1")
    postgres = await seed.stream(web, "postgres")
    app = await seed.stream(web, "app")
    t = seed.now_ms - 2 * DAY
    fatal = await began_on(seed, web, postgres, "FATAL terminating connection", t)
    refused = await began_on(seed, web, app, "Connection refused", t + MIN)
    await sample(seed, refused, "connect ECONNREFUSED postgres:5432")
    [story_id] = await judge(seed, fatal, refused)

    async with seed.engine.connect() as conn:
        view = await stories.read_story(conn, story_id, now_ms=seed.now_ms)

    assert view is not None
    assert (view.link, view.evidence, view.cause_issue_id) == ("caused", "chain", fatal)


async def test_the_same_entity_named_in_both_is_evidence(seed: Seed) -> None:
    ha = await seed.source("house", kind="home_assistant")
    core = await seed.stream(ha, "Home Assistant Core")
    zigbee = await seed.stream(ha, "Zigbee2MQTT")
    t = seed.now_ms - 2 * DAY
    lost = await began_on(seed, ha, zigbee, "Device not responding", t)
    stale = await began_on(seed, ha, core, "Entity unavailable", t + MIN)
    await sample(seed, lost, "Publish 'set' 'state' to 'climate.boiler' failed")
    await sample(seed, stale, "Update of climate.boiler is taking over 10 seconds")
    [story_id] = await judge(seed, lost, stale)

    async with seed.engine.connect() as conn:
        view = await stories.read_story(conn, story_id, now_ms=seed.now_ms)

    assert view is not None
    assert (view.link, view.evidence) == ("caused", "entity")
