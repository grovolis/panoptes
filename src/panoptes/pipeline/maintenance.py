from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

EARLY_MS = 120_000
WINDOW_MS = 900_000
GRACE_MS = 600_000
MAX_WINDOW_MS = 3_600_000
CLUSTER_MIN = 3
CLUSTER_SPREAD_MS = 120_000
FACT_CHARS = 100

HOST_WIDE = frozenset(
    {"docker_upgraded", "host_rebooted", "docker_restarted", "ha_updated", "ha_rebooted"}
)
ONE_CONTAINER = frozenset({"container_restarted", "container_recreated", "container_upgraded"})

Facts = Mapping[str, str]


@dataclass(frozen=True)
class Started:
    stream_id: int
    name: str
    at_ms: int
    by_policy: bool


@dataclass(frozen=True)
class Changed:
    stream_id: int
    name: str
    at_ms: int
    kind: str
    detail: Mapping[str, str]


@dataclass(frozen=True)
class FoundEvent:
    kind: str
    stream_id: int | None
    at_ms: int
    detail: Mapping[str, str]


@dataclass(frozen=True)
class Span:
    id: int | None
    start_ms: int
    end_ms: int
    limit_ms: int


def clean_fact(value: object) -> str | None:
    # Facts come from the watched system, so a control or bidirectional character is dropped
    # rather than kept for a page or a message to trip over.
    if not isinstance(value, str):
        return None
    text = "".join(c for c in value if c.isprintable()).strip()[:FACT_CHARS].strip()
    return text or None


def _changed(before: Facts, after: Facts, key: str) -> tuple[str, str] | None:
    old, new = before.get(key), after.get(key)
    if old is None or new is None or old == new:
        return None
    return old, new


def _cluster(started: Sequence[Started], running: int) -> list[Started]:
    # A daemon restart may or may not raise RestartCount, so a start under a restart policy
    # still counts toward a cluster.
    ordered = sorted(started, key=lambda s: (s.at_ms, s.stream_id))
    best: list[Started] = []
    end = 0
    for first in range(len(ordered)):
        end = max(end, first)
        while (
            end + 1 < len(ordered)
            and ordered[end + 1].at_ms - ordered[first].at_ms <= CLUSTER_SPREAD_MS
        ):
            end += 1
        if end - first + 1 > len(best):
            best = ordered[first : end + 1]
    if len(best) >= CLUSTER_MIN and len(best) * 2 >= running:
        return best
    return []


# What restarted with nothing new to say for it.
RESTARTS = frozenset({"container_restarted", "docker_restarted", "ha_rebooted"})


def came_back_restarted(
    before: Facts | None, after: Facts | None, started: Sequence[Started], running: int
) -> bool:
    """Whether a host lost from sight shows that it started again meanwhile, whatever its
    containers were started by."""
    anew = (
        before is not None
        and after is not None
        and any(_changed(before, after, key) is not None for key in ("boot", "kernel"))
    )
    return anew or bool(_cluster(started, running))


def detect_events(
    *,
    before: Facts | None,
    after: Facts | None,
    started: Sequence[Started],
    changed: Sequence[Changed],
    running: int,
    now_ms: int,
) -> list[FoundEvent]:
    # With no stored facts there is nothing to compare a version with, so only the fact events
    # wait; a start time or a recorded change is guarded by its own first-sighting rule.
    docker = kernel = boot = None
    if before is not None and after is not None:
        docker = _changed(before, after, "docker")
        kernel = _changed(before, after, "kernel")
        boot = _changed(before, after, "boot")
    found: list[FoundEvent] = []
    cluster = _cluster(started, running)
    if docker is None and kernel is None and all(s.by_policy for s in cluster):
        # Containers that all came back under their restart policy, with nothing new under them,
        # are a crash cascade rather than maintenance.
        cluster = []
    members = {s.stream_id for s in cluster}
    cluster_at = cluster[0].at_ms if cluster else now_ms
    containers = str(len(cluster))

    if kernel is not None:
        detail = {"from": kernel[0], "to": kernel[1], "containers": containers}
        if docker is not None:
            detail["docker_from"], detail["docker_to"] = docker
        found.append(FoundEvent("host_rebooted", None, cluster_at, detail))
    elif docker is not None:
        detail = {"from": docker[0], "to": docker[1], "containers": containers}
        found.append(FoundEvent("docker_upgraded", None, cluster_at, detail))
    elif cluster:
        found.append(FoundEvent("docker_restarted", None, cluster_at, {"containers": containers}))

    if boot is not None:
        found.append(FoundEvent("ha_rebooted", None, now_ms, {}))

    for item in started:
        if item.stream_id not in members and not item.by_policy:
            found.append(
                FoundEvent("container_restarted", item.stream_id, item.at_ms, {"name": item.name})
            )
    for change in changed:
        found.append(
            FoundEvent(
                change.kind,
                change.stream_id,
                change.at_ms,
                {**change.detail, "name": change.name},
            )
        )
    return found


def fit(open_spans: Sequence[Span], *, at_ms: int, detected_ms: int) -> Span:
    # A host back after days away can report a start from days before, and a window reaching that
    # far would take in every issue since on every host; none starts more than its own limit
    # before Panoptes saw it.
    at_ms = max(at_ms, detected_ms - MAX_WINDOW_MS)
    for span in open_spans:
        if span.start_ms - EARLY_MS <= at_ms <= span.end_ms and at_ms <= span.limit_ms:
            end = min(
                span.limit_ms,
                max(span.end_ms, at_ms + WINDOW_MS, detected_ms + WINDOW_MS),
            )
            # An event just before the window still starts it earlier, so that the cascade it
            # explains is not left outside.
            return Span(span.id, min(span.start_ms, at_ms - EARLY_MS), end, span.limit_ms)
    start = at_ms - EARLY_MS
    return Span(
        None,
        start,
        max(at_ms, detected_ms) + WINDOW_MS,
        max(start, detected_ms) + MAX_WINDOW_MS,
    )


def reaches(kinds_and_sources: Iterable[tuple[str, int]], issue_source_id: int) -> bool:
    return any(
        kind in HOST_WIDE or (kind in ONE_CONTAINER and source_id == issue_source_id)
        for kind, source_id in kinds_and_sources
    )


def _move(detail: Mapping[str, str]) -> str:
    if "from" in detail and "to" in detail:
        return f"{detail['from']} → {detail['to']}"
    return ""


def event_words(kind: str, detail: Mapping[str, str], host: str) -> str:
    name = detail.get("name") or "A container"
    move = _move(detail)
    if kind == "docker_upgraded":
        return f"Docker upgraded {move} on {host}" if move else f"Docker upgraded on {host}"
    if kind == "host_rebooted":
        return f"{host} rebooted (kernel {move})" if move else f"{host} rebooted"
    if kind == "docker_restarted":
        return f"Docker restarted, or {host} rebooted"
    if kind == "container_restarted":
        return f"{name} restarted on {host}"
    if kind == "container_recreated":
        return f"{name} recreated on {host}"
    if kind == "container_upgraded":
        return f"{name} moved to a new image on {host}"
    if kind == "ha_updated":
        what = detail.get("name") or "Home Assistant Core"
        return f"{what} updated {move}" if move else f"{what} updated"
    if kind == "ha_rebooted":
        return "Home Assistant OS restarted"
    return f"{kind} on {host}"


def event_phrase(kind: str, detail: Mapping[str, str], host: str) -> str:
    # The noun phrase a row's fact follows "After" with, so that "After the Docker upgrade on
    # alpha" reads as a sentence where `event_words` is a sentence of its own.
    name = detail.get("name")
    if kind == "docker_upgraded":
        return f"the Docker upgrade on {host}"
    if kind == "host_rebooted":
        return f"the reboot of {host}"
    if kind == "docker_restarted":
        return f"the Docker restart on {host}"
    if kind == "container_restarted":
        return f"the restart of {name or 'a container'} on {host}"
    if kind == "container_recreated":
        return f"the recreation of {name or 'a container'} on {host}"
    if kind == "container_upgraded":
        return f"the image change of {name or 'a container'} on {host}"
    if kind == "ha_updated":
        if name and name != "Home Assistant Core":
            return f"the {name} update"
        return "the Home Assistant update"
    if kind == "ha_rebooted":
        return "the Home Assistant OS restart"
    return f"the maintenance on {host}"
