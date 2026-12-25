"""The doctor's checks of the hub's own figures against its own usual range: each only warns."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes import doctor
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.store import vitals
from panoptes.store.model import set_model_settings
from seed import DAY, H, Seed

NOW = int(datetime(2026, 3, 15, 12, tzinfo=UTC).timestamp() * 1000)


async def checks(engine: AsyncEngine, *, triage_off: bool = False) -> dict[str, doctor.Check]:
    async with engine.connect() as conn:
        found = await doctor.vitals(conn, NOW, triage_off=triage_off)
    return {check.name: check for check in found}


async def a_hub_of(engine: AsyncEngine, days: int) -> tuple[Seed, int, int]:
    """A hub that has run passes for `days` days, with one host and one stream."""
    seed = Seed(engine, NOW)
    await seed.run(NOW - days * DAY)
    source = await seed.source(first_read_ms=NOW - days * DAY)
    stream = await seed.stream(source, "app", first_seen_ms=NOW - days * DAY)
    return seed, source, stream


async def issues_on(
    seed: Seed, source: int, stream: int, at_ms: int, n: int, **values: Any
) -> None:
    for number in range(n):
        await seed.issue(
            source,
            stream,
            f"ERROR {at_ms} {number}",
            first_seen_ms=at_ms,
            last_seen_ms=at_ms,
            status="open",
            **values,
        )


def fixes_name_a_settings_page(check: doctor.Check) -> None:
    assert check.fix is not None and "Settings, " in check.fix, check


async def test_a_quiet_hub_is_ok_in_every_vital(engine: AsyncEngine) -> None:
    await a_hub_of(engine, 30)
    found = await checks(engine)
    assert {name: check.status for name, check in found.items()} == {
        "issue rate": "ok",
        "ignore verdicts": "ok",
        "model use": "ok",
        "triage backlog": "ok",
        "stream churn": "ok",
    }


async def test_issues_far_above_the_weeks_median_warn(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    for day in range(1, 8):
        await issues_on(seed, source, stream, NOW - day * DAY - H, 2)
    await issues_on(seed, source, stream, NOW - H, 60)
    # What a first read found was there before, and is no rise.
    await issues_on(seed, source, stream, NOW - 2 * H, 40, baseline=True, kind="observation")
    rate = (await checks(engine))["issue rate"]
    assert rate.status == "warn"
    assert rate.summary == (
        "60 issues began in the last 24 hours; on the median day of the week before, 2 did."
    )
    fixes_name_a_settings_page(rate)


async def maintenance(
    seed: Seed, source: int, start_ms: int, end_ms: int, kind: str = "host_rebooted"
) -> int:
    window = await seed.insert(
        schema.maintenance_windows,
        start_ms=start_ms,
        end_ms=end_ms,
        limit_ms=end_ms,
        settled_ms=end_ms,
    )
    await seed.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=source,
        kind=kind,
        at_ms=start_ms,
        detected_ms=start_ms,
        detail={},
    )
    return window


async def test_what_maintenance_explains_is_no_rise_and_is_counted_apart(
    engine: AsyncEngine,
) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    for day in range(1, 8):
        await issues_on(seed, source, stream, NOW - day * DAY - H, 2)
    await maintenance(seed, source, NOW - 3 * H, NOW - 2 * H)
    await issues_on(seed, source, stream, NOW - 3 * H + 1, 180)
    await issues_on(seed, source, stream, NOW - H, 5)
    rate = (await checks(engine))["issue rate"]
    assert (rate.status, rate.summary) == (
        "ok",
        "5 issues began in the last 24 hours, and 180 more with maintenance; on the median day "
        "of the week before, 2 did without it.",
    )
    # What began beside it is still a rise, by the unexplained ones alone.
    await issues_on(seed, source, stream, NOW - H + 1, 55)
    rate = (await checks(engine))["issue rate"]
    assert rate.status == "warn"
    assert rate.summary.startswith("60 issues began in the last 24 hours, and 180 more")


async def test_days_of_maintenance_do_not_hide_a_rise_behind_a_high_median(
    engine: AsyncEngine,
) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    for day in range(1, 8):
        at = NOW - day * DAY - H
        await maintenance(seed, source, at, at + H // 2)
        await issues_on(seed, source, stream, at, 40)
    await issues_on(seed, source, stream, NOW - H, 60)
    rate = (await checks(engine))["issue rate"]
    assert (rate.status, rate.summary) == (
        "warn",
        "60 issues began in the last 24 hours; on the median day of the week before, 0 did.",
    )


async def test_maintenance_explains_only_what_first_began_in_it_on_its_host(
    engine: AsyncEngine,
) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    other = await seed.source("pi", first_read_ms=NOW - 30 * DAY)
    away = await seed.stream(other, "dns", first_seen_ms=NOW - 30 * DAY)
    # A container's restart explains its own host alone; a host's reboot would explain any.
    window = await maintenance(seed, source, NOW - 3 * H, NOW - 2 * H, "container_restarted")
    inside = NOW - 3 * H + 1
    # Another host's, and a crash, which stays news whatever is under way.
    await issues_on(seed, other, away, inside, 1)
    await issues_on(seed, source, stream, inside + 1, 1, hard_rule=True)
    # Began by itself and came back in the window, which is all its link tells.
    await issues_on(seed, source, stream, NOW - 5 * H, 1, maintenance_id=window)
    # Began in the window and came back since, which took its link away.
    await issues_on(seed, source, stream, inside + 2, 1, episode_started_ms=NOW - H)
    rate = (await checks(engine))["issue rate"]
    assert rate.summary.startswith(
        "3 issues began in the last 24 hours, and 1 more with maintenance;"
    )


async def test_a_rise_under_the_floor_is_ok(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    await issues_on(seed, source, stream, NOW - H, doctor.RATE_FLOOR - 1)
    assert (await checks(engine))["issue rate"].status == "ok"


async def test_a_hub_too_young_for_a_baseline_is_ok(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 3)
    await issues_on(seed, source, stream, NOW - H, 200)
    rate = (await checks(engine))["issue rate"]
    assert rate.status == "ok"
    assert "too young" in rate.summary
    await maintenance(seed, source, NOW - 3 * H, NOW - 2 * H)
    await issues_on(seed, source, stream, NOW - 3 * H, 4)
    rate = (await checks(engine))["issue rate"]
    assert rate.summary.endswith(
        "200 issues began in the last 24 hours, and 4 more with maintenance."
    )


async def verdicts(seed: Seed, issue_id: int, severities: list[str]) -> None:
    for at, severity in enumerate(severities):
        await seed.insert(
            schema.issue_events,
            issue_id=issue_id,
            at_ms=NOW - DAY - at,
            type="verdict",
            detail={"severity": severity, "by": "model"},
        )


async def test_a_week_of_mostly_ignore_verdicts_warns(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    issue = await seed.issue(source, stream, "WARN chatter")
    await verdicts(seed, issue, ["ignore"] * 24 + ["digest"] * 6)
    # Older than the week, so not counted.
    old = await seed.issue(source, stream, "WARN old")
    await seed.insert(
        schema.issue_events,
        issue_id=old,
        at_ms=NOW - 8 * DAY,
        type="verdict",
        detail={"severity": "digest"},
    )
    found = (await checks(engine))["ignore verdicts"]
    assert found.status == "warn"
    assert found.summary == "24 of the last 7 days' 30 verdicts (80 %) were ignore."
    fixes_name_a_settings_page(found)


async def test_few_verdicts_are_too_few_to_judge(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    issue = await seed.issue(source, stream, "WARN chatter")
    await verdicts(seed, issue, ["ignore"] * (doctor.VERDICTS_MIN - 1))
    assert (await checks(engine))["ignore verdicts"].status == "ok"


async def test_model_calls_far_above_the_weeks_median_warn(engine: AsyncEngine) -> None:
    seed, _, _ = await a_hub_of(engine, 30)
    for day in range(1, 8):
        for _ in range(20):
            await seed.call(NOW - day * DAY - H, None, "provider")
    for _ in range(doctor.CALLS_FLOOR + 1):
        await seed.call(NOW - H, None, "provider")
    use = (await checks(engine))["model use"]
    assert use.status == "warn"
    assert use.summary.startswith(
        f"{doctor.CALLS_FLOOR + 1} calls in the last 24 hours; on the median day of the week "
        "before, 20."
    )
    fixes_name_a_settings_page(use)


async def test_a_day_whose_rate_would_pass_the_cap_warns(
    engine: AsyncEngine, box: SecretBox
) -> None:
    seed, _, _ = await a_hub_of(engine, 30)
    async with engine.begin() as conn:
        await set_model_settings(conn, {"monthly_cap_usd": Decimal(20)}, box=box)
    await seed.call(NOW - H, None, "provider", 2_000_000)
    use = (await checks(engine))["model use"]
    assert use.status == "warn"
    assert "At the last day's rate a month would cost $62.00, past the cap of $20.00." in (
        use.summary
    )
    fixes_name_a_settings_page(use)


async def test_spend_well_inside_the_cap_is_ok(engine: AsyncEngine, box: SecretBox) -> None:
    seed, _, _ = await a_hub_of(engine, 30)
    async with engine.begin() as conn:
        await set_model_settings(conn, {"monthly_cap_usd": Decimal(20)}, box=box)
    await seed.call(NOW - H, None, "provider", 100_000)
    assert (await checks(engine))["model use"].status == "ok"


async def test_a_long_backlog_warns(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    for number in range(vitals.BACKLOG_COUNT):
        await seed.issue(source, stream, f"ERROR waiting {number}", status="new")
    backlog = (await checks(engine))["triage backlog"]
    assert backlog.status == "warn"
    assert backlog.summary.startswith(f"{vitals.BACKLOG_COUNT} issues wait for a verdict;")
    fixes_name_a_settings_page(backlog)


async def test_an_issue_waiting_too_long_warns(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    waited = NOW - 30 * H
    await seed.issue(
        source,
        stream,
        "ERROR waiting",
        status="untriaged",
        first_seen_ms=waited,
        episode_started_ms=waited,
    )
    backlog = (await checks(engine))["triage backlog"]
    assert backlog.status == "warn"
    assert backlog.summary == "1 issue waits for a verdict; the oldest has waited 30 h."


async def test_a_muted_issue_is_not_a_backlog(engine: AsyncEngine) -> None:
    # Triage leaves a muted issue for after its mute, so it waits on purpose.
    seed, source, stream = await a_hub_of(engine, 30)
    waited = NOW - 30 * H
    await seed.issue(
        source,
        stream,
        "ERROR muted",
        status="untriaged",
        first_seen_ms=waited,
        episode_started_ms=waited,
        muted_until_ms=NOW + DAY,
    )
    backlog = (await checks(engine))["triage backlog"]
    assert (backlog.status, backlog.summary) == ("ok", "No issue waits for a verdict.")


async def test_an_issue_whose_mute_has_ended_is_counted(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    waited = NOW - 30 * H
    for title, until in (("ERROR was muted", NOW - H), ("ERROR still muted", NOW + H)):
        await seed.issue(
            source,
            stream,
            title,
            status="untriaged",
            first_seen_ms=waited,
            episode_started_ms=waited,
            muted_until_ms=until,
        )
    backlog = (await checks(engine))["triage backlog"]
    assert backlog.status == "warn"
    assert backlog.summary == "1 issue waits for a verdict; the oldest has waited 30 h."


async def test_a_backlog_with_triage_off_is_ok(engine: AsyncEngine) -> None:
    seed, source, stream = await a_hub_of(engine, 30)
    waited = NOW - 30 * H
    await seed.issue(
        source,
        stream,
        "ERROR waiting",
        status="new",
        first_seen_ms=waited,
        episode_started_ms=waited,
    )
    backlog = (await checks(engine, triage_off=True))["triage backlog"]
    assert backlog.status == "ok"
    assert backlog.summary == "Triage is off; 1 issue waits for a verdict."


async def test_a_host_with_more_new_streams_than_old_warns(engine: AsyncEngine) -> None:
    seed, source, _ = await a_hub_of(engine, 30)
    for number in range(4):
        await seed.stream(source, f"old-{number}", first_seen_ms=NOW - 20 * DAY)
    for number in range(doctor.CHURN_FLOOR):
        await seed.stream(source, f"job-{number}", first_seen_ms=NOW - 2 * DAY)
    # A host first read this week found all its streams this week, which is no churn.
    young = await seed.source("new-host", first_read_ms=NOW - 2 * DAY)
    for number in range(30):
        await seed.stream(young, f"svc-{number}", first_seen_ms=NOW - 2 * DAY)
    churn = (await checks(engine))["stream churn"]
    assert churn.status == "warn"
    assert churn.summary == (
        f"nas: {doctor.CHURN_FLOOR} new streams in the last 7 days, beside 5 older."
    )
    fixes_name_a_settings_page(churn)


async def test_a_day_counts_what_happened_at_any_time_in_it(engine: AsyncEngine) -> None:
    # Calls and issues come through the day, not at one moment: each day is counted whole.
    seed, source, stream = await a_hub_of(engine, 30)
    for day in range(1, 8):
        for minute in range(20):
            await seed.call(NOW - day * DAY - minute * 60_000, None, "provider")
    for minute in range(30):
        await seed.call(NOW - H - minute * 60_000, None, "provider")
        await issues_on(seed, source, stream, NOW - H - minute * 60_000, 1)
    found = await checks(engine)
    assert found["model use"].summary.startswith(
        "30 calls in the last 24 hours; on the median day of the week before, 20."
    )
    assert found["issue rate"].summary.startswith("30 ")
