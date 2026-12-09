"""The false-positive figures: what each source raised in a period and how the owner settled it."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store.noise import PERIODS, SourceNoise, read_noise
from seed import DAY, Seed

NOW = 1_800_000_000_000


@pytest.fixture
def seed(engine: AsyncEngine) -> Seed:
    return Seed(engine, NOW)


async def raised(seed: Seed, source_id: int, title: str, **values: Any) -> int:
    values.setdefault("first_seen_ms", NOW - DAY)
    values.setdefault("status", "open")
    return await seed.issue(source_id, None, title, **values)


async def event(seed: Seed, issue_id: int, type_: str, **detail: Any) -> None:
    await seed.insert(
        schema.issue_events, issue_id=issue_id, at_ms=NOW - 1000, type=type_, detail=detail
    )


async def noise(
    engine: AsyncEngine, days: int = 30, keep_resolved_days: int = 90
) -> list[SourceNoise]:
    async with engine.connect() as conn:
        return await read_noise(conn, now_ms=NOW, days=days, keep_resolved_days=keep_resolved_days)


def row(source_id: int, **counts: int) -> SourceNoise:
    return SourceNoise(source_id, "nas", "docker_local", **counts)


def test_the_periods_are_a_week_a_month_and_a_quarter() -> None:
    assert PERIODS == (7, 30, 90)


async def test_each_way_of_settling_an_issue_is_counted_once_in_its_own_column(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    alerted = await raised(seed, source, "alerted")
    await event(seed, alerted, "alert_sent", notification_id=1)
    muted = await raised(seed, source, "muted")
    await event(seed, muted, "muted", by="owner", until_ms=None)
    ignored = await raised(seed, source, "ignored")
    await event(seed, ignored, "ignored", by="owner")
    await raised(
        seed, source, "pinned down", pin="digest", verdict={"base": "alert", "summary": "x"}
    )
    await raised(seed, source, "untouched", status="resolved", resolved_ms=NOW - 1000)
    await raised(seed, source, "still open")

    assert await noise(engine) == [
        row(source, raised=6, alerted=1, muted=1, ignored=1, pinned_down=1, resolved_untouched=1)
    ]


async def test_a_second_event_of_a_kind_does_not_count_the_issue_twice(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    issue = await raised(seed, source, "noisy")
    for _ in range(3):
        await event(seed, issue, "alert_sent", notification_id=1)
        await event(seed, issue, "muted", by="owner", until_ms=None)

    assert await noise(engine) == [row(source, raised=1, alerted=1, muted=1)]


async def test_the_period_counts_by_when_an_issue_was_first_seen(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    await raised(seed, source, "recent", first_seen_ms=NOW - 3 * DAY)
    await raised(seed, source, "older", first_seen_ms=NOW - 31 * DAY)
    await raised(seed, source, "oldest", first_seen_ms=NOW - 91 * DAY)

    assert [r.raised for r in await noise(engine, 7)] == [1]
    assert [r.raised for r in await noise(engine, 30)] == [1]
    assert [r.raised for r in await noise(engine, 90)] == [2]


async def test_an_issue_the_owner_resolved_is_not_resolved_untouched(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    issue = await raised(seed, source, "by hand", status="resolved", resolved_ms=NOW - 1000)
    await event(seed, issue, "resolved", by="owner")

    assert await noise(engine) == [row(source, raised=1)]


async def test_a_resolution_by_the_pipeline_is_not_an_owner_action(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    issue = await raised(seed, source, "quiet", status="resolved", resolved_ms=NOW - 1000)
    await event(seed, issue, "resolved", by="quiet_period")

    assert await noise(engine) == [row(source, raised=1, resolved_untouched=1)]


async def test_an_issue_whose_history_housekeeping_pruned_is_not_resolved_untouched(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    first_seen = NOW - 20 * DAY
    # Resolved more than `keep_resolved_days` ago, so its events, an owner's among them, may be
    # gone: nothing can be said of how it was settled.
    await raised(
        seed,
        source,
        "pruned",
        status="resolved",
        first_seen_ms=first_seen,
        resolved_ms=NOW - 8 * DAY,
    )
    await raised(
        seed, source, "kept", status="resolved", first_seen_ms=first_seen, resolved_ms=NOW - 6 * DAY
    )

    assert await noise(engine, keep_resolved_days=7) == [
        row(source, raised=2, resolved_untouched=1)
    ]
    assert await noise(engine, keep_resolved_days=90) == [
        row(source, raised=2, resolved_untouched=2)
    ]


async def test_a_stream_pin_below_the_base_keeps_an_issue_out_of_resolved_untouched(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="ignore")
    await seed.issue(
        source,
        stream,
        "quietened",
        status="resolved",
        first_seen_ms=NOW - DAY,
        resolved_ms=NOW - 1000,
        verdict={"base": "alert", "summary": "x"},
    )

    assert await noise(engine) == [row(source, raised=1, pinned_down=1)]


@pytest.mark.parametrize(
    ("type_", "detail"),
    [
        ("muted", {"by": "owner", "until_ms": None}),
        ("unmuted", {"by": "owner"}),
        ("pinned", {"pin": "alert"}),
        ("ignored", {"by": "owner"}),
    ],
)
async def test_any_owner_event_keeps_a_resolved_issue_out_of_resolved_untouched(
    engine: AsyncEngine, seed: Seed, type_: str, detail: dict[str, Any]
) -> None:
    source = await seed.source()
    issue = await raised(seed, source, "touched", status="resolved", resolved_ms=NOW - 1000)
    await event(seed, issue, type_, **detail)

    assert [r.resolved_untouched for r in await noise(engine)] == [0]


@pytest.mark.parametrize(
    ("pin", "base", "down"),
    [
        ("digest", "alert", 1),
        ("ignore", "alert", 1),
        ("ignore", "digest", 1),
        ("ignore", None, 1),
        ("alert", "digest", 0),
        ("alert", "ignore", 0),
        ("digest", "digest", 0),
        ("digest", None, 0),
        (None, "alert", 0),
    ],
)
async def test_a_pin_ranked_below_the_verdicts_base_is_pinned_down(
    engine: AsyncEngine, seed: Seed, pin: str | None, base: str | None, down: int
) -> None:
    source = await seed.source()
    verdict = None if base is None else {"base": base, "summary": "x"}
    await raised(seed, source, "pinned", pin=pin, verdict=verdict)

    assert [r.pinned_down for r in await noise(engine)] == [down]


async def test_a_source_with_no_issues_is_listed_with_zeros_in_id_order(
    engine: AsyncEngine, seed: Seed
) -> None:
    first = await seed.source("nas")
    second = await seed.source("edge", kind="home_assistant")
    await raised(seed, second, "something")

    assert await noise(engine) == [
        row(first),
        SourceNoise(second, "edge", "home_assistant", raised=1),
    ]


async def test_an_issue_of_one_source_is_counted_for_that_source_only(
    engine: AsyncEngine, seed: Seed
) -> None:
    first = await seed.source("nas")
    second = await seed.source("edge")
    issue = await raised(seed, first, "loud")
    await event(seed, issue, "alert_sent", notification_id=1)
    await raised(seed, second, "quiet")

    found = await noise(engine)
    assert [(r.source_id, r.raised, r.alerted) for r in found] == [(first, 1, 1), (second, 1, 0)]


@pytest.mark.parametrize(
    ("issue_pin", "stream_pin", "base", "down"),
    [
        (None, "ignore", "alert", 1),
        (None, "digest", "alert", 1),
        (None, "alert", "digest", 0),
        (None, "digest", "digest", 0),
        ("alert", "ignore", "digest", 0),
        ("digest", "alert", "alert", 1),
        ("digest", None, "alert", 1),
    ],
)
async def test_the_effective_pin_is_the_issues_or_failing_that_its_streams(
    engine: AsyncEngine,
    seed: Seed,
    issue_pin: str | None,
    stream_pin: str | None,
    base: str,
    down: int,
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "web", pin=stream_pin)
    await seed.issue(
        source, stream, "pinned", pin=issue_pin, verdict={"base": base, "summary": "x"}
    )

    assert [r.pinned_down for r in await noise(engine)] == [down]


async def test_an_issue_of_a_source_as_a_whole_has_no_stream_pin_to_count(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    await seed.stream(source, "web", pin="ignore")
    await raised(seed, source, "whole source", verdict={"base": "alert", "summary": "x"})

    assert [r.pinned_down for r in await noise(engine)] == [0]


async def test_events_of_issues_outside_the_period_do_not_count(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    old = await raised(seed, source, "old", first_seen_ms=NOW - 60 * DAY, status="resolved")
    await event(seed, old, "alert_sent", notification_id=1)
    await event(seed, old, "muted", by="owner", until_ms=None)

    assert await noise(engine, 30) == [row(source)]
    assert await noise(engine, 90) == [row(source, raised=1, alerted=1, muted=1)]


async def test_a_stream_pin_on_trial_is_not_the_owners_pinning_down(
    engine: AsyncEngine, seed: Seed
) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app", pin="digest", pin_origin="trial")
    await seed.issue(
        source,
        stream,
        "held by the trial",
        status="resolved",
        first_seen_ms=NOW - DAY,
        resolved_ms=NOW - 1000,
        verdict={"base": "alert", "summary": "x"},
    )
    # Panoptes set the pin alone, so the owner did nothing to this issue.
    assert await noise(engine) == [row(source, raised=1, resolved_untouched=1)]
