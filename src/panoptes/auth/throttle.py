import ipaddress
from collections import OrderedDict, deque
from dataclasses import dataclass

FREE_FAILURES = 5
BASE_LOCK_MS = 60_000
MAX_LOCK_MS = 3_600_000
FORGET_AFTER_MS = 86_400_000


def lockout_key(address: str) -> str:
    """What a client's failures are counted under: its IPv4 address, or its IPv6 /64 network.

    A single IPv6 client can use any address in its /64, so counting each address separately would
    give it as many free guesses as it likes. An IPv4-mapped address is the IPv4 client it is.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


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
        # Attempts let through and still being checked, each of which may yet be a failure.
        self._pending = 0

    def record_failure(self, now_ms: int) -> None:
        self._failures.append(now_ms)

    def reserve(self, now_ms: int) -> int:
        """Let one more attempt through and return 0, or return how long until one could be.

        An attempt counts from here until release(), so that attempts checked side by side
        cannot together go past the limit. It is decided without waiting, so no lock is needed.
        """
        recent = [failed for failed in self._failures if failed + self._window_ms > now_ms]
        excess = len(recent) + self._pending - self._limit
        if excess <= 0:
            self._pending += 1
            return 0
        if excess <= len(recent):
            return recent[excess - 1] + self._window_ms - now_ms
        # Over only with the attempts under way, which end within a second or so.
        return 1_000

    def release(self, *, failed_at: int | None = None) -> None:
        # A failure takes its reservation's place in one step, never counted twice in between.
        self._pending -= 1
        if failed_at is not None:
            self._failures.append(failed_at)


CONFIRM_TRIES = 5


class SessionFailures:
    """Failed confirmations by session, in memory, so that a session whose requests name many
    addresses (a proxy writes the client's) still gets few guesses at a code."""

    def __init__(self, *, tries: int = CONFIRM_TRIES, most: int = 1_000) -> None:
        self._tries = tries
        self._most = most
        self._failures: dict[str, int] = {}

    def failed(self, session_id: str) -> bool:
        """Count one failure, and say whether the session has now used up its tries."""
        count = self._failures.pop(session_id, 0) + 1
        if count >= self._tries:
            return True
        # Newest last, so that the oldest go first when there are too many to keep.
        self._failures[session_id] = count
        while len(self._failures) > self._most:
            del self._failures[next(iter(self._failures))]
        return False

    def forget(self, session_id: str) -> None:
        self._failures.pop(session_id, None)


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
