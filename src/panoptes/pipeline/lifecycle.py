"""Move an issue through its lifecycle. Pure functions over an immutable state: the caller reads
the state, applies one of these and stores the result, so every rule here can be tested without a
database or a clock."""

import math
import statistics
from collections.abc import Collection, Sequence
from dataclasses import dataclass, fields, replace
from enum import StrEnum
from itertools import pairwise

from panoptes.pipeline.stories import begins_again


class Status(StrEnum):
    NEW = "new"
    UNTRIAGED = "untriaged"
    OPEN = "open"
    WORSE = "worse"
    RESOLVED = "resolved"
    RETURNED = "returned"


class Transition(StrEnum):
    CREATED = "created"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    RETURNED = "returned"
    FLAPPING = "flapping"


@dataclass(frozen=True)
class Policy:
    escalation_multiple: float = 5.0
    escalation_min_count: int = 10
    resolve_after_ms: int = 86_400_000
    escalation_cooldown_ms: int = 86_400_000
    flapping_returns: int = 3
    flapping_window_ms: int = 7 * 86_400_000
    clear_runs: int = 2

    def __post_init__(self) -> None:
        # Zero or negative values do not mean "off": a clear_runs of 0 would resolve an issue on its
        # first clear run and a flapping_returns of 1 would flag every return. NaN compares false
        # with everything, so it would pass every check below and then never escalate.
        for item in fields(self):
            value = getattr(self, item.name)
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{item.name} must be a finite number, not {value}")
        for name in (
            "escalation_multiple",
            "resolve_after_ms",
            "escalation_cooldown_ms",
            "flapping_window_ms",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be greater than 0, not {getattr(self, name)}")
        if self.escalation_min_count < 1:
            raise ValueError(
                f"escalation_min_count must be at least 1, not {self.escalation_min_count}"
            )
        if self.clear_runs < 1:
            raise ValueError(f"clear_runs must be at least 1, not {self.clear_runs}")
        if self.flapping_returns < 2:
            raise ValueError(f"flapping_returns must be at least 2, not {self.flapping_returns}")


@dataclass(frozen=True)
class IssueState:
    status: Status
    first_seen_ms: int
    last_seen_ms: int
    # The lifetime total, returns included; `episode_started_ms` marks the current episode.
    count: int
    episode_started_ms: int
    resolved_ms: int | None = None
    escalated_ms: int | None = None
    baseline_per_hour: float | None = None
    flapping: bool = False
    # Only the returns still inside the flapping window, oldest first.
    returns: tuple[int, ...] = ()
    clear_runs: int = 0
    # When the issue last began, by the time of a line: created, returned, worse, or seen again
    # after a long quiet. None for a state from before onsets were kept, read as `began_ms` says.
    onset_ms: int | None = None

    @property
    def began_ms(self) -> int:
        if self.onset_ms is not None:
            return self.onset_ms
        return max(self.episode_started_ms, self.escalated_ms or self.episode_started_ms)


# Below three busy hours a median says nothing about what is normal.
_MIN_BASELINE_HOURS = 3

_ESCALATABLE = frozenset({Status.NEW, Status.UNTRIAGED, Status.OPEN, Status.RETURNED, Status.WORSE})

# An issue that keeps coming on a rhythm is over once it has missed this many of its usual gaps.
QUIET_GAPS = 3
MIN_QUIET_MS = 3_600_000
# Fewer busy hours than this say too little about the rhythm to shorten the wait.
MIN_GAP_HOURS = 6
# Only issues nobody is alerted about are given a shorter wait: a row that resolves and returns
# is cheap for them, but an alert should not be declared over because a rhythm was misjudged.
RHYTHM_SEVERITIES = frozenset({"digest", "ignore"})

# A resolved issue is no longer occurring, so a verdict that arrives late leaves it resolved.
AWAITING_VERDICT = frozenset({Status.NEW, Status.UNTRIAGED, Status.RETURNED, Status.WORSE})


def baseline(hourly_counts: Sequence[int]) -> float | None:
    # Hours with no occurrence are left out: an issue seen twice a week would otherwise have a
    # median of zero and every sighting would look like an escalation.
    busy = [c for c in hourly_counts if c > 0]
    if len(busy) < _MIN_BASELINE_HOURS:
        return None
    return float(statistics.median(busy))


def _check_clock(state: IssueState, now_ms: int) -> None:
    if now_ms < state.last_seen_ms:
        raise ValueError(
            f"now_ms {now_ms} is before last_seen_ms {state.last_seen_ms}; the clock went backwards"
        )


def observe(
    state: IssueState | None,
    *,
    now_ms: int,
    occurrences: int,
    last_hour_count: int,
    policy: Policy,
    first_line_ms: int | None = None,
) -> tuple[IssueState, list[Transition]]:
    """`first_line_ms` is the time of the first line of the batch, which is when the issue began
    if it begins now; without one, as for a health check, it begins at the pass. An existing issue
    may be seen with no occurrences: an observation still in the episode it was in is seen, and
    counts nothing more."""
    if occurrences < (1 if state is None else 0):
        raise ValueError(
            f"occurrences must be at least 1 for a new issue, 0 after, not {occurrences}"
        )
    if last_hour_count < 0:
        raise ValueError(f"last_hour_count must not be negative, not {last_hour_count}")
    # A line stamped ahead of the hub's clock begins nothing in the future.
    at_ms = now_ms if first_line_ms is None else min(first_line_ms, now_ms)
    if state is None:
        created = IssueState(
            status=Status.NEW,
            first_seen_ms=now_ms,
            last_seen_ms=now_ms,
            count=occurrences,
            episode_started_ms=now_ms,
            onset_ms=at_ms,
        )
        return created, [Transition.CREATED]
    _check_clock(state, now_ms)

    seen = replace(
        state,
        count=state.count + occurrences,
        last_seen_ms=now_ms,
        clear_runs=0,
        onset_ms=state.began_ms,
    )
    if state.status is Status.RESOLVED:
        return _returned(seen, now_ms, policy, at_ms)
    if state.status in _ESCALATABLE and _escalates(state, now_ms, last_hour_count, policy):
        worse = replace(seen, status=Status.WORSE, escalated_ms=now_ms, onset_ms=at_ms)
        return worse, [Transition.ESCALATED]
    if begins_again(state.last_seen_ms, at_ms, flapping=state.flapping):
        return replace(seen, onset_ms=at_ms), []
    return seen, []


def _returned(
    seen: IssueState, now_ms: int, policy: Policy, at_ms: int
) -> tuple[IssueState, list[Transition]]:
    returns = (
        *(r for r in seen.returns if now_ms - r < policy.flapping_window_ms),
        now_ms,
    )
    flapping = len(returns) >= policy.flapping_returns
    transitions = [Transition.RETURNED]
    if flapping and not seen.flapping:
        transitions.append(Transition.FLAPPING)
    returned = replace(
        seen,
        status=Status.RETURNED,
        episode_started_ms=now_ms,
        # A new episode starts without the last one's resolution or escalation.
        resolved_ms=None,
        escalated_ms=None,
        returns=returns,
        flapping=flapping,
        # A flapping issue would join a story each time it came back.
        onset_ms=seen.began_ms if flapping else at_ms,
    )
    return returned, transitions


def _escalates(state: IssueState, now_ms: int, last_hour_count: int, policy: Policy) -> bool:
    if state.baseline_per_hour is None:
        return False
    if (
        state.escalated_ms is not None
        and now_ms - state.escalated_ms < policy.escalation_cooldown_ms
    ):
        return False
    threshold = max(
        policy.escalation_min_count, policy.escalation_multiple * state.baseline_per_hour
    )
    return last_hour_count >= threshold


def quiet_wait_ms(
    busy_hours: Collection[int], *, severity: str | None, resolve_after_ms: int
) -> int:
    hours = sorted(set(busy_hours))
    if severity not in RHYTHM_SEVERITIES or len(hours) < MIN_GAP_HOURS:
        return resolve_after_ms
    mean_gap = (hours[-1] - hours[0]) / (len(hours) - 1)
    # An issue busy by day and silent by night has a short mean gap, so its longest gap, with an
    # hour over, keeps it from resolving and returning every night.
    longest_gap = max(later - earlier for earlier, later in pairwise(hours))
    # The floor is a guard for a rhythm finer than an hour, which hour starts cannot show today.
    wait = max(QUIET_GAPS * mean_gap, longest_gap + MIN_QUIET_MS, MIN_QUIET_MS)
    return int(min(wait, resolve_after_ms))


def quiet(
    state: IssueState,
    *,
    now_ms: int,
    is_observation: bool,
    policy: Policy,
    wait_ms: int | None = None,
    counts_clear: bool = True,
) -> tuple[IssueState, list[Transition]]:
    """`counts_clear` is false for a pass asked for between the schedule's, which may not count a
    check clear: two of them a minute apart would otherwise end a check's damping, and with it an
    alert held for it, sooner than the schedule would."""
    _check_clock(state, now_ms)
    if state.status is Status.RESOLVED:
        return state, []
    if is_observation and not counts_clear:
        return state, []
    if is_observation:
        # A check that is clear says so every run, so only consecutive clear runs count, never
        # the time since it last failed.
        clear_runs = state.clear_runs + 1
        if clear_runs < policy.clear_runs:
            return replace(state, clear_runs=clear_runs), []
    elif now_ms - state.last_seen_ms < (
        wait_ms if wait_ms is not None else policy.resolve_after_ms
    ):
        return state, []
    resolved = replace(state, status=Status.RESOLVED, resolved_ms=now_ms, clear_runs=0)
    return resolved, [Transition.RESOLVED]


def resolve_by_owner(state: IssueState, *, now_ms: int) -> tuple[IssueState, list[Transition]]:
    # The owner's word is taken whatever the clock says: an issue last seen "later" than now
    # is still one they have dealt with.
    if state.status is Status.RESOLVED:
        return state, []
    resolved = replace(state, status=Status.RESOLVED, resolved_ms=now_ms, clear_runs=0)
    return resolved, [Transition.RESOLVED]


def reopen_by_owner(state: IssueState, before: Status) -> IssueState:
    """Take back the owner's resolution: the status it had before, in the same episode, so that
    reopening is neither a return nor news."""
    if state.status is not Status.RESOLVED:
        return state
    return replace(state, status=before, resolved_ms=None, clear_runs=0)


def settle_without_model(state: IssueState) -> IssueState:
    if state.status in (Status.NEW, Status.RETURNED):
        return replace(state, status=Status.UNTRIAGED)
    return state


def settle_after_triage(state: IssueState) -> IssueState:
    if state.status in AWAITING_VERDICT:
        return replace(state, status=Status.OPEN)
    return state
