"""The nightly suggestion to ignore a topic's noise: the patterns the model judged harmless and
suggested ignoring, gathered by host and topic, and accepted whole or in part."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.learning.ignorable import KIND, Ignorable, proposals
from panoptes.learning.producers import run_producers
from panoptes.store import suggestions
from panoptes.store.suggestions import Outcome, Status
from seed import DAY, H, Seed

NOW = 1_800_000_000_000
REASON = "Routine retries that recover by themselves."


async def noise(
    seed: Seed,
    source: int,
    stream: int,
    title: str,
    *,
    topic: str = "Radio retries",
    days: int = 4,
    per_hour: int = 5,
    severities: tuple[str, ...] = ("ignore", "ignore"),
    **values: Any,
) -> int:
    """A set-aside pattern judged harmless and suggested for ignoring, seen once on each of the
    last `days` days, and assessed once for each of `severities`."""
    verdict = {"action": "ignore_pattern", "action_reason": REASON, "summary": "Noise."}
    row: dict[str, Any] = {
        "status": "open",
        "severity": "ignore",
        "verdict": verdict,
        "topic": topic,
        "key": f"log:{title}",
        "first_seen_ms": NOW - 20 * DAY,
    }
    issue = await seed.issue(source, stream, title, **(row | values))
    for d in range(days):
        hour = NOW - (d * DAY) - 3 * H
        await seed.put(schema.issue_hours, issue_id=issue, hour_ms=hour, count=per_hour)
    for n, severity in enumerate(severities):
        await seed.insert(
            schema.issue_events,
            issue_id=issue,
            at_ms=NOW - (n + 1) * DAY,
            type="verdict",
            detail={"severity": severity, "by": "model", "alert": False},
        )
    return issue


async def hub(engine: AsyncEngine) -> tuple[Seed, int, int]:
    seed = Seed(engine, NOW)
    host = await seed.source("lab")
    stream = await seed.stream(host, "radio")
    return seed, host, stream


async def test_a_topics_steady_noise_is_one_suggestion_with_its_evidence(
    engine: AsyncEngine,
) -> None:
    seed, host, stream = await hub(engine)
    loud = await noise(seed, host, stream, "radio: retry <n> of <n>", per_hour=24)
    quiet = await noise(seed, host, stream, "radio: slow answer from <ip>", days=3)

    async with engine.connect() as conn:
        [found] = await proposals(conn, NOW)

    assert found.title == "Ignore “Radio retries” on lab"
    assert found.dedupe_key == f"{KIND}:{host}:radio retries"
    assert found.proposal == {"source_id": host, "topic": "Radio retries"}
    assert found.why == (
        "The model judged these 2 patterns harmless each of the 4 times it looked at them, and "
        "suggested ignoring each. None ever alerted, and each was seen on at least 3 of the last "
        "14 days."
    )
    evidence = found.evidence
    # The noisiest first.
    assert [p["issue_id"] for p in evidence["patterns"]] == [loud, quiet]
    assert evidence["patterns"][0] == {
        "issue_id": loud,
        "title": "radio: retry <n> of <n>",
        "stream": "radio",
        "per_day": round(4 * 24 / 14, 1),
        "days": 4,
    }
    assert evidence["reason"] == REASON
    assert evidence["looked"] == 4
    assert sum(1 for d in evidence["seen"] if d) == 4
    assert len(evidence["seen"]) == 14


async def test_each_host_and_topic_is_its_own_suggestion(engine: AsyncEngine) -> None:
    seed, host, stream = await hub(engine)
    other = await seed.source("shed")
    other_stream = await seed.stream(other, "radio")
    await noise(seed, host, stream, "radio: retry <n>")
    await noise(seed, host, stream, "radio: scan took <n> s", topic="Radio scans")
    await noise(seed, other, other_stream, "radio: retry <n>")
    # The same topic, written in another case, is the same.
    await noise(seed, host, stream, "radio: retry again", topic="radio RETRIES")

    async with engine.connect() as conn:
        found = await proposals(conn, NOW)

    assert sorted(p.title for p in found) == [
        "Ignore “Radio retries” on lab",
        "Ignore “Radio retries” on shed",
        "Ignore “Radio scans” on lab",
    ]
    [both] = [p for p in found if p.source_id == host and "retries" in p.title]
    assert len(both.evidence["patterns"]) == 2


async def test_what_is_not_steady_harmless_noise_is_left_out(engine: AsyncEngine) -> None:
    seed, host, stream = await hub(engine)
    await noise(seed, host, stream, "seen on two days", days=2)
    await noise(seed, host, stream, "once judged worth the digest", severities=("digest", "ignore"))
    await noise(seed, host, stream, "a hard rule", hard_rule=True)
    await noise(seed, host, stream, "no topic", topic="")
    await noise(seed, host, stream, "resolved", status="resolved")
    await noise(seed, host, stream, "now worth the digest", severity="digest")
    other_action = {"action": "none", "summary": "Noise."}
    await noise(seed, host, stream, "nothing suggested", verdict=other_action)
    reopened = await noise(seed, host, stream, "reopened by the owner")
    await seed.insert(
        schema.issue_events, issue_id=reopened, at_ms=NOW - DAY, type="reopened", detail={}
    )
    ruled = await noise(seed, host, stream, "already ruled")
    await seed.insert(
        schema.ignore_rules,
        kind="fingerprint",
        stream_id=stream,
        value="log:already ruled",
        created_ms=NOW - DAY,
    )
    gone = await seed.stream(host, "gone", gone=True)
    await noise(seed, host, gone, "on a stream that is gone")
    assert ruled

    async with engine.connect() as conn:
        assert await proposals(conn, NOW) == []


async def _offered(engine: AsyncEngine) -> suggestions.Suggestion:
    await run_producers(engine, NOW, (Ignorable(),))
    async with engine.connect() as conn:
        [offered] = (await suggestions.listing(conn, NOW)).open
    return offered


async def _rules(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        found = await conn.scalars(sa.select(schema.ignore_rules.c.value).order_by("value"))
        return list(found)


async def _status(engine: AsyncEngine, issue_id: int) -> str:
    async with engine.connect() as conn:
        found = await conn.scalar(
            sa.select(schema.issues.c.status).where(schema.issues.c.id == issue_id)
        )
        return str(found)


async def test_accepting_ignores_every_pattern_and_undo_takes_it_back(
    engine: AsyncEngine,
) -> None:
    seed, host, stream = await hub(engine)
    first = await noise(seed, host, stream, "radio: retry <n>")
    second = await noise(seed, host, stream, "radio: slow answer")
    offered = await _offered(engine)

    decided = await suggestions.accept(engine, offered.id, offered.revision, NOW)

    assert decided.outcome is Outcome.DONE
    assert await _rules(engine) == ["log:radio: retry <n>", "log:radio: slow answer"]
    assert {await _status(engine, first), await _status(engine, second)} == {"resolved"}

    assert decided.suggestion is not None
    undone = await suggestions.undo(engine, offered.id, decided.suggestion.revision, NOW + H)

    assert undone.outcome is Outcome.DONE
    assert await _rules(engine) == []
    assert {await _status(engine, first), await _status(engine, second)} == {"open"}


async def test_the_owner_may_accept_only_the_patterns_they_chose(engine: AsyncEngine) -> None:
    seed, host, stream = await hub(engine)
    kept = await noise(seed, host, stream, "radio: retry <n>")
    chosen = await noise(seed, host, stream, "radio: slow answer")
    elsewhere = await noise(seed, host, stream, "radio: scan", topic="Radio scans")
    await run_producers(engine, NOW, (Ignorable(),))
    async with engine.connect() as conn:
        listed = (await suggestions.listing(conn, NOW)).open
    [offered] = [s for s in listed if s.title == "Ignore “Radio retries” on lab"]

    # An id of another topic, chosen by a page out of date or by hand, is passed over.
    decided = await suggestions.accept(
        engine, offered.id, offered.revision, NOW, chosen=[chosen, elsewhere]
    )

    assert decided.outcome is Outcome.DONE
    assert await _rules(engine) == ["log:radio: slow answer"]
    assert await _status(engine, kept) == "open"
    assert await _status(engine, elsewhere) == "open"
    assert decided.suggestion is not None
    applied = decided.suggestion.applied
    assert applied is not None
    assert applied["issue_ids"] == [chosen]
    assert len(applied["rule_ids"]) == 1


async def test_a_card_whose_patterns_are_no_longer_noise_expires_on_accept(
    engine: AsyncEngine,
) -> None:
    seed, host, stream = await hub(engine)
    issue = await noise(seed, host, stream, "radio: retry <n>")
    offered = await _offered(engine)
    await seed.update(schema.issues, issue, severity="alert")

    decided = await suggestions.accept(engine, offered.id, offered.revision, NOW)

    assert decided.outcome is Outcome.NOT_APPLICABLE
    async with engine.connect() as conn:
        found = await suggestions.get(conn, offered.id)
    assert found is not None
    assert found.status is Status.EXPIRED
    assert await _rules(engine) == []


async def test_a_dismissed_topic_is_not_offered_again(engine: AsyncEngine) -> None:
    seed, host, stream = await hub(engine)
    await noise(seed, host, stream, "radio: retry <n>")
    offered = await _offered(engine)
    async with engine.begin() as conn:
        await suggestions.dismiss(conn, offered.id, offered.revision, NOW)
    # A pattern joins the topic, and the night comes round again.
    await noise(seed, host, stream, "radio: slow answer")

    await run_producers(engine, NOW + DAY, (Ignorable(),))

    async with engine.connect() as conn:
        assert (await suggestions.listing(conn, NOW + DAY)).open == []


async def test_a_new_pattern_refreshes_the_open_card_in_place(engine: AsyncEngine) -> None:
    seed, host, stream = await hub(engine)
    await noise(seed, host, stream, "radio: retry <n>")
    offered = await _offered(engine)
    await noise(seed, host, stream, "radio: slow answer")

    await run_producers(engine, NOW + H, (Ignorable(),))

    async with engine.connect() as conn:
        [again] = (await suggestions.listing(conn, NOW + H)).open
    assert again.id == offered.id
    assert len(again.evidence["patterns"]) == 2
