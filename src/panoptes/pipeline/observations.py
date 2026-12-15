"""Findings from a container's state rather than its logs, and the changes worth recording about it.

Pure functions: the caller passes what it stored last time and gets back what to store now.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from panoptes.sources.base import StreamInfo
from panoptes.store.settings import PipelineSettings

_MINUTE_MS = 60_000
_HOUR_MS = 60 * _MINUTE_MS

# The findings that are each something that happened rather than a state that lasts: each time one
# is raised is one more, however close together, and it has no length.
_EVENTS = ("oom_killed", "automation_error:", "script_error:")

# What an episode of a finding is called, by the start of its key, so that a device is said to go
# offline rather than to "come and go".
_EPISODE_WORDS = (
    ("device_offline:", "Went offline"),
    ("devices_offline:", "Went offline"),
    ("unhealthy", "Became unhealthy"),
    ("unreachable", "Went out of reach"),
    ("restart_loop", "Fell into a restart loop"),
    ("integration:", "Stopped working"),
    ("exited", "Stopped with an error"),
    ("silent", "Fell silent"),
)


def is_event(key: str) -> bool:
    """Whether the finding of this key (without the issue's `obs:`) happens rather than lasts."""
    return key.startswith(_EVENTS)


@dataclass(frozen=True)
class Observation:
    key: str
    title: str
    detail: str
    hard_rule: bool
    # When what it observes began, if before the pass, as a routine's run that overran did.
    began_ms: int | None = None

    @property
    def lasting(self) -> bool:
        return not is_event(self.key)


@dataclass(frozen=True)
class Spell:
    """One episode of a finding: from the pass that first saw it to the last pass that did, which
    is as long as it is known to have lasted. An event's spell begins and ends at once."""

    started_ms: int
    last_seen_ms: int
    open: bool


@dataclass(frozen=True)
class Episodes:
    """A finding's spells in a period: how many began in it, and, of the time within it, the
    longest one's and all of them together."""

    times: int = 0
    longest_ms: int = 0
    held_ms: int = 0
    ongoing: bool = False


def episodes(spells: Iterable[Spell], start_ms: int, end_ms: int) -> Episodes:
    times = longest = held = 0
    ongoing = False
    for spell in spells:
        if spell.started_ms >= end_ms or spell.last_seen_ms < start_ms:
            continue
        if spell.started_ms >= start_ms:
            times += 1
        within = min(spell.last_seen_ms, end_ms) - max(spell.started_ms, start_ms)
        longest = max(longest, within)
        held += within
        ongoing = ongoing or spell.open
    return Episodes(times, longest, held, ongoing)


def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def lasted(ms: int) -> str:
    """A length in words, to the minute and in at most two units."""
    minutes = ms // _MINUTE_MS
    if minutes < 1:
        return "under a minute"
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return _counted(days, "day") + (f" {_counted(hours, 'hour')}" if hours else "")
    if hours:
        return _counted(hours, "hour") + (f" {_counted(minutes, 'minute')}" if minutes else "")
    return _counted(minutes, "minute")


def episode_sentence(key: str, found: Episodes, period: str) -> str | None:
    """How often a finding began in a `period` (words such as "today") and for how long, when it
    began more than once: what tells a finding that keeps coming back from one that stays. Its
    first episode is in the issue's own first seen."""
    if found.times < 2:
        return None
    if is_event(key):
        return f"Happened {found.times} times {period}."
    verb = next((words for start, words in _EPISODE_WORDS if key.startswith(start)), None)
    return (
        f"{verb or 'Came and went'} {found.times} times {period}, the longest for "
        f"{lasted(found.longest_ms)}, {lasted(found.held_ms)} in all."
    )


@dataclass(frozen=True)
class StreamSnapshot:
    restart_count: int
    # (ms, restart count) pairs inside the restart-loop window, oldest first.
    restart_samples: tuple[tuple[int, int], ...]
    unhealthy_since_ms: int | None
    finished_ms: int | None
    container_id: str
    image_id: str
    created_ms: int
    status: str
    # When the stream was first seen, which bounds how old a stop can be and still be news.
    first_seen_ms: int | None = None
    # When the container last started, which a restart of Docker or a reboot moves for all of a
    # host's containers at once.
    started_ms: int | None = None


def docker_observations(
    previous: StreamSnapshot | None, info: StreamInfo, *, now_ms: int, settings: PipelineSettings
) -> tuple[list[Observation], StreamSnapshot]:
    # A recreated container starts again from nothing: its restart count is back at zero and its
    # health has not been judged yet.
    same = previous if previous is not None and previous.container_id == info.container_id else None
    state = info.state
    unhealthy_since = _unhealthy_since(same, info, now_ms)
    samples = _restart_samples(same, info, now_ms, settings)
    finished_ms = state.finished_ms
    if finished_ms is None and previous is not None:
        finished_ms = previous.finished_ms
    first_seen_ms = now_ms if previous is None else previous.first_seen_ms
    image_id = info.image_id
    if info.kind != "container" and not image_id and previous is not None:
        # A version that could not be read this pass is not a new one: the last known stays, so
        # that the next real update is still told from it.
        image_id = previous.image_id
    found = [
        *_unhealthy(unhealthy_since, now_ms, settings),
        *_restart_loop(samples, settings),
        *_oom_killed(previous, info, now_ms, settings),
        *_exited(info, first_seen_ms, settings),
    ]
    snapshot = StreamSnapshot(
        restart_count=state.restart_count,
        restart_samples=samples,
        unhealthy_since_ms=unhealthy_since,
        finished_ms=finished_ms,
        container_id=info.container_id,
        image_id=image_id,
        created_ms=info.created_ms,
        status=state.status,
        first_seen_ms=first_seen_ms,
        started_ms=state.started_ms,
    )
    return found, snapshot


def _unhealthy_since(previous: StreamSnapshot | None, info: StreamInfo, now_ms: int) -> int | None:
    if info.state.health != "unhealthy":
        return None
    if previous is not None and previous.unhealthy_since_ms is not None:
        return previous.unhealthy_since_ms
    return now_ms


def _unhealthy(since_ms: int | None, now_ms: int, settings: PipelineSettings) -> list[Observation]:
    minutes = settings.unhealthy_after_minutes
    if since_ms is None or now_ms - since_ms < minutes * _MINUTE_MS:
        return []
    return [
        Observation(
            "unhealthy",
            "The container is unhealthy",
            f"Its health check has failed for {minutes} minutes or more.",
            hard_rule=True,
        )
    ]


def _restart_samples(
    previous: StreamSnapshot | None, info: StreamInfo, now_ms: int, settings: PipelineSettings
) -> tuple[tuple[int, int], ...]:
    window_start = now_ms - settings.restart_loop_minutes * _MINUTE_MS
    kept = () if previous is None else previous.restart_samples
    return (*(s for s in kept if s[0] > window_start), (now_ms, info.state.restart_count))


def _restart_loop(
    samples: tuple[tuple[int, int], ...], settings: PipelineSettings
) -> list[Observation]:
    rise = samples[-1][1] - min(count for _, count in samples)
    if rise < settings.restart_loop_count:
        return []
    return [
        Observation(
            "restart_loop",
            "The container keeps restarting",
            f"It restarted {rise} times within {settings.restart_loop_minutes} minutes.",
            hard_rule=True,
        )
    ]


def _oom_killed(
    previous: StreamSnapshot | None, info: StreamInfo, now_ms: int, settings: PipelineSettings
) -> list[Observation]:
    state = info.state
    if not state.oom_killed or state.finished_ms is None:
        return []
    # Docker keeps the flag until the next stop, so only a stop not seen before is a new kill.
    seen_ms = None if previous is None else previous.finished_ms
    if seen_ms is not None and state.finished_ms <= seen_ms:
        return []
    # On a first sighting, only a kill as recent as the logs read for it is news.
    if previous is None and now_ms - state.finished_ms > settings.first_read_hours * _HOUR_MS:
        return []
    return [
        Observation(
            "oom_killed",
            "The container ran out of memory",
            "It was stopped for running out of memory.",
            hard_rule=True,
        )
    ]


def _exited(
    info: StreamInfo, first_seen_ms: int | None, settings: PipelineSettings
) -> list[Observation]:
    """A container stopped with an error code. A stop from before the logs first read for the
    stream is not news: a container stopped by hand months ago is not a problem today.

    Docker keeps no record of whether a stop was asked for, so 137 and 143 after `docker stop`
    cannot be told from a crash's here; the bound on age is what keeps old ones out.
    """
    state = info.state
    code = state.exit_code
    if state.status == "running" or code is None or code == 0:
        return []
    if (
        first_seen_ms is not None
        and state.finished_ms is not None
        and state.finished_ms < first_seen_ms - settings.first_read_hours * _HOUR_MS
    ):
        return []
    return [
        Observation(
            "exited",
            "The container stopped with an error",
            f"It exited with code {code}.",
            hard_rule=False,
        )
    ]


def stream_changes(
    previous: StreamSnapshot | None,
    info: StreamInfo,
    *,
    now_ms: int,
    settings: PipelineSettings,
) -> list[tuple[int, str, dict[str, str]]]:
    """What changed about the stream, each as `(at_ms, kind, detail)` at the container's own
    creation time, which is when it changed. A stream that is not a container, such as Home
    Assistant's core or an add-on, changes only by being updated: its `image_id` is its version."""
    detail = {"container_id": info.container_id, "image": info.image}
    # Docker gives 0 for a creation time it cannot read, and a clock can be ahead; either would
    # be told to the model as when the container changed, so the pass's own time stands instead.
    at_ms = info.created_ms if 0 < info.created_ms <= now_ms else now_ms
    if info.kind != "container":
        before = None if previous is None else previous.image_id
        # A version missing on either side is one that could not be read, not a change.
        if not before or not info.image_id or before == info.image_id:
            return []
        return [(at_ms, "updated", {"from": before, "to": info.image_id})]
    if previous is None:
        # A container that was already running when Panoptes first looked did not start then.
        if now_ms - info.created_ms > settings.first_read_hours * _HOUR_MS:
            return []
        return [(at_ms, "created", detail)]
    # A new image always means a new container, so the image change says both.
    if previous.image_id != info.image_id:
        changed = {**detail, "previous_image_id": previous.image_id, "image_id": info.image_id}
        return [(at_ms, "image_changed", changed)]
    if previous.container_id != info.container_id:
        return [(at_ms, "created", detail)]
    return []
