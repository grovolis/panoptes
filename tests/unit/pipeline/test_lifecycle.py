import random
from dataclasses import replace
from typing import Any

import pytest

from panoptes.pipeline.lifecycle import (
    IssueState,
    Policy,
    Status,
    Transition,
    baseline,
    observe,
    quiet,
    quiet_wait_ms,
    reopen_by_owner,
    resolve_by_owner,
    settle_after_triage,
    settle_without_model,
)

H = 3_600_000
DAY = 24 * H
T0 = 1_700_000_000_000
P = Policy()


def state(status: Status, **changes: Any) -> IssueState:
    base = IssueState(
        status=status,
        first_seen_ms=T0 - 10 * DAY,
        last_seen_ms=T0,
        count=4,
        episode_started_ms=T0 - 10 * DAY,
    )
    return replace(base, **changes)


new = state(Status.NEW)
untriaged = state(Status.UNTRIAGED)
open_ = state(Status.OPEN)
resolved = state(Status.RESOLVED, resolved_ms=T0 - H)


def test_first_sighting_is_new() -> None:
    s, t = observe(None, now_ms=T0, occurrences=4, last_hour_count=4, policy=P)
    assert (s.status, s.count, s.first_seen_ms, t) == (Status.NEW, 4, T0, [Transition.CREATED])
    assert (s.last_seen_ms, s.episode_started_ms, s.returns) == (T0, T0, ())


def test_settles_to_untriaged_without_a_model() -> None:
    assert settle_without_model(new).status == Status.UNTRIAGED


@pytest.mark.parametrize("status", [Status.OPEN, Status.WORSE, Status.RESOLVED, Status.UNTRIAGED])
def test_settle_leaves_other_statuses_alone(status: Status) -> None:
    s = state(status)
    assert settle_without_model(s) == s


def test_settle_turns_a_return_into_untriaged() -> None:
    assert settle_without_model(state(Status.RETURNED)).status == Status.UNTRIAGED


@pytest.mark.parametrize(
    "status", [Status.NEW, Status.RETURNED, Status.WORSE, Status.UNTRIAGED, Status.OPEN]
)
def test_settle_after_triage_opens_pending_states(status: Status) -> None:
    s = state(status, escalated_ms=T0 - H)
    assert settle_after_triage(s) == replace(s, status=Status.OPEN)


def test_settle_after_triage_leaves_a_resolved_issue_resolved() -> None:
    assert settle_after_triage(resolved) == resolved


def test_repeats_do_not_change_status() -> None:
    # The "never twice" rule: no transition on plain repeats.
    s, t = observe(untriaged, now_ms=T0 + H, occurrences=3, last_hour_count=3, policy=P)
    assert t == [] and s.count == 7
    assert (s.status, s.last_seen_ms, s.first_seen_ms) == (
        Status.UNTRIAGED,
        T0 + H,
        untriaged.first_seen_ms,
    )


def test_escalates_at_the_multiple_with_the_minimum_count() -> None:
    st = replace(open_, baseline_per_hour=4.0)
    assert observe(st, now_ms=T0 + H, occurrences=19, last_hour_count=19, policy=P)[1] == []
    s, t = observe(st, now_ms=T0 + H, occurrences=20, last_hour_count=20, policy=P)
    assert t == [Transition.ESCALATED]
    assert (s.status, s.escalated_ms, s.count) == (Status.WORSE, T0 + H, 24)


def test_the_hour_count_decides_not_the_run_count() -> None:
    st = replace(open_, baseline_per_hour=4.0)
    assert observe(st, now_ms=T0 + H, occurrences=2, last_hour_count=20, policy=P)[1] == [
        Transition.ESCALATED
    ]
    assert observe(st, now_ms=T0 + H, occurrences=30, last_hour_count=19, policy=P)[1] == []


@pytest.mark.parametrize("status", [Status.NEW, Status.UNTRIAGED, Status.OPEN, Status.RETURNED])
def test_escalation_applies_from_every_live_status(status: Status) -> None:
    st = state(status, baseline_per_hour=4.0)
    s, t = observe(st, now_ms=T0 + H, occurrences=20, last_hour_count=20, policy=P)
    assert (s.status, t) == (Status.WORSE, [Transition.ESCALATED])


def test_one_becoming_five_is_not_an_escalation() -> None:
    st = replace(open_, baseline_per_hour=1.0)
    assert observe(st, now_ms=T0 + H, occurrences=5, last_hour_count=5, policy=P)[1] == []
    assert observe(st, now_ms=T0 + H, occurrences=10, last_hour_count=10, policy=P)[1] == [
        Transition.ESCALATED
    ]


def test_no_baseline_no_escalation() -> None:
    s, t = observe(open_, now_ms=T0 + H, occurrences=500, last_hour_count=500, policy=P)
    assert (s.status, t) == (Status.OPEN, [])


def test_escalates_once_per_cooldown() -> None:
    st = replace(open_, baseline_per_hour=4.0)
    worse, t = observe(st, now_ms=T0 + H, occurrences=40, last_hour_count=40, policy=P)
    assert t == [Transition.ESCALATED]
    again, t = observe(worse, now_ms=T0 + 2 * H, occurrences=40, last_hour_count=40, policy=P)
    assert (again.status, again.escalated_ms, t) == (Status.WORSE, T0 + H, [])
    last_second = T0 + H + DAY - 1
    assert observe(worse, now_ms=last_second, occurrences=40, last_hour_count=40, policy=P)[1] == []
    later, t = observe(worse, now_ms=T0 + H + DAY, occurrences=40, last_hour_count=40, policy=P)
    assert (later.status, later.escalated_ms, t) == (
        Status.WORSE,
        T0 + H + DAY,
        [Transition.ESCALATED],
    )


def test_log_issue_resolves_after_24_quiet_hours() -> None:
    assert (
        quiet(open_, now_ms=open_.last_seen_ms + 86_399_999, is_observation=False, policy=P)[1]
        == []
    )
    s, t = quiet(open_, now_ms=open_.last_seen_ms + 86_400_000, is_observation=False, policy=P)
    assert s.status == Status.RESOLVED and t == [Transition.RESOLVED]
    assert s.resolved_ms == open_.last_seen_ms + 86_400_000


def test_log_issue_quiet_before_the_limit_is_unchanged() -> None:
    s, t = quiet(open_, now_ms=T0 + H, is_observation=False, policy=P)
    assert (s, t) == (open_, [])


def test_the_resolve_time_follows_the_policy() -> None:
    p = replace(P, resolve_after_ms=H)
    assert quiet(open_, now_ms=T0 + H - 1, is_observation=False, policy=p)[1] == []
    assert quiet(open_, now_ms=T0 + H, is_observation=False, policy=p)[1] == [Transition.RESOLVED]


def test_hourly_digest_issue_waits_three_hours() -> None:
    hours = [i * H for i in range(10)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=DAY) == 3 * H


def test_every_four_hours_waits_twelve() -> None:
    hours = [i * 4 * H for i in range(8)]
    assert quiet_wait_ms(hours, severity="ignore", resolve_after_ms=DAY) == 12 * H


def test_rare_issue_is_capped_at_resolve_after() -> None:
    hours = [i * DAY for i in range(7)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=DAY) == DAY


def test_ceiling_below_three_gaps_wins() -> None:
    # Three gaps of an hourly issue are 3 h, so a 2 h ceiling is what applies.
    hours = [i * H for i in range(6)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=2 * H) == 2 * H


def test_alert_keeps_the_full_wait() -> None:
    hours = [i * H for i in range(10)]
    assert quiet_wait_ms(hours, severity="alert", resolve_after_ms=DAY) == DAY


def test_no_severity_keeps_the_full_wait() -> None:
    hours = [i * H for i in range(10)]
    assert quiet_wait_ms(hours, severity=None, resolve_after_ms=DAY) == DAY


def test_too_few_busy_hours_keeps_the_full_wait() -> None:
    hours = [i * H for i in range(5)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=DAY) == DAY


def test_a_day_and_night_issue_waits_out_its_night() -> None:
    # Hourly from 08:00 to 20:00 for three days: the mean gap alone is under two hours, which
    # would resolve it every night, so the longest gap plus an hour is the wait.
    hours = [(day * 24 + hour) * H for day in range(3) for hour in range(8, 21)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=DAY) == 13 * H


def test_repeated_entries_count_as_one_hour() -> None:
    # Ten entries over five distinct hours is still too little to read a rhythm from.
    hours = [i * H for i in range(5)] * 2
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=DAY) == DAY


def test_exactly_six_busy_hours_are_enough() -> None:
    hours = [i * H for i in range(6)]
    assert quiet_wait_ms(hours, severity="digest", resolve_after_ms=30 * DAY) == 3 * H


def test_one_busy_hour_keeps_the_full_wait() -> None:
    assert quiet_wait_ms([0], severity="digest", resolve_after_ms=DAY) == DAY


def test_quiet_uses_the_wait_given() -> None:
    s = state(Status.OPEN)
    now = s.last_seen_ms + 3 * H
    resolved_s, t = quiet(s, now_ms=now, is_observation=False, policy=P, wait_ms=3 * H)
    assert resolved_s.status == Status.RESOLVED and t == [Transition.RESOLVED]
    assert resolved_s.resolved_ms == now
    assert quiet(s, now_ms=now - 1, is_observation=False, policy=P, wait_ms=3 * H)[1] == []
    assert quiet(s, now_ms=now, is_observation=False, policy=P, wait_ms=None) == (s, [])


def test_quiet_ignores_the_wait_for_observations() -> None:
    first, t = quiet(open_, now_ms=T0 + H, is_observation=True, policy=P, wait_ms=1)
    assert (first.status, first.clear_runs, t) == (Status.OPEN, 1, [])
    second, t = quiet(first, now_ms=T0 + 2 * H, is_observation=True, policy=P, wait_ms=1)
    assert (second.status, t) == (Status.RESOLVED, [Transition.RESOLVED])


def test_observation_resolves_on_second_clear_run() -> None:
    first, t = quiet(open_, now_ms=T0 + H, is_observation=True, policy=P)
    assert (first.status, first.clear_runs, t) == (Status.OPEN, 1, [])
    second, t = quiet(first, now_ms=T0 + 2 * H, is_observation=True, policy=P)
    assert (second.status, t, second.resolved_ms) == (
        Status.RESOLVED,
        [Transition.RESOLVED],
        T0 + 2 * H,
    )


def test_time_alone_never_resolves_an_observation() -> None:
    s, t = quiet(open_, now_ms=T0 + 30 * DAY, is_observation=True, policy=P)
    assert (s.status, s.clear_runs, t) == (Status.OPEN, 1, [])


def test_observation_clear_runs_follow_the_policy() -> None:
    p = replace(P, clear_runs=3)
    s = open_
    for i, expected in enumerate([[], [], [Transition.RESOLVED]], start=1):
        s, t = quiet(s, now_ms=T0 + i * H, is_observation=True, policy=p)
        assert t == expected


def test_a_pass_that_cannot_count_clear_leaves_an_observation_as_it_was() -> None:
    once, _ = quiet(open_, now_ms=T0 + H, is_observation=True, policy=P)
    for state in (open_, once):
        assert quiet(
            state, now_ms=T0 + 2 * H, is_observation=True, policy=P, counts_clear=False
        ) == (state, [])
    # A log issue's wait is time, which such a pass reads as any other.
    later, t = quiet(
        open_, now_ms=T0 + 30 * DAY, is_observation=False, policy=P, counts_clear=False
    )
    assert (later.status, t) == (Status.RESOLVED, [Transition.RESOLVED])


def test_one_occurrence_resets_clear_runs() -> None:
    clear, _ = quiet(open_, now_ms=T0 + H, is_observation=True, policy=P)
    assert clear.clear_runs == 1
    seen, t = observe(clear, now_ms=T0 + 2 * H, occurrences=1, last_hour_count=1, policy=P)
    assert (seen.clear_runs, t) == (0, [])
    again, t = quiet(seen, now_ms=T0 + 3 * H, is_observation=True, policy=P)
    assert (again.status, again.clear_runs, t) == (Status.OPEN, 1, [])


def test_quiet_does_nothing_to_a_resolved_issue() -> None:
    for is_observation in (False, True):
        assert quiet(resolved, now_ms=T0 + 9 * DAY, is_observation=is_observation, policy=P) == (
            resolved,
            [],
        )


def test_returned_starts_a_new_episode() -> None:
    s, t = observe(resolved, now_ms=T0 + DAY, occurrences=2, last_hour_count=2, policy=P)
    assert t == [Transition.RETURNED]
    assert s.status == Status.RETURNED
    assert s.episode_started_ms == T0 + DAY
    assert s.first_seen_ms == resolved.first_seen_ms
    assert s.returns == (T0 + DAY,)
    assert s.count == 6
    assert (s.last_seen_ms, s.resolved_ms, s.escalated_ms, s.clear_runs) == (
        T0 + DAY,
        None,
        None,
        0,
    )
    assert not s.flapping


def test_a_new_episode_can_escalate_inside_the_old_cooldown() -> None:
    st = replace(resolved, baseline_per_hour=4.0, escalated_ms=T0 - 2 * H)
    s, _ = observe(st, now_ms=T0 + H, occurrences=1, last_hour_count=1, policy=P)
    assert s.escalated_ms is None
    assert observe(s, now_ms=T0 + 2 * H, occurrences=20, last_hour_count=20, policy=P)[1] == [
        Transition.ESCALATED
    ]


def test_a_return_does_not_also_escalate() -> None:
    st = replace(resolved, baseline_per_hour=1.0)
    s, t = observe(st, now_ms=T0 + DAY, occurrences=50, last_hour_count=50, policy=P)
    assert (s.status, t) == (Status.RETURNED, [Transition.RETURNED])
    s, t = observe(s, now_ms=T0 + DAY + H, occurrences=50, last_hour_count=50, policy=P)
    assert (s.status, t) == (Status.WORSE, [Transition.ESCALATED])


def returning(s: IssueState, now_ms: int) -> tuple[IssueState, list[Transition]]:
    return observe(s, now_ms=now_ms, occurrences=1, last_hour_count=1, policy=P)


def resolve(s: IssueState, now_ms: int) -> IssueState:
    return quiet(s, now_ms=now_ms, is_observation=True, policy=replace(P, clear_runs=1))[0]


def test_third_return_in_a_week_is_flapping_once() -> None:
    s = resolved
    now = T0
    emitted: list[list[Transition]] = []
    for _ in range(4):
        now += DAY
        s, t = returning(s, now)
        emitted.append(t)
        s = resolve(s, now + H)
        now += H
    assert emitted == [
        [Transition.RETURNED],
        [Transition.RETURNED],
        [Transition.RETURNED, Transition.FLAPPING],
        [Transition.RETURNED],
    ]
    assert s.flapping and len(s.returns) == 4


def test_flapping_is_kept_while_the_window_still_holds_enough_returns() -> None:
    s = state(Status.RESOLVED, returns=(T0 - 2 * DAY, T0 - DAY), flapping=True)
    s, t = returning(s, T0 + DAY)
    assert (s.flapping, t) == (True, [Transition.RETURNED])


def test_old_returns_fall_out_of_the_window() -> None:
    s = state(Status.RESOLVED, returns=(T0 - 9 * DAY, T0 - 8 * DAY, T0 - DAY))
    s, t = returning(s, T0)
    assert s.returns == (T0 - DAY, T0)
    assert (s.flapping, t) == (False, [Transition.RETURNED])


def test_a_return_exactly_one_window_old_is_dropped() -> None:
    s = state(Status.RESOLVED, returns=(T0 - 7 * DAY, T0 - 7 * DAY + 1))
    s, _ = returning(s, T0)
    assert s.returns == (T0 - 7 * DAY + 1, T0)


def test_flapping_clears_when_returns_age_out() -> None:
    s = state(
        Status.RESOLVED,
        returns=(T0 - 6 * DAY, T0 - 5 * DAY, T0 - 4 * DAY),
        flapping=True,
    )
    s, t = returning(s, T0 + 2 * DAY)
    assert s.returns == (T0 - 4 * DAY, T0 + 2 * DAY)
    assert (s.flapping, t) == (False, [Transition.RETURNED])
    s = resolve(s, T0 + 2 * DAY + H)
    s, t = returning(s, T0 + 3 * DAY)
    assert (s.flapping, t) == (False, [Transition.RETURNED])
    s = resolve(s, T0 + 3 * DAY + H)
    s, t = returning(s, T0 + 3 * DAY + 2 * H)
    assert s.returns == (T0 + 2 * DAY, T0 + 3 * DAY, T0 + 3 * DAY + 2 * H)
    assert (s.flapping, t) == (True, [Transition.RETURNED, Transition.FLAPPING])


def test_flapping_follows_the_policy() -> None:
    p = replace(P, flapping_returns=2, flapping_window_ms=2 * DAY)
    s = state(Status.RESOLVED, returns=(T0 - DAY,))
    s, t = observe(s, now_ms=T0, occurrences=1, last_hour_count=1, policy=p)
    assert t == [Transition.RETURNED, Transition.FLAPPING]


@pytest.mark.parametrize(
    "counts,expected", [([], None), ([5, 5], None), ([2, 4, 9], 4.0), ([0, 0, 3, 3, 0, 7], 3.0)]
)
def test_baseline(counts: list[int], expected: float | None) -> None:
    assert baseline(counts) == expected


def test_baseline_of_an_even_count_is_the_mean_of_the_middle_two() -> None:
    assert baseline([1, 2, 6, 9]) == 4.0


def test_baseline_ignores_zero_hours_when_counting() -> None:
    assert baseline([0, 0, 0, 4, 4]) is None


def test_baseline_is_a_float() -> None:
    assert isinstance(baseline([2, 4, 9]), float)


def test_observe_rejects_time_going_backwards() -> None:
    with pytest.raises(ValueError, match="last_seen_ms"):
        observe(open_, now_ms=T0 - 1, occurrences=1, last_hour_count=1, policy=P)


def test_quiet_rejects_time_going_backwards() -> None:
    with pytest.raises(ValueError, match="last_seen_ms"):
        quiet(open_, now_ms=T0 - 1, is_observation=False, policy=P)


@pytest.mark.parametrize("now_ms", [T0, T0 + 1])
def test_observe_accepts_the_same_instant(now_ms: int) -> None:
    assert observe(open_, now_ms=now_ms, occurrences=1, last_hour_count=1, policy=P)[0].count == 5


@pytest.mark.parametrize("last_hour_count", [-1, -50])
def test_observe_rejects_a_negative_hour_count(last_hour_count: int) -> None:
    with pytest.raises(ValueError, match="last_hour_count"):
        observe(open_, now_ms=T0, occurrences=1, last_hour_count=last_hour_count, policy=P)


def test_observe_accepts_an_hour_count_of_zero() -> None:
    assert observe(open_, now_ms=T0, occurrences=1, last_hour_count=0, policy=P)[1] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"escalation_multiple": 0.0},
        {"escalation_multiple": -1.0},
        {"escalation_min_count": 0},
        {"resolve_after_ms": 0},
        {"escalation_cooldown_ms": 0},
        {"escalation_cooldown_ms": -1},
        {"flapping_returns": 1},
        {"flapping_returns": 0},
        {"flapping_window_ms": 0},
        {"clear_runs": 0},
        {"clear_runs": -1},
        {"escalation_multiple": float("nan")},
        {"escalation_multiple": float("inf")},
        {"resolve_after_ms": float("inf")},
        {"flapping_window_ms": float("nan")},
    ],
)
def test_policy_rejects_values_that_break_the_rules(changes: dict[str, Any]) -> None:
    (name,) = changes
    with pytest.raises(ValueError, match=name):
        Policy(**changes)


def test_policy_accepts_the_smallest_valid_values() -> None:
    Policy(
        escalation_multiple=0.1,
        escalation_min_count=1,
        resolve_after_ms=1,
        escalation_cooldown_ms=1,
        flapping_returns=2,
        flapping_window_ms=1,
        clear_runs=1,
    )


@pytest.mark.parametrize("status", [Status.RETURNED, Status.OPEN, Status.WORSE])
def test_a_plain_repeat_keeps_flapping(status: Status) -> None:
    s = state(status, flapping=True, returns=(T0 - DAY, T0 - H, T0))
    repeated, t = observe(s, now_ms=T0 + H, occurrences=1, last_hour_count=1, policy=P)
    assert (repeated.flapping, repeated.returns, t) == (True, s.returns, [])


def test_observe_refuses_fewer_than_no_occurrences() -> None:
    with pytest.raises(ValueError, match="occurrences"):
        observe(open_, now_ms=T0, occurrences=-1, last_hour_count=1, policy=P)


def test_a_new_issue_needs_an_occurrence() -> None:
    with pytest.raises(ValueError, match="occurrences"):
        observe(None, now_ms=T0, occurrences=0, last_hour_count=0, policy=P)


def test_a_sighting_that_begins_nothing_new_is_seen_without_counting() -> None:
    # An observation still in the episode it was in last pass.
    seen, t = observe(open_, now_ms=T0 + H, occurrences=0, last_hour_count=0, policy=P)
    assert (seen.count, seen.last_seen_ms, t) == (open_.count, T0 + H, [])


# Random sequences against a policy with short times, so that resolving, returning, flapping and
# escalating all happen within a few dozen steps. Seeded, so a failure replays.
SHORT = Policy(
    escalation_multiple=3.0,
    escalation_min_count=5,
    resolve_after_ms=2 * H,
    escalation_cooldown_ms=3 * H,
    flapping_returns=3,
    flapping_window_ms=12 * H,
    clear_runs=2,
)


LIVE_NEW = (Status.NEW, Status.UNTRIAGED, Status.RETURNED)
BASELINES = (None, 0.25, 1.0, 1.0, 2.5, 6.0)


def run_sequence(seed: int, *, is_observation: bool) -> set[Transition]:
    rng = random.Random(seed)  # noqa: S311  (a replayable sequence, not a secret)
    now = T0
    current: IssueState | None = None
    reached: set[Transition] = set()
    for step in range(200):
        where = (seed, step)
        now += rng.choice([0, H // 4, H, 2 * H, 5 * H])
        before = current
        operation = rng.choice(
            ["observe", "observe", "quiet", "quiet", "quiet", "settle", "settle", "open"]
        )
        transitions: list[Transition] = []
        hour_count = 0
        if operation == "observe" or current is None:
            operation = "observe"
            occurrences = rng.randint(1, 8)
            hour_count = occurrences * rng.randint(1, 4)
            # The caller keeps the baseline; vary it, so that escalation is reached at different
            # counts and an issue with no baseline yet is tried as well.
            if before is not None:
                before = replace(before, baseline_per_hour=rng.choice(BASELINES))
            current, transitions = observe(
                before,
                now_ms=now,
                occurrences=occurrences,
                last_hour_count=hour_count,
                policy=SHORT,
            )
        elif operation == "quiet":
            current, transitions = quiet(
                current, now_ms=now, is_observation=is_observation, policy=SHORT
            )
        elif operation == "open":
            # What triage will do in a later milestone, so that sequences also hold open issues.
            current = (
                replace(current, status=Status.OPEN) if current.status in LIVE_NEW else current
            )
        else:
            current = settle_without_model(current)
        reached.update(transitions)

        assert transitions.count(Transition.CREATED) == (1 if before is None else 0), where
        assert len(transitions) == len(set(transitions)), where
        assert current.first_seen_ms <= current.episode_started_ms <= current.last_seen_ms, where
        # Returns are pruned when one is added, so they are measured from the latest.
        assert all(current.returns[-1] - r < SHORT.flapping_window_ms for r in current.returns), (
            where
        )
        assert all(r <= now for r in current.returns), where
        assert list(current.returns) == sorted(current.returns), where

        if before is None:
            continue
        assert current.count >= before.count, where
        assert current.first_seen_ms == before.first_seen_ms, where
        assert current.last_seen_ms >= before.last_seen_ms, where
        if before.status == Status.RESOLVED and operation != "observe":
            assert (current, transitions) == (before, []), where
        if before.status == Status.RESOLVED and current.status != Status.RESOLVED:
            assert operation == "observe", where
            assert current.status == Status.RETURNED, where
            assert transitions[0] == Transition.RETURNED, where
        if current.status == Status.RESOLVED and before.status != Status.RESOLVED:
            assert operation == "quiet", where
            assert transitions == [Transition.RESOLVED] and current.resolved_ms == now, where
        if operation == "observe":
            assert current.clear_runs == 0 and current.last_seen_ms == now, where
        if Transition.RETURNED not in transitions:
            assert current.flapping == before.flapping, where
            assert current.returns == before.returns, where
        if Transition.FLAPPING in transitions:
            assert current.flapping and not before.flapping, where
        # A status is only ever left or entered through the transition that names it.
        if current.status == Status.WORSE and before.status != Status.WORSE:
            assert Transition.ESCALATED in transitions, where
        if Transition.ESCALATED in transitions:
            assert operation == "observe" and before.status != Status.RESOLVED, where
            assert Transition.RETURNED not in transitions, where
            assert current.status == Status.WORSE and current.escalated_ms == now, where
            assert before.baseline_per_hour is not None, where
            assert hour_count >= max(
                SHORT.escalation_min_count, SHORT.escalation_multiple * before.baseline_per_hour
            ), where
            assert (
                before.escalated_ms is None
                or now - before.escalated_ms >= SHORT.escalation_cooldown_ms
            ), where
        if (
            operation == "observe"
            and before.status != Status.RESOLVED
            and before.baseline_per_hour is not None
            and hour_count
            >= max(SHORT.escalation_min_count, SHORT.escalation_multiple * before.baseline_per_hour)
            and (
                before.escalated_ms is None
                or now - before.escalated_ms >= SHORT.escalation_cooldown_ms
            )
        ):
            # The converse: a count at the threshold, outside the cool-down, always escalates.
            assert transitions == [Transition.ESCALATED], where
        if Transition.RETURNED in transitions:
            assert before.status == Status.RESOLVED and operation == "observe", where
            assert (current.resolved_ms, current.escalated_ms) == (None, None), where
        if Transition.RESOLVED in transitions:
            assert before.status != Status.RESOLVED, where
            if is_observation:
                assert before.clear_runs + 1 >= SHORT.clear_runs, where
            else:
                assert now - before.last_seen_ms >= SHORT.resolve_after_ms, where
        elif operation == "quiet" and before.status != Status.RESOLVED:
            # Not resolving is as much a rule as resolving.
            if is_observation:
                assert current.clear_runs == before.clear_runs + 1, where
            else:
                assert now - before.last_seen_ms < SHORT.resolve_after_ms, where
        if operation == "settle":
            moved = before.status in (Status.NEW, Status.RETURNED)
            assert current == replace(
                before, status=Status.UNTRIAGED if moved else before.status
            ), where
        if Transition.RETURNED in transitions:
            assert current.returns[-1] == now and current.episode_started_ms == now, where
            assert all(now - r < SHORT.flapping_window_ms for r in current.returns), where
            assert current.flapping == (len(current.returns) >= SHORT.flapping_returns), where
    return reached


@pytest.mark.parametrize("is_observation", [False, True])
def test_random_sequences_keep_the_invariants(is_observation: bool) -> None:
    reached: set[Transition] = set()
    for seed in range(60):
        reached |= run_sequence(seed, is_observation=is_observation)
    # A property test that never reaches a transition proves nothing about it.
    assert reached == set(Transition)


@pytest.mark.parametrize("status", [s for s in Status if s is not Status.RESOLVED])
def test_resolve_by_owner(status: Status) -> None:
    before = state(status, clear_runs=1)
    after, transitions = resolve_by_owner(before, now_ms=T0 + H)
    assert transitions == [Transition.RESOLVED]
    assert after == replace(before, status=Status.RESOLVED, resolved_ms=T0 + H, clear_runs=0)
    # A later occurrence starts a new episode, as after any resolution.
    returned, seen = observe(after, now_ms=T0 + 2 * H, occurrences=1, last_hour_count=1, policy=P)
    assert (returned.status, seen) == (Status.RETURNED, [Transition.RETURNED])


def test_resolve_by_owner_leaves_a_resolved_issue_alone() -> None:
    assert resolve_by_owner(resolved, now_ms=T0 + H) == (resolved, [])


@pytest.mark.parametrize("before", [s for s in Status if s is not Status.RESOLVED])
def test_reopen_by_owner_puts_back_the_status_it_had(before: Status) -> None:
    opened = state(before)
    done, _ = resolve_by_owner(opened, now_ms=T0 + H)
    assert reopen_by_owner(done, before) == replace(opened, clear_runs=0)


def test_reopen_by_owner_leaves_an_issue_not_resolved_alone() -> None:
    opened = state(Status.OPEN)
    assert reopen_by_owner(opened, Status.WORSE) == opened


# --- onset ------------------------------------------------------------------------------------

MIN = 60_000


def test_a_new_issue_begins_at_the_first_line_of_its_batch() -> None:
    s, _ = observe(
        None, now_ms=T0, occurrences=1, last_hour_count=1, policy=P, first_line_ms=T0 - 4 * MIN
    )
    assert s.onset_ms == T0 - 4 * MIN


def test_an_onset_is_never_later_than_its_pass() -> None:
    s, _ = observe(
        None, now_ms=T0, occurrences=1, last_hour_count=1, policy=P, first_line_ms=T0 + H
    )
    assert s.onset_ms == T0


def test_without_a_line_an_issue_begins_at_its_pass() -> None:
    s, _ = observe(None, now_ms=T0, occurrences=1, last_hour_count=1, policy=P)
    assert s.onset_ms == T0


def test_a_returned_issue_begins_again() -> None:
    before = replace(resolved, onset_ms=T0 - 10 * DAY)
    s, _ = observe(
        before,
        now_ms=T0 + H,
        occurrences=1,
        last_hour_count=1,
        policy=P,
        first_line_ms=T0 + 50 * MIN,
    )
    assert s.onset_ms == T0 + 50 * MIN


def test_a_flapping_issue_does_not_begin_again_by_returning() -> None:
    before = replace(
        resolved, onset_ms=T0 - 10 * DAY, flapping=True, returns=(T0 - 2 * DAY, T0 - DAY)
    )
    s, _ = observe(before, now_ms=T0 + H, occurrences=1, last_hour_count=1, policy=P)
    assert s.onset_ms == T0 - 10 * DAY


def test_an_issue_that_gets_worse_begins_again() -> None:
    before = replace(open_, baseline_per_hour=2.0, onset_ms=T0 - 10 * DAY)
    s, t = observe(
        before, now_ms=T0 + H, occurrences=50, last_hour_count=50, policy=P, first_line_ms=T0 + H
    )
    assert t == [Transition.ESCALATED] and s.onset_ms == T0 + H


def test_an_issue_seen_again_after_two_hours_begins_again() -> None:
    before = replace(open_, onset_ms=T0 - 10 * DAY)
    s, t = observe(
        before,
        now_ms=T0 + 3 * H,
        occurrences=1,
        last_hour_count=1,
        policy=P,
        first_line_ms=T0 + 2 * H,
    )
    assert t == [] and s.onset_ms == T0 + 2 * H


def test_an_issue_seen_again_sooner_keeps_its_onset() -> None:
    before = replace(open_, onset_ms=T0 - 10 * DAY)
    s, _ = observe(
        before,
        now_ms=T0 + 2 * H,
        occurrences=1,
        last_hour_count=1,
        policy=P,
        first_line_ms=T0 + 90 * MIN,
    )
    assert s.onset_ms == T0 - 10 * DAY


def test_a_stored_state_without_an_onset_reads_as_its_latest_beginning() -> None:
    assert open_.began_ms == T0 - 10 * DAY
    assert replace(open_, escalated_ms=T0 - DAY).began_ms == T0 - DAY
    assert replace(open_, onset_ms=T0 - 2 * DAY, escalated_ms=T0 - DAY).began_ms == T0 - 2 * DAY
