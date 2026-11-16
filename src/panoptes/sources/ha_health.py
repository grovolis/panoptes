"""Home Assistant's own findings about itself, from the answers of its read-only WebSocket commands:
open repairs, integrations that failed, devices gone offline, and automations and scripts whose runs
stopped with an error.

Pure functions. Everything here comes from the watched system and is untrusted: a record of the
wrong shape is left out, and a name is made one line of bounded length and kept apart from
Panoptes's own words, after a colon at the end of the title.
"""

from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from panoptes.pipeline.normalise import clean_text
from panoptes.pipeline.observations import Observation

__all__ = ["integrations", "newest_start_ms", "offline_devices", "repairs", "run_errors"]

# An identifier longer than this is not one Home Assistant made, and would bloat the issue's key.
_MAX_ID = 200
_MAX_NAME_BYTES = 200
_MAX_REASON_BYTES = 500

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


def offline_devices(
    devices: Iterable[object],
    entities: Iterable[object],
    states: Iterable[object],
    labels: Iterable[object],
    *,
    label: str,
) -> list[Observation]:
    """The enabled devices whose every entity in use (neither disabled nor hidden) is unavailable,
    with at least one such entity, unless the device or one of those entities carries the label
    that says it is expected to be offline. Many entities are unavailable on a healthy instance,
    so only a whole device counts."""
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
    found = []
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
        name = (
            _text(record.get("name_by_user"), _MAX_NAME_BYTES)
            or _text(record.get("name"), _MAX_NAME_BYTES)
            or device_id
        )
        found.append(
            Observation(
                f"device_offline:{device_id}",
                f"A device is offline in Home Assistant: {name}",
                f"Every one of its {len(own)} entities is unavailable."
                if len(own) > 1
                else "Its one entity is unavailable.",
                hard_rule=False,
            )
        )
    return found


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


def newest_start_ms(traces: Iterable[object], *, domain: str) -> int | None:
    """The latest start of a run of `domain` that has ended. A run still going is left out, so
    that an error it ends with is still after the mark a pass leaves."""
    starts = [start for record, start in _runs(traces, domain) if record.get("script_execution")]
    return max(starts, default=None)


def run_errors(traces: Iterable[object], *, domain: str, after_ms: int) -> list[Observation]:
    """The automations or scripts (`domain`) with a run that started after `after_ms` and stopped
    with an error, one observation each about its newest such run. A run that stopped on a
    condition or was aborted did what it was told."""
    newest: dict[str, tuple[int, Mapping[str, Any]]] = {}
    for record, start in _runs(traces, domain):
        item_id = _id(record.get("item_id"))
        if item_id is None or record.get("script_execution") != "error" or start <= after_ms:
            continue
        if item_id not in newest or start > newest[item_id][0]:
            newest[item_id] = (start, record)
    found = []
    for item_id, (start, record) in newest.items():
        when = datetime.fromtimestamp(start / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        detail = f"A run that started at {when} stopped with an error"
        error = _text(record.get("error"), _MAX_REASON_BYTES)
        detail += f": {error}" if error else "."
        found.append(
            Observation(
                f"{domain}_error:{item_id}",
                f"{_RUN_WORDS[domain]} failed in Home Assistant: {_text(item_id, _MAX_NAME_BYTES)}",
                detail,
                hard_rule=False,
            )
        )
    return found
