"""When several hosts are lost at once, what they share is what to look at: the rule that tells a
shared drop of the network from hosts that failed each for itself, and Panoptes's own words for
it. No database and no clock, and no model takes part."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo

_MINUTE_MS = 60_000
# Hosts are lost some time after they were last read well, and what that sets off is logged from
# then on, well before the pass that finds them gone. After a gap in the passes it reaches no
# further.
MAX_EARLY_MS = 30 * _MINUTE_MS
# How far it reaches when that last read is not known any more, since the hosts were read again.
EARLY_MS = _MINUTE_MS
# How long after the last host is back what the drop set off may still begin or stop.
SETTLE_MS = 5 * _MINUTE_MS
# Things take a moment to connect again, so only what is logged later than this is still going.
STOPPED_MS = 2 * _MINUTE_MS
# With hosts that never came back, what was logged this lately is still going.
LATELY_MS = 15 * _MINUTE_MS
# A drop holds alerts back, and takes issues in, no longer than this, whatever happens.
HOLD_MS = 60 * _MINUTE_MS
# A drop is looked for this far back, so that a pass cut short leaves it to the next.
LOOKBACK_MS = 10 * _MINUTE_MS

MIN_HOSTS = 2
_NUMBERS = ("Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine")


def shared(lost: Collection[int], depends: Collection[tuple[int, int]]) -> bool:
    """Whether hosts lost in one pass are told as a drop of what they share. `depends` are pairs
    of (dependent, depended on): when all the others depend on one of them, that host is what to
    look at, and their story says so."""
    hosts = set(lost)
    if len(hosts) < MIN_HOSTS:
        return False
    return not any(all((other, host) in depends for other in hosts - {host}) for host in hosts)


def since(start_ms: int, last_ok_ms: int) -> int:
    """From when what the drop set off can begin: the last good read of the hosts it lost."""
    if last_ok_ms >= start_ms:
        return start_ms - EARLY_MS
    return max(last_ok_ms, start_ms - MAX_EARLY_MS)


def until(start_ms: int, end_ms: int | None) -> int:
    """When the drop settles: a while after its last host was back, and never past the hold."""
    limit = start_ms + HOLD_MS
    return limit if end_ms is None else min(end_ms + SETTLE_MS, limit)


@dataclass(frozen=True)
class DropHost:
    id: int
    name: str
    # None while it is still away.
    back_ms: int | None
    restarted: bool


def drop_title(hosts: int, start_ms: int, zone: tzinfo) -> str:
    many = _NUMBERS[hosts - MIN_HOSTS] if hosts - MIN_HOSTS < len(_NUMBERS) else str(hosts)
    at = datetime.fromtimestamp(start_ms / 1000, zone).strftime("%H:%M")
    return f"{many} hosts dropped off the network at {at}"


def _listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _minutes(ms: int) -> str:
    count = max(1, -(-ms // _MINUTE_MS))
    return f"{count} minute{'' if count == 1 else 's'}"


def drop_words(hub: str | None, hosts: Sequence[DropHost], start_ms: int) -> list[str]:
    """What was seen and where to look, a sentence each. The cause is never claimed: from the hub
    its own connection failing looks the same as the hosts'."""
    who = hub or "Panoptes"
    said = [f"{who} lost sight of {_listed([h.name for h in hosts])} at once."]
    back: dict[str, list[str]] = {}
    for host in sorted((h for h in hosts if h.back_ms is not None), key=lambda h: h.back_ms or 0):
        back.setdefault(_minutes((host.back_ms or 0) - start_ms), []).append(host.name)
    if back:
        parts = [
            f"{_listed(names)} {'was' if len(names) == 1 else 'were'} back within {took}"
            for took, names in back.items()
        ]
        said.append(f"{_listed(parts)}.")
    away = [h.name for h in hosts if h.back_ms is None]
    if away:
        said.append(f"{_listed(away)} {'is' if len(away) == 1 else 'are'} still away.")
    again = [h.name for h in hosts if h.restarted]
    if again:
        said.append(f"{_listed(again)} came back restarted, which points at the power.")
    said.append(
        "Look first at what they share, such as a switch, a router or the machine they run on, "
        f"or at {who}'s own connection."
    )
    return said
