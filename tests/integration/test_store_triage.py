"""Verdicts in the store: settling issues without a model, writing a verdict, and keeping the
effective severity in step with the pins."""

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from panoptes.db import schema
from panoptes.pipeline.lifecycle import IssueState, Status
from panoptes.store import actions
from panoptes.store.pipeline import update_issue
from panoptes.store.triage import (
    MAX_TOPICS,
    SAID_CHARS,
    Verdict,
    Written,
    issue_for_triage,
    open_topics,
    pending_issues,
    refresh_severity,
    retry_issues,
    settle_untriaged,
    write_verdict,
)
from panoptes.triage.severity import Severity
from seed import MIN, Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


def verdict(base: Severity = Severity.ALERT, **changes: Any) -> Verdict:
    values: dict[str, Any] = {
        "severity": base,
        "model_severity": Severity.ALERT,
        "summary": "The job runner cannot reach its queue.",
        "cause": "The queue host refused the connection.",
        "next_step": "Check that the queue container is running.",
        "by": "model",
        "note": None,
        "model": "example-model",
        "base": base,
    }
    return Verdict(**(values | changes))


async def row(engine: AsyncEngine, issue_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.issues).where(schema.issues.c.id == issue_id))
        ).one()


async def events(engine: AsyncEngine, issue_id: int) -> list[tuple[str, dict[str, Any]]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue_id).order_by(e.id)
        )
        return [(t, dict(d)) for t, d in rows]


async def write(
    engine: AsyncEngine, issue_id: int, read_status: str, v: Verdict, **kw: Any
) -> Written | None:
    args: dict[str, Any] = {"reason": "new", "baseline": False, "now_ms": 1_000}
    async with engine.begin() as conn:
        return await write_verdict(conn, issue_id, read_status, v, **(args | kw))


async def test_settle_untriaged_moves_new_and_returned_issues(seed: Seed) -> None:
    source = await seed.source()
    statuses = ["new", "returned", "worse", "open", "resolved", "untriaged"]
    ids = [await seed.issue(source, None, f"ERROR {s}", status=s) for s in statuses]
    async with seed.engine.begin() as conn:
        assert await settle_untriaged(conn) == 2
    after = [(await row(seed.engine, i)).status for i in ids]
    assert after == ["untriaged", "untriaged", "worse", "open", "resolved", "untriaged"]


async def test_settle_untriaged_can_be_kept_to_some_issues(seed: Seed) -> None:
    source = await seed.source()
    one = await seed.issue(source, None, "ERROR one", status="new")
    two = await seed.issue(source, None, "ERROR two", status="new")
    async with seed.engine.begin() as conn:
        assert await settle_untriaged(conn, [two]) == 1
        assert await settle_untriaged(conn, []) == 0
    assert [(await row(seed.engine, i)).status for i in (one, two)] == ["new", "untriaged"]


async def test_a_verdict_opens_the_issue_and_is_kept(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x", status="new")
    assert await write(seed.engine, issue, "new", verdict(), now_ms=seed.now_ms)
    stored = await row(seed.engine, issue)
    assert (stored.status, stored.severity, stored.triaged_ms) == ("open", "alert", seed.now_ms)
    assert stored.verdict == {
        "summary": "The job runner cannot reach its queue.",
        "cause": "The queue host refused the connection.",
        "next_step": "Check that the queue container is running.",
        "by": "model",
        "model_severity": "alert",
        "note": None,
        "model": "example-model",
        "at_ms": seed.now_ms,
        "base": "alert",
        "action": None,
        "action_reason": "",
    }
    assert await events(seed.engine, issue) == [
        (
            "verdict",
            {
                "severity": "alert",
                "model_severity": "alert",
                "by": "model",
                "reason": "new",
                "baseline": False,
                "alert": True,
                "model": "example-model",
                "said": "The job runner cannot reach its queue.",
            },
        )
    ]


async def test_a_verdict_event_keeps_the_severity_before_and_the_model_s_words_cut_short(
    seed: Seed,
) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x", status="worse", severity="digest")
    long = "w" * 500
    await write(seed.engine, issue, "worse", verdict(summary=long), now_ms=seed.now_ms)
    template = verdict(Severity.IGNORE, by="template", model=None, summary="A known thing.")
    now = (await row(seed.engine, issue)).status
    await write(seed.engine, issue, now, template, now_ms=seed.now_ms + 1)
    (_, first), (_, second) = await events(seed.engine, issue)
    assert (first["before"], first["severity"]) == ("digest", "alert")
    assert first["model"] == "example-model"
    assert first["said"] == long[:SAID_CHARS]
    # No model gave it: no model and no words of one.
    assert second["before"] == "alert"
    assert "model" not in second and "said" not in second


async def test_a_verdict_is_not_written_over_a_status_that_moved_on(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x", status="resolved")
    before = await row(seed.engine, issue)
    assert not await write(seed.engine, issue, "untriaged", verdict())
    assert await row(seed.engine, issue) == before
    assert await events(seed.engine, issue) == []


async def test_a_verdict_takes_the_pins_as_they_are_when_written(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest")
    by_stream = await seed.issue(source, stream, "ERROR a", status="untriaged")
    by_issue = await seed.issue(source, stream, "ERROR b", status="worse", pin="ignore")
    assert await write(seed.engine, by_stream, "untriaged", verdict())
    assert await write(seed.engine, by_issue, "worse", verdict(model_severity=None, by="fallback"))
    assert (await row(seed.engine, by_stream)).severity == "digest"
    assert (await row(seed.engine, by_issue)).severity == "ignore"
    [(_, detail)] = await events(seed.engine, by_stream)
    assert detail["severity"] == "digest"


async def test_a_verdict_alerts_only_when_the_issue_is_not_muted_or_baseline(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    plain = await seed.issue(source, stream, "ERROR a", status="new")
    muted = await seed.issue(source, stream, "ERROR b", status="new", muted_until_ms=2_000)
    learned = await seed.issue(source, stream, "ERROR c", status="untriaged")
    pinned = await seed.issue(source, stream, "ERROR d", status="new", pin="digest")
    assert await write(seed.engine, plain, "new", verdict()) == Written(Severity.ALERT, True)
    assert await write(seed.engine, muted, "new", verdict()) == Written(Severity.ALERT, False)
    written = await write(seed.engine, learned, "untriaged", verdict(), baseline=True)
    assert written == Written(Severity.ALERT, False)
    assert await write(seed.engine, pinned, "new", verdict()) == Written(Severity.DIGEST, False)
    [(_, detail)] = await events(seed.engine, muted)
    assert detail["alert"] is False


async def test_refresh_follows_the_pins_and_leaves_an_issue_without_a_verdict(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    triaged = await seed.issue(source, stream, "ERROR a", status="new")
    untriaged = await seed.issue(source, stream, "ERROR b", status="untriaged")
    assert await write(seed.engine, triaged, "new", verdict(Severity.DIGEST))
    await seed.update(schema.streams, stream, pin="alert")
    await seed.update(schema.issues, untriaged, pin="alert")
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [triaged, untriaged])
    assert (await row(seed.engine, triaged)).severity == "alert"
    assert (await row(seed.engine, untriaged)).severity is None
    await seed.update(schema.streams, stream, pin=None)
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [triaged])
    assert (await row(seed.engine, triaged)).severity == "digest"


@pytest.mark.parametrize(
    ("origin", "hard_rule_severity"), [("suggestion", "alert"), ("owner", "digest")]
)
async def test_a_suggested_digest_pin_leaves_a_hard_rule_alerting(
    seed: Seed, origin: str, hard_rule_severity: str
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin=origin)
    hard = await seed.issue(source, stream, "obs:oom_killed", status="new", hard_rule=True)
    plain = await seed.issue(source, stream, "ERROR a", status="new")
    for issue in (hard, plain):
        assert await write(seed.engine, issue, "new", verdict(Severity.ALERT))
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [hard, plain])
    assert (await row(seed.engine, hard)).severity == hard_rule_severity
    assert (await row(seed.engine, plain)).severity == "digest"


async def test_an_owner_digest_pin_still_outranks_a_hard_rule(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest")
    hard = await seed.issue(source, stream, "obs:oom_killed", status="new", hard_rule=True)
    assert await write(seed.engine, hard, "new", verdict(Severity.ALERT))
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [hard])
    assert (await row(seed.engine, hard)).severity == "digest"


@pytest.mark.parametrize(("origin", "observed"), [("suggestion", "alert"), ("owner", "digest")])
async def test_a_suggested_digest_pin_applies_to_log_issues_only(
    seed: Seed, origin: str, observed: str
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin=origin)
    exited = await seed.observation(source, stream, "exited", status="new")
    plain = await seed.issue(source, stream, "ERROR a", status="new")
    for issue in (exited, plain):
        assert await write(seed.engine, issue, "new", verdict(Severity.ALERT))
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [exited, plain])
    assert (await row(seed.engine, exited)).severity == observed
    assert (await row(seed.engine, plain)).severity == "digest"


async def test_pinning_an_issue_refreshes_its_severity(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR a", status="new")
    assert await write(seed.engine, issue, "new", verdict(Severity.ALERT))
    async with seed.engine.begin() as conn:
        assert await actions.set_pin(conn, issue, "ignore", seed.now_ms)
    assert (await row(seed.engine, issue)).severity == "ignore"
    async with seed.engine.begin() as conn:
        assert await actions.set_pin(conn, issue, None, seed.now_ms + MIN)
    assert (await row(seed.engine, issue)).severity == "alert"


@pytest.mark.parametrize("status", [Status.WORSE, Status.RETURNED])
async def test_an_issue_that_got_worse_or_came_back_loses_its_old_severity(
    seed: Seed, status: Status
) -> None:
    source = await seed.source()
    issue_id = await seed.issue(source, None, "ERROR queue refused", status="new")
    assert await write(seed.engine, issue_id, "new", verdict(Severity.IGNORE)) is not None
    state = IssueState(
        status=status, first_seen_ms=0, last_seen_ms=1, count=2, episode_started_ms=0
    )
    async with seed.engine.begin() as conn:
        await update_issue(conn, issue_id, state)
        await refresh_severity(conn, [issue_id])
    found = await row(seed.engine, issue_id)
    assert (found.status, found.severity) == (str(status), None)
    assert found.verdict["base"] == "ignore"


async def test_an_issue_that_stays_open_keeps_its_severity(seed: Seed) -> None:
    source = await seed.source()
    issue_id = await seed.issue(source, None, "ERROR queue refused", status="new")
    await write(seed.engine, issue_id, "new", verdict(Severity.DIGEST))
    state = IssueState(
        status=Status.OPEN, first_seen_ms=0, last_seen_ms=1, count=2, episode_started_ms=0
    )
    async with seed.engine.begin() as conn:
        await update_issue(conn, issue_id, state)
    assert (await row(seed.engine, issue_id)).severity == "digest"


async def test_issue_for_triage_reads_one_issue_in_any_status(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    pending = await seed.issue(source, stream, "ERROR pending", status="untriaged")
    opened = await seed.issue(source, stream, "ERROR open", status="open")
    done = await seed.issue(source, None, "ERROR done", status="resolved")
    async with seed.engine.connect() as conn:
        (expected,) = await pending_issues(conn, 0)
        assert await issue_for_triage(conn, pending, 0) == expected
        found_open = await issue_for_triage(conn, opened, 0)
        found_done = await issue_for_triage(conn, done, 0)
        assert await issue_for_triage(conn, 999_999, 0) is None
    assert found_open is not None and found_open.status is Status.OPEN
    assert found_open.stream_name == "app"
    assert found_done is not None and found_done.status is Status.RESOLVED
    assert found_done.stream_id is None


async def test_a_verdict_can_be_written_without_queuing_an_alert(seed: Seed) -> None:
    source = await seed.source()
    issue = await seed.issue(source, None, "ERROR x", status="untriaged")
    written = await write(seed.engine, issue, "untriaged", verdict(), queue_alert=False)
    assert written == Written(Severity.ALERT, False)
    async with seed.engine.connect() as conn:
        queued = (await conn.execute(sa.select(schema.alert_queue))).all()
    assert queued == []
    assert (await events(seed.engine, issue))[-1][1]["alert"] is False


async def test_a_model_verdict_keeps_its_topic_and_one_without_leaves_it(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    issue = await seed.issue(source, stream, "ERROR x", status="new")
    assert await write(
        seed.engine, issue, "new", verdict(topic="  Apple TV \t connection "), now_ms=seed.now_ms
    )
    assert (await row(seed.engine, issue)).topic == "Apple TV connection"
    # A verdict with no topic (a rule's, a pin's) leaves the model's where it was.
    assert await write(seed.engine, issue, "open", verdict(by="owner"), now_ms=seed.now_ms)
    assert (await row(seed.engine, issue)).topic == "Apple TV connection"
    # One the model gave empty is kept empty, so that it is not asked for again.
    assert await write(seed.engine, issue, "open", verdict(topic=""), now_ms=seed.now_ms)
    assert (await row(seed.engine, issue)).topic == ""


FALLBACK = {"by": "fallback", "summary": "Triage failed.", "base": "digest"}


async def retried_ids(seed: Seed) -> list[int]:
    async with seed.engine.connect() as conn:
        found = await retry_issues(conn, seed.now_ms - seed.now_ms % 3_600_000, seed.now_ms, 10)
        return [issue.id for issue in found]


async def test_retry_issues_takes_fallback_verdicts_once(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    failed = await seed.issue(source, stream, "a", status="open", verdict=FALLBACK)
    await seed.issue(source, stream, "b", status="open", verdict=FALLBACK | {"retried": True})
    await seed.issue(source, stream, "c", status="open", verdict=FALLBACK | {"by": "model"})
    assert await retried_ids(seed) == [failed]


async def test_retry_issues_skips_muted_and_ignored(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    quiet = await seed.stream(source, "quiet", pin="ignore")
    new = await seed.source("new", first_read_ms=None)
    young = await seed.stream(new, "young")
    base = {"status": "open", "verdict": FALLBACK}
    await seed.issue(source, stream, "muted", muted_until_ms=seed.now_ms + 60 * MIN, **base)
    await seed.issue(source, stream, "pinned", pin="ignore", **base)
    await seed.issue(source, quiet, "in an ignored stream", **base)
    # A source on its first read is sent again like any other.
    first = await seed.issue(new, young, "first read", last_seen_ms=seed.now_ms - 2 * MIN, **base)
    ended = await seed.issue(source, stream, "mute ended", muted_until_ms=seed.now_ms - MIN, **base)
    assert sorted(await retried_ids(seed)) == sorted([ended, first])


async def test_open_topics_is_hub_wide(seed: Seed) -> None:
    db = await seed.source("db-1")
    store = await seed.source("store-2")
    db_app = await seed.stream(db, "app")
    store_app = await seed.stream(store, "app")
    now = seed.now_ms
    await seed.issue(db, db_app, "ERROR a", topic="Backups failing", last_seen_ms=now - 3 * MIN)
    await seed.issue(store, store_app, "ERROR b", topic="Disk filling", last_seen_ms=now - 2 * MIN)
    await seed.issue(store, store_app, "ERROR c", topic="BACKUPS failing", last_seen_ms=now - MIN)
    await seed.issue(db, db_app, "ERROR d", topic="Old", status="resolved", last_seen_ms=now)
    await seed.issue(db, db_app, "ERROR e", topic="", last_seen_ms=now)
    await seed.observation(store, None, "unreachable", topic="Host down", last_seen_ms=now)
    async with seed.engine.connect() as conn:
        topics = await open_topics(conn)
    assert [t.lower() for t in topics] == ["backups failing", "disk filling"]


async def test_open_topics_keeps_to_its_cap(seed: Seed) -> None:
    source = await seed.source()
    app = await seed.stream(source, "app")
    for n in range(MAX_TOPICS + 5):
        await seed.issue(source, app, f"ERROR {n}", topic=f"Topic {n}")
    async with seed.engine.connect() as conn:
        assert len(await open_topics(conn)) == MAX_TOPICS


async def test_a_digest_pin_on_trial_holds_a_log_issue_until_it_gets_worse(seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin="trial")
    plain = await seed.issue(source, stream, "ERROR a", status="new")
    worse = await seed.issue(
        source, stream, "ERROR b", status="worse", escalated_ms=seed.now_ms - MIN
    )
    hard = await seed.issue(source, stream, "obs:oom_killed", status="new", hard_rule=True)
    exited = await seed.observation(source, stream, "exited", status="new")
    assert await write(seed.engine, plain, "new", verdict()) == Written(Severity.DIGEST, False)
    # Written as the pass that saw it get worse writes it: it alerts there and then.
    assert await write(seed.engine, worse, "worse", verdict()) == Written(Severity.ALERT, True)
    assert await write(seed.engine, hard, "new", verdict()) == Written(Severity.ALERT, True)
    assert await write(seed.engine, exited, "new", verdict()) == Written(Severity.ALERT, True)
    async with seed.engine.begin() as conn:
        await refresh_severity(conn, [plain, worse, hard, exited])
    found = [(await row(seed.engine, issue)).severity for issue in (plain, worse, hard, exited)]
    assert found == ["digest", "alert", "alert", "alert"]


@pytest.mark.parametrize("origin", ["owner", "suggestion"])
async def test_a_pin_that_is_no_trial_holds_an_issue_that_got_worse_too(
    seed: Seed, origin: str
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin=origin)
    worse = await seed.issue(
        source, stream, "ERROR b", status="worse", escalated_ms=seed.now_ms - MIN
    )
    assert await write(seed.engine, worse, "worse", verdict()) == Written(Severity.DIGEST, False)
