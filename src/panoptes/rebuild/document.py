"""The configuration file: what an owner chose, in a form that can be read, checked and written
without a database.

A file is held to the same checks as the pages and routes that set the same things, and every
problem is named by its place in the file. A value from the file is never repeated in a refusal,
because the owner may have pasted a secret into the wrong field.
"""

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import yaml

from panoptes.api.hosts import ADDRESS, PORT, agent_address, agent_port
from panoptes.api.issues import MAX_NOTE_CHARS, MAX_REASON
from panoptes.api.routines import name_problem as routine_name_problem
from panoptes.api.sources import (
    NEEDED,
    SWITCH,
    URL,
    URL_WATCHED,
    ha_url,
    name_problem,
    network_of,
)
from panoptes.pipeline.patterns import EMPTY, PatternProblem, compile_user_pattern
from panoptes.pipeline.routines import WEEK_MINUTES
from panoptes.store import dependencies as dependency_store
from panoptes.store import facts as fact_store
from panoptes.store.model import ModelSettings, model_problems
from panoptes.store.notify import NAME_TAKEN, channel_problems, notification_problems
from panoptes.store.quiet_hours import (
    DAY_MINUTES,
    DAY_NAMES,
    MIN_MINUTES,
    clock_of,
    day_names,
    start_minute_of,
    weekdays_of,
)
from panoptes.store.routines import ON_MISS
from panoptes.store.settings import pipeline_defaults, pipeline_problems

FORMAT = 1
MAX_FILE_BYTES = 1_048_576
MAX_DEPTH = 8
MAX_PROBLEMS = 50
# A hostile file can hold tens of thousands of entries in a mebibyte, each checked by a redactor.
MAX_ENTRIES = 1_000
MAX_STREAM_KEY = 200
# A format number past this is not a version of anything; the file's own number is repeated in the
# newer-format sentence, so it must stay short.
MAX_FORMAT_NAMED = 10_000
MAX_TITLE = 2_000
# A hostname's longest, with room to spare.
MAX_LOCAL_NAME = 255
# A note comes from the rules page or from the reason given with an Ignore press, and the store
# keeps either, so a file the hub wrote must read back with the longer.
MAX_NOTE = max(MAX_NOTE_CHARS, MAX_REASON)
# The periods the routines search tries, and the widest tolerance it gives.
ROUTINE_PERIODS = (60, 120, 180, 240, 360, 480, 720, 1440, 10080)
MAX_TOLERANCE = 30

ALREADY_IN_USE = "This hub is already set up. A configuration can only be restored into a new hub."
NEWER_FORMAT = (
    "This file was written by a newer Panoptes (format {found}); this version reads format "
    "{known}. Upgrade this hub first."
)
NOT_A_CONFIGURATION = "This is not a Panoptes configuration file."
TOO_LARGE_FILE = "The file is larger than 1 MiB."
NO_ALIASES = "The file uses YAML anchors or aliases, which Panoptes does not read."

_HEADER = (
    "# Panoptes configuration, exported {exported} from version {version}.\n"
    "# It holds no password, key, token or address of a channel: you type those again after "
    "restoring.\n"
)

FORMAT_NUMBER = f"Must be a whole number from 1 to {FORMAT}."
MUST_BE_OBJECT = "Must be an object."
MUST_BE_LIST = f"Must be a list of at most {MAX_ENTRIES} entries."
NOT_USED_HERE = "Holds a field that is not used here."
NOT_A_SETTING = "Not a setting."
HOST_KIND = "Must be docker_local, docker_agent or home_assistant."
HOST_NAME_TAKEN = "Another host in this file has this name."
ONE_LOCAL = "A hub has one local Docker host."
NOTE_TOO_LONG = f"Keep the note to {MAX_NOTE} characters."
UNKNOWN_HOST = "Must be the name of a host in this file."
STREAM_KEY = f"Must be 1 to {MAX_STREAM_KEY} printable characters."
PIN = "Must be alert, digest, ignore or null."
STREAM_TWICE = "This host and stream are listed twice."
RULE_KIND = "Must be stream, regex or title."
RULE_PLACE = "Name both a host and a stream, or neither."
TITLE = f"Must be 1 to {MAX_TITLE} printable characters."
NOTE = "Must be text or null."
LOCAL_NAME = f"Must be 1 to {MAX_LOCAL_NAME} printable characters."
FACT_PLACE = "Name a host for a stream, or neither for the whole hub."
MANY_FACTS = f"A hub holds at most {fact_store.MAX_FACTS} facts."
MANY_DEPENDENCIES = f"A hub holds at most {dependency_store.MAX_DEPENDENCIES} dependencies."
SAME_HOST = "A host cannot depend on itself."
DEPENDENCY_TWICE = "These two hosts already have a dependency in this file."
QUIET_DAYS = f"Must be a list of days, each of {', '.join(DAY_NAMES)} at most once."
QUIET_START = "Must be a time of day as HH:MM, from 00:00 to 23:59."
QUIET_MINUTES = f"Must be a whole number of minutes from {MIN_MINUTES} to {DAY_MINUTES}."
ROUTINE_EVERY = f"Must be one of {', '.join(str(p) for p in ROUTINE_PERIODS)} minutes."
ROUTINE_DAYS = (
    "Must be a list of days, each at most once: every day for a routine of a period under a "
    "day, and one day for a weekly one."
)
ROUTINE_AT = "Must be a time of day as HH:MM, and within the first period for one under a day."
ROUTINE_TOLERANCE = f"Must be a whole number of minutes from 1 to {MAX_TOLERANCE}."
ROUTINE_USUAL = f"Must be a whole number of minutes from 1 to {DAY_MINUTES}."
ROUTINE_ON_MISS = "Must be digest or alert."
ROUTINE_ONE = "A stream has at most one routine."
ROUTINE_CLOCK = "Must be local, utc or either."
ROUTINE_OFFSET = (
    "Must be a whole number of minutes from -720 to 840, given with clock either and only then."
)

PINS = ("alert", "digest", "ignore")
HostKind = Literal["docker_local", "docker_agent", "home_assistant"]
RuleKind = Literal["stream", "regex", "title"]
_HOST_KINDS: tuple[HostKind, ...] = ("docker_local", "docker_agent", "home_assistant")
_RULE_KINDS: tuple[RuleKind, ...] = ("stream", "regex", "title")
_TOP = (
    "format",
    "settings",
    "hosts",
    "streams",
    "channels",
    "ignore_rules",
    "facts",
    "dependencies",
    "changes_alone",
    "heartbeat",
)
_SETTINGS = ("pipeline", "model", "notifications")
# Pipeline settings an older file may hold that are read and dropped.
_RETIRED = frozenset({"learning_days"})
_HOST_FIELDS = ("kind", "name", "enabled", "network", "address", "port", "url", "quiet_hours")
_STREAM_FIELDS = ("host", "key", "pin", "quiet_hours", "routines")
_QUIET_FIELDS = ("days", "start", "minutes")
_ROUTINE_FIELDS = (
    "name",
    "every_minutes",
    "days",
    "at",
    "tolerance_minutes",
    "usual_minutes",
    "on_miss",
    "clock",
    "offset_minutes",
)
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_CHANNEL_FIELDS = ("name", "kind", "alerts", "digest", "notices", "enabled")
_RULE_FIELDS = ("kind", "host", "stream", "value", "note")
_FACT_FIELDS = ("host", "stream", "text")
_DEPENDENCY_FIELDS = ("host", "on")


@dataclass(frozen=True)
class Problem:
    place: str
    sentence: str


class DocumentRefused(Exception):
    """A file that was refused, with every problem found in it. The exception has no message of
    its own, so that nothing of the file travels with it."""

    def __init__(self, problems: tuple[Problem, ...]) -> None:
        super().__init__()
        self.problems = problems


@dataclass(frozen=True)
class QuietEntry:
    # In the order of the week, Monday first.
    days: tuple[str, ...]
    start: str
    minutes: int


@dataclass(frozen=True)
class RoutineEntry:
    """A routine of a stream as a whole: its name, its schedule and how a miss is told. Its runs
    are history, and a restored routine is judged from the restore."""

    name: str
    every_minutes: int
    # In the order of the week, Monday first.
    days: tuple[str, ...]
    at: str
    tolerance_minutes: int
    usual_minutes: int
    on_miss: str
    # `local` for the digest zone's clock, `utc`, or `either` with the zone's distance from UTC
    # when it was learned, as `pipeline.routines` says.
    clock: str = "local"
    offset_minutes: int | None = None


@dataclass(frozen=True)
class HostEntry:
    kind: HostKind
    name: str
    enabled: bool
    network: str | None
    address: str | None
    port: int | None
    url: str | None
    quiet_hours: tuple[QuietEntry, ...] = ()


@dataclass(frozen=True)
class StreamEntry:
    host: str
    key: str
    pin: str | None
    quiet_hours: tuple[QuietEntry, ...] = ()
    routines: tuple[RoutineEntry, ...] = ()


@dataclass(frozen=True)
class ChannelEntry:
    name: str
    kind: str
    alerts: bool
    digest: bool
    notices: bool
    enabled: bool


@dataclass(frozen=True)
class RuleEntry:
    kind: RuleKind
    host: str | None
    stream: str | None
    value: str
    note: str | None


@dataclass(frozen=True)
class FactEntry:
    # Both None for the whole hub, a host alone for a source, and both for a stream.
    host: str | None
    stream: str | None
    text: str


@dataclass(frozen=True)
class DependencyEntry:
    # The host that depends, and the host it depends on, by name.
    host: str
    on: str


@dataclass(frozen=True)
class Document:
    pipeline: dict[str, object]
    model: dict[str, object]
    notifications: dict[str, object]
    hosts: tuple[HostEntry, ...]
    streams: tuple[StreamEntry, ...]
    channels: tuple[ChannelEntry, ...]
    rules: tuple[RuleEntry, ...]
    heartbeat: bool
    facts: tuple[FactEntry, ...] = ()
    # Whether Panoptes makes the changes that are safe to make by itself, as a new hub does.
    changes_alone: bool = True
    dependencies: tuple[DependencyEntry, ...] = ()


def _quiet_out(hours: tuple[QuietEntry, ...]) -> list[dict[str, object]]:
    return [{"days": list(h.days), "start": h.start, "minutes": h.minutes} for h in hours]


def write_document(document: Document, *, exported: date, version: str) -> str:
    hosts: list[dict[str, object]] = []
    for host in document.hosts:
        entry: dict[str, object] = {
            "kind": host.kind,
            "name": host.name,
            "enabled": host.enabled,
            "network": host.network,
        }
        if host.kind == "docker_agent":
            entry |= {"address": host.address, "port": host.port}
        elif host.kind == "home_assistant":
            entry["url"] = host.url
        # Left out when there are none, so that a file without any reads in an older Panoptes.
        if host.quiet_hours:
            entry["quiet_hours"] = _quiet_out(host.quiet_hours)
        hosts.append(entry)
    rules: list[dict[str, object]] = []
    for rule in document.rules:
        item: dict[str, object] = {"kind": rule.kind, "host": rule.host, "stream": rule.stream}
        # A stream rule has no text; every other kind is its text.
        if rule.kind != "stream":
            item["value"] = rule.value
        item["note"] = rule.note
        rules.append(item)
    body = {
        "format": FORMAT,
        "settings": {
            "pipeline": document.pipeline,
            "model": document.model,
            "notifications": document.notifications,
        },
        "hosts": hosts,
        "streams": [_stream_out(stream) for stream in document.streams],
        "channels": [
            {
                "name": channel.name,
                "kind": channel.kind,
                "alerts": channel.alerts,
                "digest": channel.digest,
                "notices": channel.notices,
                "enabled": channel.enabled,
            }
            for channel in document.channels
        ],
        "ignore_rules": rules,
    }
    # Left out when there are none, so that a file without any reads in an older Panoptes.
    if document.facts:
        body["facts"] = [
            {"host": fact.host, "stream": fact.stream, "text": fact.text} for fact in document.facts
        ]
    if document.dependencies:
        body["dependencies"] = [{"host": d.host, "on": d.on} for d in document.dependencies]
    # Left out while it is as a new hub has it, for the same reason.
    if not document.changes_alone:
        body["changes_alone"] = False
    body["heartbeat"] = document.heartbeat
    header = _HEADER.format(exported=exported.isoformat(), version=version)
    return header + yaml.safe_dump(body, sort_keys=False, allow_unicode=True)


def _stream_out(stream: StreamEntry) -> dict[str, object]:
    entry: dict[str, object] = {"host": stream.host, "key": stream.key, "pin": stream.pin}
    if stream.quiet_hours:
        entry["quiet_hours"] = _quiet_out(stream.quiet_hours)
    # Left out when there are none, so that a file without any reads in an older Panoptes.
    if stream.routines:
        entry["routines"] = [
            {
                "name": r.name,
                "every_minutes": r.every_minutes,
                "days": list(r.days),
                "at": r.at,
                "tolerance_minutes": r.tolerance_minutes,
                "usual_minutes": r.usual_minutes,
                "on_miss": r.on_miss,
                # Left out for the zone's clock, so that such a file reads in an older Panoptes.
                **({} if r.clock == "local" else {"clock": r.clock}),
                **({} if r.offset_minutes is None else {"offset_minutes": r.offset_minutes}),
            }
            for r in stream.routines
        ]
    return entry


class _UniqueKeys(yaml.SafeLoader):
    """`SafeLoader` keeps the last of a key written twice, which would let a file say one thing
    to the owner who read it and another to the hub. Merge keys are refused with the aliases they
    exist for, and every key is text."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
        seen: set[object] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key_node.tag == "tag:yaml.org,2002:merge" or not isinstance(key, str) or key in seen:
                raise yaml.constructor.ConstructorError(None, None, "refused", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_STARTS = (
    yaml.BlockMappingStartToken,
    yaml.BlockSequenceStartToken,
    yaml.FlowMappingStartToken,
    yaml.FlowSequenceStartToken,
)
_ENDS = (yaml.BlockEndToken, yaml.FlowMappingEndToken, yaml.FlowSequenceEndToken)


def _refuse(sentence: str) -> DocumentRefused:
    return DocumentRefused((Problem("file", sentence),))


def _screen(text: str) -> None:
    """Refuse what must not reach the loader, reading only tokens: a file that is too large, aliases
    (a few lines of them expand to gigabytes) and nesting deep enough to overflow the parser's
    own stack."""
    if len(text) > MAX_FILE_BYTES or len(text.encode("utf-8", errors="replace")) > MAX_FILE_BYTES:
        raise _refuse(TOO_LARGE_FILE)
    depth = 0
    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.AliasToken | yaml.AnchorToken):
                raise _refuse(NO_ALIASES)
            if isinstance(token, _STARTS):
                depth += 1
                if depth > MAX_DEPTH:
                    raise _refuse(NOT_A_CONFIGURATION)
            elif isinstance(token, _ENDS):
                depth -= 1
    except yaml.YAMLError, ValueError, RecursionError:
        raise _refuse(NOT_A_CONFIGURATION) from None


def _plain(value: object, depth: int) -> bool:
    """Whether a loaded value is only mappings, lists and scalars of the kinds a file holds, within
    `MAX_DEPTH`. YAML also makes dates, sets and byte strings, which no setting is, and the token
    scan does not count a list written without its own indent."""
    if isinstance(value, dict):
        return depth < MAX_DEPTH and all(_plain(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return depth < MAX_DEPTH and all(_plain(item, depth + 1) for item in value)
    if isinstance(value, float):
        return math.isfinite(value)
    return value is None or isinstance(value, bool | int | str)


def _load(text: str) -> dict[str, Any]:
    _screen(text)
    try:
        # A `SafeLoader` that also refuses a key written twice; no tag builds an object.
        loaded = yaml.load(text, Loader=_UniqueKeys)  # noqa: S506
    except yaml.YAMLError, ValueError, TypeError, OverflowError, RecursionError:
        raise _refuse(NOT_A_CONFIGURATION) from None
    if not isinstance(loaded, dict) or not _plain(loaded, 1):
        raise _refuse(NOT_A_CONFIGURATION)
    return loaded


class _Problems:
    def __init__(self) -> None:
        self.found: list[Problem] = []

    def add(self, place: str, sentence: str) -> None:
        if len(self.found) < MAX_PROBLEMS:
            self.found.append(Problem(place, sentence))

    def raise_if_any(self) -> None:
        if self.found:
            raise DocumentRefused(tuple(self.found))


def read_document(text: str) -> Document:
    loaded = _load(text)
    if any(key not in _TOP for key in loaded):
        raise _refuse(NOT_A_CONFIGURATION)
    problems = _Problems()

    found = loaded.get("format")
    if type(found) is not int or found < 1 or found > MAX_FORMAT_NAMED:
        problems.add("format", FORMAT_NUMBER)
    elif found > FORMAT:
        raise DocumentRefused((Problem("format", NEWER_FORMAT.format(found=found, known=FORMAT)),))

    pipeline, model, notifications = _settings(loaded.get("settings"), problems)
    hosts, names = _hosts(loaded.get("hosts"), problems)
    streams = _streams(loaded.get("streams"), names, problems)
    channels = _channels(loaded.get("channels"), problems)
    rules = _rules(loaded.get("ignore_rules"), names, problems)
    facts = _facts(loaded.get("facts"), names, problems)
    depends = _dependencies(loaded.get("dependencies"), names, problems)
    heartbeat = loaded.get("heartbeat", False)
    if not isinstance(heartbeat, bool):
        problems.add("heartbeat", SWITCH)
        heartbeat = False
    changes_alone = loaded.get("changes_alone", True)
    if not isinstance(changes_alone, bool):
        problems.add("changes_alone", SWITCH)
        changes_alone = True
    problems.raise_if_any()
    return Document(
        pipeline,
        model,
        notifications,
        hosts,
        streams,
        channels,
        rules,
        heartbeat,
        facts,
        changes_alone,
        depends,
    )


def _object(value: object, place: str, problems: _Problems) -> dict[str, Any] | None:
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.add(place, MUST_BE_OBJECT)
        return None
    return value


def _entries(value: object, place: str, problems: _Problems) -> list[tuple[str, dict[str, Any]]]:
    """The entries of a list as (place, mapping), reporting those that are not mappings."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        problems.add(place, MUST_BE_LIST)
        return []
    entries = []
    for index, item in enumerate(value):
        where = f"{place}[{index}]"
        if isinstance(item, dict):
            entries.append((where, item))
        else:
            problems.add(where, MUST_BE_OBJECT)
    return entries


def _only(entry: dict[str, Any], fields: tuple[str, ...], place: str, problems: _Problems) -> None:
    # The field is not named: a secret pasted as a key would be repeated.
    if any(key not in fields for key in entry):
        problems.add(place, NOT_USED_HERE)


def _settings(
    value: object, problems: _Problems
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    section = _object(value, "settings", problems)
    if section is None:
        return {}, {}, {}
    _only(section, _SETTINGS, "settings", problems)
    pipeline = _object(section.get("pipeline"), "settings.pipeline", problems)
    model = _object(section.get("model"), "settings.model", problems)
    notifications = _object(section.get("notifications"), "settings.notifications", problems)

    if pipeline:
        # Written by a version that had a learning period, which a hub now has no setting for.
        pipeline = {name: item for name, item in pipeline.items() if name not in _RETIRED}
        names = pipeline_defaults()
        known = {name: item for name, item in pipeline.items() if name in names}
        if len(known) != len(pipeline):
            problems.add("settings.pipeline", NOT_A_SETTING)
        for name, sentence in pipeline_problems(known).items():
            problems.add(f"settings.pipeline.{name}", sentence)
    normal_model: dict[str, object] = {}
    if model is not None:
        found = model_problems(model)
        for name, sentence in found.items():
            problems.add("settings.model" if name == "." else f"settings.model.{name}", sentence)
        if not found:
            normal_model = dict(ModelSettings.model_validate(model).model_dump(mode="json"))
    if notifications:
        for name, sentence in notification_problems(notifications).items():
            where = "settings.notifications"
            problems.add(where if name == "." else f"{where}.{name}", sentence)
    return pipeline or {}, normal_model, notifications or {}


def _switch(entry: dict[str, Any], field: str, place: str, problems: _Problems) -> bool:
    value = entry.get(field, True)
    if not isinstance(value, bool):
        problems.add(f"{place}.{field}", SWITCH)
        return True
    return value


def _hosts(value: object, problems: _Problems) -> tuple[tuple[HostEntry, ...], set[str]]:
    """The hosts that passed, and every name a valid host could be called, so that a stream naming
    a host with some other fault is not refused a second time for naming it."""
    hosts: list[HostEntry] = []
    names: set[str] = set()
    local = False
    urls: set[str] = set()
    for place, entry in _entries(value, "hosts", problems):
        _only(entry, _HOST_FIELDS, place, problems)
        kind = entry.get("kind")
        if kind not in _HOST_KINDS:
            problems.add(f"{place}.kind", HOST_KIND)
        name = entry.get("name")
        # The local Docker's name is its daemon's hostname, which a restore ignores, so a
        # hostname the redactor would change must not make the hub's own export unreadable.
        sentence = _local_name_problem(name) if kind == "docker_local" else name_problem(name)
        if sentence is not None:
            problems.add(f"{place}.name", sentence)
        elif isinstance(name, str):
            name = name.strip()
            if name in names:
                problems.add(f"{place}.name", HOST_NAME_TAKEN)
            names.add(name)
        enabled = _switch(entry, "enabled", place, problems)
        network, network_sentence = network_of(entry.get("network"))
        if network_sentence is not None:
            problems.add(f"{place}.network", network_sentence)

        address: str | None = None
        port: int | None = None
        url: str | None = None
        unused: tuple[str, ...] = ()
        if kind == "docker_local":
            unused = ("address", "port", "url")
            if local:
                problems.add(place, ONE_LOCAL)
            local = True
        elif kind == "docker_agent":
            unused = ("url",)
            if entry.get("address") is not None:
                address = agent_address(entry.get("address"))
                if address is None:
                    problems.add(f"{place}.address", ADDRESS)
            port = agent_port(entry.get("port"))
            if port is None:
                problems.add(f"{place}.port", NEEDED if "port" not in entry else PORT)
        elif kind == "home_assistant":
            unused = ("address", "port")
            url = ha_url(entry.get("url"))
            if url is None:
                problems.add(f"{place}.url", NEEDED if "url" not in entry else URL)
            elif url in urls:
                problems.add(f"{place}.url", URL_WATCHED)
            else:
                urls.add(url)
        if any(entry.get(field) is not None for field in unused):
            problems.add(place, NOT_USED_HERE)
        quiet = _quiet_hours(entry.get("quiet_hours"), place, problems)
        if kind in _HOST_KINDS and sentence is None and isinstance(name, str):
            hosts.append(HostEntry(kind, name, enabled, network, address, port, url, quiet))
    return tuple(hosts), names


def _local_name_problem(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value.strip()) <= MAX_LOCAL_NAME and value.isprintable():
        return None
    return LOCAL_NAME


def _host_name(
    entry: dict[str, Any], names: set[str], place: str, problems: _Problems
) -> str | None:
    host = entry.get("host")
    if not isinstance(host, str) or host not in names:
        problems.add(f"{place}.host", UNKNOWN_HOST)
        return None
    return host


def _stream_key(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_STREAM_KEY and value.isprintable()


def _streams(value: object, names: set[str], problems: _Problems) -> tuple[StreamEntry, ...]:
    streams: list[StreamEntry] = []
    seen: set[tuple[str, str]] = set()
    for place, entry in _entries(value, "streams", problems):
        _only(entry, _STREAM_FIELDS, place, problems)
        host = _host_name(entry, names, place, problems)
        key = entry.get("key")
        if not _stream_key(key):
            problems.add(f"{place}.key", STREAM_KEY)
        pin = entry.get("pin")
        if pin is not None and pin not in PINS:
            problems.add(f"{place}.pin", PIN)
        quiet = _quiet_hours(entry.get("quiet_hours"), place, problems)
        found = _routines(entry.get("routines"), place, problems)
        if host is not None and isinstance(key, str) and _stream_key(key):
            if (host, key) in seen:
                problems.add(place, STREAM_TWICE)
            seen.add((host, key))
            streams.append(StreamEntry(host, key, pin if pin in PINS else None, quiet, found))
    return tuple(streams)


def _quiet_hours(value: object, place: str, problems: _Problems) -> tuple[QuietEntry, ...]:
    found: list[QuietEntry] = []
    for where, entry in _entries(value, f"{place}.quiet_hours", problems):
        _only(entry, _QUIET_FIELDS, where, problems)
        days, start, minutes = entry.get("days"), entry.get("start"), entry.get("minutes")
        valid = True
        if not (
            isinstance(days, list)
            and days
            and all(isinstance(day, str) and day in DAY_NAMES for day in days)
            and len(set(days)) == len(days)
        ):
            problems.add(f"{where}.days", QUIET_DAYS)
            valid = False
        if not (isinstance(start, str) and _CLOCK.fullmatch(start)):
            problems.add(f"{where}.start", QUIET_START)
            valid = False
        if not (type(minutes) is int and MIN_MINUTES <= minutes <= DAY_MINUTES):
            problems.add(f"{where}.minutes", QUIET_MINUTES)
            valid = False
        if valid and isinstance(days, list) and isinstance(start, str) and isinstance(minutes, int):
            # The one form a file is read as and written in, whatever order its days came in.
            found.append(
                QuietEntry(day_names(weekdays_of(days)), clock_of(start_minute_of(start)), minutes)
            )
    return tuple(found)


def _routines(value: object, place: str, problems: _Problems) -> tuple[RoutineEntry, ...]:
    found: list[RoutineEntry] = []
    entries = _entries(value, f"{place}.routines", problems)
    if len(entries) > 1:
        problems.add(f"{place}.routines", ROUTINE_ONE)
    for where, entry in entries:
        _only(entry, _ROUTINE_FIELDS, where, problems)
        name, every, days = entry.get("name"), entry.get("every_minutes"), entry.get("days")
        at, tolerance = entry.get("at"), entry.get("tolerance_minutes")
        usual, on_miss = entry.get("usual_minutes"), entry.get("on_miss")
        clock, offset = entry.get("clock", "local"), entry.get("offset_minutes")
        valid = True
        if clock not in ("local", "utc", "either"):
            problems.add(f"{where}.clock", ROUTINE_CLOCK)
            valid = False
        elif (clock == "either") != (offset is not None) or not (
            offset is None or (type(offset) is int and -720 <= offset <= 840)
        ):
            problems.add(f"{where}.offset_minutes", ROUTINE_OFFSET)
            valid = False
        if (sentence := routine_name_problem(name)) is not None:
            problems.add(f"{where}.name", sentence)
            valid = False
        if not (type(every) is int and every in ROUTINE_PERIODS):
            problems.add(f"{where}.every_minutes", ROUTINE_EVERY)
            valid = False
        listed = (
            isinstance(days, list)
            and days
            and all(isinstance(day, str) and day in DAY_NAMES for day in days)
            and len(set(days)) == len(days)
        )
        if not listed or (
            type(every) is int
            and every in ROUTINE_PERIODS
            and isinstance(days, list)
            and (
                (every < DAY_MINUTES and len(days) != len(DAY_NAMES))
                or (every == WEEK_MINUTES and len(days) != 1)
            )
        ):
            problems.add(f"{where}.days", ROUTINE_DAYS)
            valid = False
        if not (
            isinstance(at, str)
            and _CLOCK.fullmatch(at)
            and not (
                type(every) is int
                and every in ROUTINE_PERIODS
                and every < DAY_MINUTES
                and start_minute_of(at) >= every
            )
        ):
            problems.add(f"{where}.at", ROUTINE_AT)
            valid = False
        if not (type(tolerance) is int and 1 <= tolerance <= MAX_TOLERANCE):
            problems.add(f"{where}.tolerance_minutes", ROUTINE_TOLERANCE)
            valid = False
        if not (type(usual) is int and 1 <= usual <= DAY_MINUTES):
            problems.add(f"{where}.usual_minutes", ROUTINE_USUAL)
            valid = False
        if on_miss not in ON_MISS:
            problems.add(f"{where}.on_miss", ROUTINE_ON_MISS)
            valid = False
        if (
            valid
            and isinstance(name, str)
            and isinstance(every, int)
            and isinstance(days, list)
            and isinstance(at, str)
            and isinstance(tolerance, int)
            and isinstance(usual, int)
            and isinstance(on_miss, str)
        ):
            found.append(
                RoutineEntry(
                    name.strip(),
                    every,
                    day_names(weekdays_of(days)),
                    at,
                    tolerance,
                    usual,
                    on_miss,
                    str(clock),
                    offset if isinstance(offset, int) else None,
                )
            )
    return tuple(found)


def _channels(value: object, problems: _Problems) -> tuple[ChannelEntry, ...]:
    channels: list[ChannelEntry] = []
    names: set[str] = set()
    for place, entry in _entries(value, "channels", problems):
        _only(entry, _CHANNEL_FIELDS, place, problems)
        fields = {key: item for key, item in entry.items() if key in _CHANNEL_FIELDS}
        fields.setdefault("enabled", True)
        found = channel_problems(fields)
        for field in _CHANNEL_FIELDS:
            if field not in fields:
                found[field] = NEEDED
        name = fields.get("name")
        if "name" not in found and isinstance(name, str):
            name = name.strip()
            if name in names:
                found["name"] = NAME_TAKEN
            names.add(name)
        for field, sentence in found.items():
            problems.add(f"{place}.{field}", sentence)
        if not found:
            channels.append(
                ChannelEntry(
                    str(name),
                    str(fields["kind"]),
                    bool(fields["alerts"]),
                    bool(fields["digest"]),
                    bool(fields["notices"]),
                    bool(fields["enabled"]),
                )
            )
    return tuple(channels)


def _rules(value: object, names: set[str], problems: _Problems) -> tuple[RuleEntry, ...]:
    rules: list[RuleEntry] = []
    for place, entry in _entries(value, "ignore_rules", problems):
        _only(entry, _RULE_FIELDS, place, problems)
        before = len(problems.found)
        kind = entry.get("kind")
        if kind not in _RULE_KINDS:
            problems.add(f"{place}.kind", RULE_KIND)
        note = entry.get("note")
        if note is not None and not isinstance(note, str):
            problems.add(f"{place}.note", NOTE)
        elif isinstance(note, str) and len(note) > MAX_NOTE:
            problems.add(f"{place}.note", NOTE_TOO_LONG)

        host: str | None = None
        stream = entry.get("stream")
        text = entry.get("value")
        named = entry.get("host") is not None, stream is not None
        if kind in ("stream", "title") or (kind == "regex" and all(named)):
            host = _host_name(entry, names, place, problems)
            if not _stream_key(stream):
                problems.add(f"{place}.stream", STREAM_KEY)
        elif kind == "regex" and any(named):
            problems.add(place, RULE_PLACE)

        if kind == "stream":
            if text not in (None, ""):
                problems.add(f"{place}.value", NOT_USED_HERE)
            text = ""
        elif kind == "regex":
            if not isinstance(text, str):
                problems.add(f"{place}.value", EMPTY)
            else:
                try:
                    compile_user_pattern(text)
                except PatternProblem as problem:
                    problems.add(f"{place}.value", str(problem))
        elif kind == "title" and not (
            isinstance(text, str) and 0 < len(text) <= MAX_TITLE and text.isprintable()
        ):
            problems.add(f"{place}.value", TITLE)

        if len(problems.found) == before and kind in _RULE_KINDS and isinstance(text, str):
            rules.append(
                RuleEntry(
                    kind,
                    host,
                    stream if isinstance(stream, str) else None,
                    text,
                    note if isinstance(note, str) else None,
                )
            )
    return tuple(rules)


def _dependencies(
    value: object, names: set[str], problems: _Problems
) -> tuple[DependencyEntry, ...]:
    found: list[DependencyEntry] = []
    seen: set[frozenset[str]] = set()
    entries = _entries(value, "dependencies", problems)
    if len(entries) > dependency_store.MAX_DEPENDENCIES:
        problems.add("dependencies", MANY_DEPENDENCIES)
    for place, entry in entries:
        _only(entry, _DEPENDENCY_FIELDS, place, problems)
        host = _host_name(entry, names, place, problems)
        on = entry.get("on")
        if not isinstance(on, str) or on not in names:
            problems.add(f"{place}.on", UNKNOWN_HOST)
            continue
        if host is None:
            continue
        if host == on:
            problems.add(place, SAME_HOST)
        elif frozenset((host, on)) in seen:
            problems.add(place, DEPENDENCY_TWICE)
        else:
            seen.add(frozenset((host, on)))
            found.append(DependencyEntry(host, on))
    return tuple(found)


def _facts(value: object, names: set[str], problems: _Problems) -> tuple[FactEntry, ...]:
    found: list[FactEntry] = []
    entries = _entries(value, "facts", problems)
    if len(entries) > fact_store.MAX_FACTS:
        problems.add("facts", MANY_FACTS)
    for place, entry in entries:
        _only(entry, _FACT_FIELDS, place, problems)
        before = len(problems.found)
        text = entry.get("text")
        # Checked as the owner's own are, which is why the stored keys are not searched: the
        # hub has none yet when a file is restored into it.
        sentence = fact_store.owner_problem(text) if isinstance(text, str) else fact_store.EMPTY
        if sentence is not None:
            problems.add(f"{place}.text", sentence)
        host: str | None = None
        stream = entry.get("stream")
        if entry.get("host") is not None:
            host = _host_name(entry, names, place, problems)
            if stream is not None and not _stream_key(stream):
                problems.add(f"{place}.stream", STREAM_KEY)
        elif stream is not None:
            problems.add(place, FACT_PLACE)
        if len(problems.found) == before and isinstance(text, str):
            found.append(FactEntry(host, stream if isinstance(stream, str) else None, text))
    return tuple(found)
