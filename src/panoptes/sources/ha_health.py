"""Home Assistant's own findings about itself, from the answers of its read-only WebSocket commands:
open repairs, integrations that failed, devices gone offline, and automations and scripts whose runs
stopped with an error.

Pure functions. Everything here comes from the watched system and is untrusted: a record of the
wrong shape is left out, and a name is made one line of bounded length and kept apart from
Panoptes's own words, after a colon at the end of the title. A title is kept from the pass that
first raises its issue, so a count that changes is in the detail, never the title.
"""

from collections.abc import Collection, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from panoptes.pipeline.normalise import TRUNCATED, clean_text
from panoptes.pipeline.observations import Observation

__all__ = [
    "GROUP_AFTER",
    "OFFLINE_CAP",
    "integrations",
    "offline_devices",
    "repairs",
    "run_errors",
    "run_names",
]

# An identifier longer than this is not one Home Assistant made, and would bloat the issue's key.
_MAX_ID = 200
_MAX_NAME_BYTES = 200
_MAX_REASON_BYTES = 500
_MAX_INTEGRATION_BYTES = 60
# More devices of one config entry offline than this are one observation of the entry.
GROUP_AFTER = 10
# More offline observations than this, once grouped by entry, are one for them all: a network
# blip or a restart should be one issue, not dozens.
OFFLINE_CAP = 25
_ALL = "devices_offline:all"

_FAILED_STATES = {
    "setup_error": "It failed to set up",
    "setup_retry": "It could not set up, and Home Assistant keeps trying again",
    "failed_unload": "It failed to unload",
    "migration_error": "Its configuration could not be migrated to the current version",
}
_RUN_WORDS = {"automation": "An automation", "script": "A script"}


def _records(values: Iterable[object]) -> Iterator[Mapping[str, Any]]:
    return (value for value in values if isinstance(value, dict))


def _id(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= _MAX_ID:
        return value
    return None


def _text(value: object, max_bytes: int) -> str:
    if not isinstance(value, str):
        return ""
    return clean_text(" ".join(value.split()), max_bytes)


def _clip(text: str, max_bytes: int) -> str:
    """The text within the bytes, its marker included, so that a built title can be bounded."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    room = max_bytes - len(TRUNCATED.encode("utf-8"))
    return encoded[: max(room, 0)].decode("utf-8", errors="ignore") + TRUNCATED


def _labels(value: object) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str)}


def repairs(issues: Iterable[object]) -> list[Observation]:
    """The repairs Home Assistant lists that the owner has not chosen to ignore."""
    found = []
    for issue in _records(issues):
        domain, issue_id = _id(issue.get("domain")), _id(issue.get("issue_id"))
        if domain is None or issue_id is None or issue.get("ignored") is not False:
            continue
        severity = _text(issue.get("severity"), 40) or "unknown"
        detail = f"Home Assistant lists it under Settings, Repairs, with the severity {severity}."
        if issue.get("is_fixable") is True:
            detail += " It offers to fix it there."
        found.append(
            Observation(
                f"repair:{domain}:{issue_id}",
                f"A repair is open in Home Assistant: {_text(domain, _MAX_NAME_BYTES)}, "
                f"{_text(issue_id, _MAX_NAME_BYTES)}",
                detail,
                hard_rule=False,
            )
        )
    return found


def integrations(entries: Iterable[object]) -> list[Observation]:
    """The configured integrations in a state that means they are not working."""
    found = []
    for entry in _records(entries):
        entry_id = _id(entry.get("entry_id"))
        state = entry.get("state")
        if entry_id is None or not isinstance(state, str) or state not in _FAILED_STATES:
            continue
        domain = _text(entry.get("domain"), _MAX_NAME_BYTES)
        name = _text(entry.get("title"), _MAX_NAME_BYTES) or domain or entry_id
        detail = f"{_FAILED_STATES[state]} ({state})."
        if domain:
            detail += f" The integration is {domain}."
        reason = _text(entry.get("reason"), _MAX_REASON_BYTES)
        if reason:
            detail += f" Home Assistant gives the reason: {reason}"
        found.append(
            Observation(
                f"integration:{entry_id}",
                f"An integration is not working in Home Assistant: {name}",
                detail,
                hard_rule=False,
            )
        )
    return found


def _expected_offline(labels: Iterable[object], setting: str) -> set[str]:
    """The ids of the labels the setting names, by id or by name in any case. The setting is an
    id too even when the registry does not list it, so that a label is never missed by a registry
    read out of step with the devices."""
    wanted = setting.casefold()
    matched = {setting}
    for record in _records(labels):
        label_id, name = _id(record.get("label_id")), record.get("name")
        if label_id is not None and isinstance(name, str) and name.casefold() == wanted:
            matched.add(label_id)
    return matched


def _failed_entries(entries: Iterable[object]) -> set[str]:
    return {
        entry_id
        for entry in _records(entries)
        if (entry_id := _id(entry.get("entry_id"))) is not None
        and entry.get("state") in _FAILED_STATES
    }


def _entry_names(entries: Iterable[object]) -> dict[str, str]:
    names = {}
    for entry in _records(entries):
        entry_id = _id(entry.get("entry_id"))
        if entry_id is not None:
            names[entry_id] = (
                _text(entry.get("title"), _MAX_NAME_BYTES)
                or _text(entry.get("domain"), _MAX_NAME_BYTES)
                or entry_id
            )
    return names


def _entries_of(device: Mapping[str, Any]) -> list[str]:
    value = device.get("config_entries")
    if not isinstance(value, list):
        return []
    return [entry_id for item in value if (entry_id := _id(item)) is not None]


def _shown_name(device: Mapping[str, Any], device_id: str) -> str:
    return (
        _text(device.get("name_by_user"), _MAX_NAME_BYTES)
        or _text(device.get("name"), _MAX_NAME_BYTES)
        or device_id
    )


def offline_devices(
    devices: Iterable[object],
    entities: Iterable[object],
    states: Iterable[object],
    labels: Iterable[object],
    *,
    label: str,
    entries: Iterable[object] = (),
) -> list[Observation]:
    """The enabled devices whose every entity in use (neither disabled nor hidden) is unavailable,
    with at least one such entity, unless the device or one of those entities carries the label
    that says it is expected to be offline. Many entities are unavailable on a healthy instance,
    so only a whole device counts.

    A device of an integration that `integrations` reports is left out, since that observation is
    its cause. More than `GROUP_AFTER` devices of one config entry offline at once (a bridge or a
    coordinator down) are one observation of the entry rather than one each; a device in several
    entries counts under its first. More than `OFFLINE_CAP` observations after that are one of
    every offline device.

    Another enabled device shown under the same name, in another integration or in none, puts the
    offline one's integration after its name, so that a dead copy and a live one can be told
    apart; the key is the device's id as before."""
    entries = list(entries)
    failed = _failed_entries(entries)
    names = _entry_names(entries)
    unavailable = {
        record["entity_id"]
        for record in _records(states)
        if isinstance(record.get("entity_id"), str) and record.get("state") == "unavailable"
    }
    in_use: dict[str, list[Mapping[str, Any]]] = {}
    for record in _records(entities):
        device_id = _id(record.get("device_id"))
        if (
            device_id is None
            or not isinstance(record.get("entity_id"), str)
            or record.get("disabled_by") is not None
            or record.get("hidden_by") is not None
        ):
            continue
        in_use.setdefault(device_id, []).append(record)
    excused = _expected_offline(labels, label)
    # The integration of each enabled device, by the name it is shown under, so that a name two
    # devices share (one often a dead copy left by an integration set up again) can say which.
    integration_of: dict[str, set[str | None]] = {}
    devices = list(devices)
    for record in _records(devices):
        device_id = _id(record.get("id"))
        if device_id is not None and record.get("disabled_by") is None:
            of = _entries_of(record)
            integration_of.setdefault(_shown_name(record, device_id), set()).add(
                names.get(of[0]) if of else None
            )
    # Each offline device's observation, by its first config entry (None for one without).
    by_entry: dict[str | None, list[tuple[str, Observation]]] = {}
    for record in _records(devices):
        device_id = _id(record.get("id"))
        if device_id is None or record.get("disabled_by") is not None:
            continue
        own = in_use.get(device_id, [])
        if not own or any(e["entity_id"] not in unavailable for e in own):
            continue
        carried = _labels(record.get("labels")).union(*(_labels(e.get("labels")) for e in own))
        if carried & excused:
            continue
        of = _entries_of(record)
        if failed.intersection(of):
            continue
        name = _shown_name(record, device_id)
        integration = names.get(of[0]) if of else None
        titled = name
        if integration is not None and integration_of[name] - {integration}:
            # The whole of it stays within the name's bound and ends with its bracket, so that
            # the runner's cut of a title never lands inside it.
            suffix = f" ({_clip(integration, _MAX_INTEGRATION_BYTES)})"
            room = _MAX_NAME_BYTES - len(suffix.encode("utf-8"))
            titled = f"{_clip(name, room)}{suffix}"
        observation = Observation(
            f"device_offline:{device_id}",
            f"A device is offline in Home Assistant: {titled}",
            f"Every one of its {len(own)} entities is unavailable."
            if len(own) > 1
            else "Its one entity is unavailable.",
            hard_rule=False,
        )
        by_entry.setdefault(of[0] if of else None, []).append((name, observation))
    found: list[Observation] = []
    for entry_id, offline in by_entry.items():
        if entry_id is None or len(offline) <= GROUP_AFTER:
            found.extend(observation for _, observation in offline)
            continue
        found.append(
            Observation(
                f"devices_offline:{entry_id}",
                "Many devices of an integration are offline in Home Assistant: "
                + names.get(entry_id, entry_id),
                _many(f"{len(offline)} of its devices are", [name for name, _ in offline]),
                hard_rule=False,
            )
        )
    if len(found) <= OFFLINE_CAP:
        return found
    every = [name for offline in by_entry.values() for name, _ in offline]
    return [
        Observation(
            _ALL,
            "Many devices are offline in Home Assistant",
            _many(f"{len(every)} devices are", every),
            hard_rule=False,
        )
    ]


def _many(counted: str, names: list[str]) -> str:
    return (
        f"{counted} offline: every entity in use of each of them is unavailable. Among them: "
        + "; ".join(names[:GROUP_AFTER])
        + f"; and {len(names) - GROUP_AFTER} more."
    )


def _start_ms(record: Mapping[str, Any]) -> int | None:
    stamp = record.get("timestamp")
    start = stamp.get("start") if isinstance(stamp, dict) else None
    if not isinstance(start, str):
        return None
    try:
        moment = datetime.fromisoformat(start)
    except ValueError:
        return None
    # A time without a zone could be read as any of them.
    if moment.tzinfo is None:
        return None
    return int(moment.timestamp() * 1000)


def _runs(traces: Iterable[object], domain: str) -> Iterator[tuple[Mapping[str, Any], int]]:
    for record in _records(traces):
        start = _start_ms(record)
        if record.get("domain") == domain and start is not None:
            yield record, start


def run_names(states: Iterable[object], *, domain: str) -> dict[str, str]:
    """The friendly names of the automations or scripts (`domain`) by the `item_id` their traces
    carry: an automation's configuration id is its state's `id` attribute, and a script's is its
    entity id after `script.`."""
    names = {}
    for record in _records(states):
        entity_id = record.get("entity_id")
        attributes = record.get("attributes")
        if not isinstance(entity_id, str) or not isinstance(attributes, dict):
            continue
        prefix, _, rest = entity_id.partition(".")
        if prefix != domain:
            continue
        item_id = _id(attributes.get("id")) if domain == "automation" else _id(rest)
        name = _text(attributes.get("friendly_name"), _MAX_NAME_BYTES)
        if item_id is not None and name:
            names[item_id] = name
    return names


def run_errors(
    traces: Iterable[object],
    *,
    domain: str,
    after_ms: int,
    reported: Collection[str] = frozenset(),
    names: Mapping[str, str] | None = None,
) -> tuple[list[Observation], list[tuple[int, str]]]:
    """The automations or scripts (`domain`) with a run that stopped with an error, started after
    `after_ms` and is not among the `run_id`s already `reported`, one observation each about its
    newest such run; and those runs, as `(start, run_id)`. Runs end in any order, so one that ran
    long is still found after later ones have ended. A run that stopped on a condition or was
    aborted did what it was told."""
    names = names or {}
    newest: dict[str, tuple[int, Mapping[str, Any]]] = {}
    runs: list[tuple[int, str]] = []
    for record, start in _runs(traces, domain):
        item_id, run_id = _id(record.get("item_id")), _id(record.get("run_id"))
        if (
            item_id is None
            or run_id is None
            or record.get("script_execution") != "error"
            or start <= after_ms
            or run_id in reported
        ):
            continue
        runs.append((start, run_id))
        if item_id not in newest or start > newest[item_id][0]:
            newest[item_id] = (start, record)
    found = []
    for item_id, (start, record) in newest.items():
        when = datetime.fromtimestamp(start / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        detail = f"A run that started at {when} stopped with an error"
        error = _text(record.get("error"), _MAX_REASON_BYTES)
        detail += f": {error}" if error else "."
        name = names.get(item_id) or _text(item_id, _MAX_NAME_BYTES)
        found.append(
            Observation(
                f"{domain}_error:{item_id}",
                f"{_RUN_WORDS[domain]} failed in Home Assistant: {name}",
                detail,
                hard_rule=False,
            )
        )
    return found, runs
