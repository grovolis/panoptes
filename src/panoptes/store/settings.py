import dataclasses
import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from sqlalchemy import Text, cast, false, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import settings
from panoptes.pipeline.types import Level

logger = logging.getLogger(__name__)

PREFIX = "pipeline."
_PREFIX_END = PREFIX[:-1] + chr(ord(PREFIX[-1]) + 1)
# Far more than there are fields; it bounds the read if the table is ever filled with junk.
_MAX_ROWS = 1_000
_MAX_KEY_LOGGED = 80
# Keys already reported, so that a run every few minutes does not repeat itself.
_warned_keys: set[str] = set()


@dataclass(frozen=True)
class PipelineSettings:
    interval_seconds: int = 300
    min_level: Level = Level.WARNING
    first_read_hours: int = 24
    max_events_per_stream: int = 50_000
    max_line_bytes: int = 16_384
    # The cleaned text one stream may hand the pipeline in a run, whatever its line count.
    max_batch_bytes: int = 33_554_432
    samples_first: int = 3
    samples_recent: int = 3
    escalation_multiple: float = 5.0
    escalation_min_count: int = 10
    resolve_after_hours: int = 24
    unhealthy_after_minutes: int = 5
    restart_loop_count: int = 3
    restart_loop_minutes: int = 10
    unreachable_after_minutes: int = 10
    silence_after_hours: int = 3
    # What one run may add for one stream: new issues, and rows in the pattern index.
    max_new_issues_per_stream_run: int = 50
    max_patterns_per_stream: int = 5_000
    # What one pass may send to the model: problems in all, and samples of each.
    triage_max_groups: int = 25
    triage_samples: int = 3
    # Problems below this level are counted in the digest without being sent.
    triage_min_level: Level = Level.WARNING
    # Whether an event of a pattern its stream has never logged is sent, whatever its level.
    triage_first_sightings: bool = False
    # The lines kept on either side of each sample, sent with it.
    triage_context_lines: int = 0
    # The journal entries a Home Assistant stream read for the first time starts with.
    first_read_entries: int = 500
    # The Home Assistant label, by name or id, of a device that is expected to be offline.
    ha_expected_offline_label: str = "expected_offline"
    # How long the nightly housekeeping keeps what it prunes (see store/housekeeping.py).
    keep_runs_days: int = 90
    keep_resolved_days: int = 90
    keep_digests_days: int = 365
    keep_placeholders_days: int = 180
    # How long a stream whose container is gone is remembered before housekeeping forgets it.
    keep_gone_days: int = 7


# The lowest and highest value accepted for each setting, inclusive. A stored value outside them
# is ignored. The ceilings are what keeps later arithmetic safe: hours and minutes become
# milliseconds, which must stay far inside a 64-bit integer, and counts bound loops and memory.
_BOUNDS: dict[str, tuple[int, int]] = {
    "interval_seconds": (30, 86_400),
    "min_level": (Level.DEBUG, Level.CRITICAL),
    "first_read_hours": (1, 8_760),
    "max_events_per_stream": (1, 1_000_000),
    "max_line_bytes": (1, 1_048_576),
    "max_batch_bytes": (1_048_576, 268_435_456),
    "samples_first": (1, 100),
    "samples_recent": (1, 100),
    "escalation_multiple": (1, 1_000),
    "escalation_min_count": (1, 1_000_000),
    "resolve_after_hours": (1, 8_760),
    "unhealthy_after_minutes": (1, 10_080),
    "restart_loop_count": (1, 1_000),
    "restart_loop_minutes": (1, 10_080),
    "unreachable_after_minutes": (1, 10_080),
    "silence_after_hours": (1, 8_760),
    "max_new_issues_per_stream_run": (1, 1_000),
    "max_patterns_per_stream": (100, 100_000),
    "triage_max_groups": (1, 200),
    "triage_samples": (1, 20),
    "triage_min_level": (Level.DEBUG, Level.CRITICAL),
    "triage_context_lines": (0, 5),
    "first_read_entries": (50, 5_000),
    # A week at least, since the baseline reads the last seven days of stream hours. The silence
    # check reads older ones, the hours before a stream went quiet, which housekeeping spares.
    "keep_runs_days": (7, 3_650),
    "keep_resolved_days": (7, 3_650),
    "keep_digests_days": (30, 3_650),
    "keep_placeholders_days": (30, 3_650),
    # Housekeeping runs once a night, so no period under a day could be kept to.
    "keep_gone_days": (1, 365),
}
_BOOLEANS = frozenset({"triage_first_sightings"})
# The shortest and longest text accepted for each setting that is text, in characters.
_TEXTS: dict[str, tuple[int, int]] = {"ha_expected_offline_label": (1, 60)}
_LEVELS = frozenset({"min_level", "triage_min_level"})
_DEFAULTS = PipelineSettings()

Volume = Literal["frugal", "balanced", "thorough", "custom"]


def _preset(**values: int | float | bool) -> Mapping[str, int | float | bool]:
    return MappingProxyType(values)


# What each volume preset sets; every other setting is left as it is.
VOLUME_PRESETS: Mapping[str, Mapping[str, int | float | bool]] = MappingProxyType(
    {
        "frugal": _preset(
            interval_seconds=900,
            triage_min_level=int(Level.ERROR),
            triage_samples=1,
            samples_first=3,
            samples_recent=3,
            escalation_multiple=10.0,
            triage_max_groups=10,
            triage_first_sightings=False,
            triage_context_lines=0,
        ),
        "balanced": _preset(
            interval_seconds=300,
            triage_min_level=int(Level.WARNING),
            triage_samples=3,
            samples_first=3,
            samples_recent=3,
            escalation_multiple=5.0,
            triage_max_groups=25,
            triage_first_sightings=False,
            triage_context_lines=0,
        ),
        "thorough": _preset(
            interval_seconds=300,
            triage_min_level=int(Level.WARNING),
            triage_samples=10,
            samples_first=5,
            samples_recent=5,
            escalation_multiple=3.0,
            triage_max_groups=50,
            triage_first_sightings=True,
            triage_context_lines=2,
        ),
    }
)


_PRESET_NAMES: tuple[Volume, ...] = ("frugal", "balanced", "thorough")


def volume_of(settings: PipelineSettings) -> Volume:
    """The preset whose every value the settings hold, or custom."""
    for name in _PRESET_NAMES:
        values = VOLUME_PRESETS[name]
        if all(_same(getattr(settings, key), value) for key, value in values.items()):
            return name
    return "custom"


def _same(held: object, wanted: object) -> bool:
    # False equals 0 in Python, which must not make a count look like a switch.
    return isinstance(held, bool) is isinstance(wanted, bool) and held == wanted


def _validated(name: str, value: object) -> int | float | bool | str | Level:
    if name in _BOOLEANS:
        if not isinstance(value, bool):
            raise ValueError
        return value
    if name in _TEXTS:
        shortest, longest = _TEXTS[name]
        if not isinstance(value, str):
            raise ValueError
        # Spaces around a label's name would match no label.
        value = value.strip()
        if not shortest <= len(value) <= longest or not value.isprintable():
            raise ValueError
        return value
    low, high = _BOUNDS[name]
    wants_float = isinstance(getattr(_DEFAULTS, name), float)
    # bool is an int in Python, and JSON `true` must not pass for 1.
    if isinstance(value, bool) or not isinstance(value, int | float if wants_float else int):
        raise ValueError
    # The range first: an integer too large for a float would make isfinite raise OverflowError.
    if not low <= value <= high or not math.isfinite(value):
        raise ValueError
    if name in _LEVELS:
        # Raises ValueError for a number between two levels, which is as good as out of range.
        return Level(value)
    return float(value) if wants_float else value


def warn_once(key: str, reason: str) -> None:
    if key in _warned_keys:
        return
    _warned_keys.add(key)
    # Only the key is named: a stored value is not trusted to be harmless in a log.
    logger.warning(
        "Ignoring the stored setting %s, %s. The default is used.",
        ascii(key[:_MAX_KEY_LOGGED]),
        reason,
    )


async def get_pipeline_settings(conn: AsyncConnection) -> PipelineSettings:
    # Read as text, so that a row which is not valid JSON is ignored like any other bad row. The
    # cast matters: a JSON column has numeric affinity, so SQLite hands back 900 as a number.
    rows = await conn.execute(
        select(settings.c.key, cast(settings.c.value, Text))
        # A range on the key, which its index answers, and which matches case as LIKE would not:
        # every key that starts with the prefix sorts between it and the prefix with its last
        # character's successor.
        .where(settings.c.key >= PREFIX, settings.c.key < _PREFIX_END)
        .order_by(settings.c.key)
        .limit(_MAX_ROWS)
    )
    chosen: dict[str, Any] = {}
    for key, raw in rows:
        name = key[len(PREFIX) :]
        if not _is_setting(name):
            warn_once(key, "which is not a pipeline setting")
            continue
        try:
            chosen[name] = _validated(name, json.loads(raw))
        except TypeError, ValueError, RecursionError:
            warn_once(key, "whose value is not valid for it")
    return PipelineSettings(**chosen)


def _is_setting(name: str) -> bool:
    return name in _BOUNDS or name in _BOOLEANS or name in _TEXTS


async def set_setting(conn: AsyncConnection, key: str, value: object) -> None:
    statement = insert(settings).values(key=key, value=value)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[settings.c.key], set_={"value": statement.excluded.value}
        )
    )


async def lock_settings(conn: AsyncConnection) -> None:
    """Take SQLite's write lock for the caller's transaction, before it reads a row it will write
    back changed. The driver begins a transaction only at the first write, so what is read before
    one may be old by the time it is written back, undoing what another request changed meanwhile.
    A write that matches no row is enough, and does nothing more in a transaction that holds the
    lock already."""
    await conn.execute(update(settings).where(false()).values(key=settings.c.key))


class InvalidSettings(ValueError):
    """Settings that were refused, each field with one sentence saying what it must be. The
    value itself is never repeated, since a caller may have passed it on from anywhere."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(
            "Some settings are not valid: "
            + ", ".join(ascii(name[:_MAX_KEY_LOGGED]) for name in fields)
        )
        self.fields = fields


def pipeline_bounds() -> dict[str, tuple[int, int]]:
    """The numbers' bounds; a switch has none."""
    return dict(_BOUNDS)


def pipeline_lengths() -> dict[str, tuple[int, int]]:
    """The shortest and longest value of each setting that is text."""
    return dict(_TEXTS)


def pipeline_defaults() -> dict[str, int | float | bool | str]:
    # A level as its number, which is what is stored and what a client sends back.
    return {
        name: int(value) if isinstance(value, Level) else value
        for name, value in dataclasses.asdict(_DEFAULTS).items()
    }


def _requirement(name: str) -> str:
    if name in _BOOLEANS:
        return "Must be true or false."
    if name in _TEXTS:
        shortest, longest = _TEXTS[name]
        return f"Must be text of {shortest} to {longest} characters."
    if name in _LEVELS:
        numbers = [str(int(level)) for level in Level]
        return f"Must be one of {', '.join(numbers[:-1])} or {numbers[-1]}."
    low, high = _BOUNDS[name]
    kind = "a number" if isinstance(getattr(_DEFAULTS, name), float) else "a whole number"
    return f"Must be {kind} from {low} to {high}."


def _check_pipeline(
    values: Mapping[str, object],
) -> tuple[dict[str, int | float | bool | str], dict[str, str]]:
    problems: dict[str, str] = {}
    checked: dict[str, int | float | bool | str] = {}
    for name, value in values.items():
        if not _is_setting(name):
            problems[name] = "Not a setting."
            continue
        try:
            checked[name] = _validated(name, value)
        except ValueError:
            problems[name] = _requirement(name)
    return checked, problems


def pipeline_problems(values: Mapping[str, object]) -> dict[str, str]:
    """What is wrong with these pipeline settings, each name with its sentence and never its
    value; empty when every one passes. A configuration file is held to the same checks as the
    settings page."""
    return _check_pipeline(values)[1]


async def set_pipeline_settings(conn: AsyncConnection, values: Mapping[str, object]) -> None:
    """Write pipeline settings, all or none. Only names that `_BOUNDS`, `_BOOLEANS` or `_TEXTS`
    list are accepted, which is what keeps every other row of the table, the run lease among them,
    out of reach."""
    checked, problems = _check_pipeline(values)
    if problems:
        raise InvalidSettings(problems)
    for name, value in checked.items():
        await set_setting(conn, PREFIX + name, int(value) if isinstance(value, Level) else value)
