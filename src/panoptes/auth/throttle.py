from collections import OrderedDict, deque
from dataclasses import dataclass

FREE_FAILURES = 5
BASE_LOCK_MS = 60_000
MAX_LOCK_MS = 3_600_000
FORGET_AFTER_MS = 86_400_000


@dataclass(frozen=True)
class Failures:
    count: int
    last_failure_ms: int
    locked_until_ms: int


def _lock_ms(count: int) -> int:
    if count <= FREE_FAILURES:
        return 0
    # Past the cap the exponent is irrelevant, and a huge one would only build a huge integer.
    doublings = min(count - FREE_FAILURES - 1, 16)
    return min(BASE_LOCK_MS * (1 << doublings), MAX_LOCK_MS)


def after_failure(previous: Failures | None, now_ms: int) -> Failures:
    forgotten = previous is None or now_ms - previous.last_failure_ms >= FORGET_AFTER_MS
    count = 1 if previous is None or forgotten else previous.count + 1
    lock = _lock_ms(count)
    return Failures(
        count=count,
        last_failure_ms=now_ms,
        locked_until_ms=now_ms + lock if lock else 0,
    )


def locked_for_ms(state: Failures | None, now_ms: int) -> int:
    if state is None:
        return 0
    return max(0, state.locked_until_ms - now_ms)


class GlobalLimit:
    """Failures from all addresses together, in memory, for an attacker who has many."""

    def __init__(self, *, limit: int = 30, window_ms: int = 60_000) -> None:
        self._limit = limit
        self._window_ms = window_ms
        # Only the newest limit + 1 failures can matter, whatever the rate.
        self._failures: deque[int] = deque(maxlen=limit + 1)

    def blocked_for_ms(self, now_ms: int) -> int:
        if len(self._failures) <= self._limit:
            return 0
        return max(0, self._failures[0] + self._window_ms - now_ms)

    def record_failure(self, now_ms: int) -> None:
        self._failures.append(now_ms)


KNOWN_FOR_MS = 30 * 86_400_000


class KnownAddresses:
    """Addresses that signed in lately, in memory, which the limit on all addresses spares.

    Without it, an attacker with enough addresses could keep the owner out by failing on purpose.
    """

    def __init__(self, *, limit: int = 100, known_for_ms: int = KNOWN_FOR_MS) -> None:
        self._limit = limit
        self._known_for_ms = known_for_ms
        self._last_success: OrderedDict[str, int] = OrderedDict()

    def remember(self, address: str, now_ms: int) -> None:
        self._last_success[address] = now_ms
        self._last_success.move_to_end(address)
        while len(self._last_success) > self._limit:
            self._last_success.popitem(last=False)

    def knows(self, address: str, now_ms: int) -> bool:
        last = self._last_success.get(address)
        return last is not None and now_ms - last < self._known_for_ms
