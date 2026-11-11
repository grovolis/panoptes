import pytest

from panoptes.auth.throttle import (
    Failures,
    GlobalLimit,
    KnownAddresses,
    after_failure,
    locked_for_ms,
)

T = 1_800_000_000_000
DAY_MS = 86_400_000


def failed(count: int, at_ms: int = T) -> Failures | None:
    state: Failures | None = None
    for _ in range(count):
        state = after_failure(state, at_ms)
    return state


@pytest.mark.parametrize(
    ("count", "locked_s"),
    [(1, 0), (5, 0), (6, 60), (7, 120), (8, 240), (12, 3600), (40, 3600)],
)
def test_lockout_escalates_and_caps(count: int, locked_s: int) -> None:
    assert locked_for_ms(failed(count), T) == locked_s * 1000


def test_no_failures_is_no_lock() -> None:
    assert locked_for_ms(None, T) == 0


def test_failures_are_counted_and_stamped() -> None:
    state = failed(3)
    assert state is not None
    assert (state.count, state.last_failure_ms, state.locked_until_ms) == (3, T, 0)


def test_failures_are_forgotten_a_day_after_the_last() -> None:
    state = failed(8)
    assert state is not None
    later = after_failure(state, state.last_failure_ms + DAY_MS)
    assert later.count == 1
    assert locked_for_ms(later, later.last_failure_ms) == 0
    kept = after_failure(state, state.last_failure_ms + DAY_MS - 1)
    assert kept.count == 9


def test_lock_runs_out() -> None:
    state = failed(6)
    assert state is not None
    assert locked_for_ms(state, state.locked_until_ms - 1) == 1
    assert locked_for_ms(state, state.locked_until_ms) == 0
    assert locked_for_ms(state, state.locked_until_ms + 5) == 0


def test_global_limit_blocks_after_30_in_a_minute_then_lifts() -> None:
    limit = GlobalLimit()
    for i in range(30):
        limit.record_failure(T + i)
    assert limit.blocked_for_ms(T + 30) == 0
    limit.record_failure(T + 30)
    assert limit.blocked_for_ms(T + 31) > 0
    assert limit.blocked_for_ms(T + 59_999) == 1
    assert limit.blocked_for_ms(T + 60_000) == 0


def test_global_limit_forgets_slow_failures() -> None:
    limit = GlobalLimit(limit=3, window_ms=1000)
    for i in range(20):
        limit.record_failure(T + i * 400)
    assert limit.blocked_for_ms(T + 20 * 400) == 0


def test_global_limit_remembers_only_the_newest_failures() -> None:
    limit = GlobalLimit(limit=2, window_ms=1000)
    for i in range(10_000):
        limit.record_failure(T + i // 100)
    assert limit.blocked_for_ms(T + 100) > 0
    assert len(limit._failures) == 3


def test_known_addresses_are_remembered_for_30_days() -> None:
    known = KnownAddresses()
    assert not known.knows("192.0.2.1", 0)
    known.remember("192.0.2.1", 1_000)
    assert known.knows("192.0.2.1", 1_000 + 30 * 86_400_000 - 1)
    assert not known.knows("192.0.2.1", 1_000 + 30 * 86_400_000)


def test_known_addresses_keep_the_most_recent_100() -> None:
    known = KnownAddresses()
    for index in range(101):
        known.remember(f"address {index}", index)
    assert not known.knows("address 0", 200) and known.knows("address 1", 200)
    # Signing in again makes an address the newest, so it outlasts the others.
    known.remember("address 1", 300)
    known.remember("address 101", 301)
    assert known.knows("address 1", 400) and not known.knows("address 2", 400)


def test_global_limit_counts_attempts_still_being_checked() -> None:
    limit = GlobalLimit(limit=3, window_ms=1000)
    limit.record_failure(T)
    assert limit.reserve(T) == 0 and limit.reserve(T) == 0 and limit.reserve(T) == 0
    # One failure and three attempts under way: a fourth could make five.
    assert limit.reserve(T) > 0
    limit.release()
    assert limit.reserve(T) == 0


def test_global_limit_reservations_turn_into_failures_or_go() -> None:
    limit = GlobalLimit(limit=2, window_ms=1000)
    for _ in range(3):
        assert limit.reserve(T) == 0
    for _ in range(3):
        limit.release(failed_at=T)
    assert limit.reserve(T + 1) == 999
    assert limit.reserve(T + 1000) == 0


def test_global_limit_counts_a_failure_in_place_of_its_reservation() -> None:
    limit = GlobalLimit(limit=1, window_ms=1000)
    assert limit.reserve(T) == 0
    limit.release(failed_at=T)
    assert limit.reserve(T) == 0
    # Two failures recorded, or one and an attempt under way: either is past a limit of one.
    assert limit.reserve(T) > 0
    limit.release()
    limit.record_failure(T)
    assert limit.reserve(T + 1) == 999
