import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any

from sqlalchemy import Text, cast, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import settings

logger = logging.getLogger(__name__)

PREFIX = "pipeline."
# Far more than there are fields; it bounds the read if the table is ever filled with junk.
_MAX_ROWS = 1_000
_MAX_KEY_LOGGED = 80
# Keys already reported, so that a run every few minutes does not repeat itself.
_warned_keys: set[str] = set()


@dataclass(frozen=True)
class PipelineSettings:
    interval_seconds: int = 300
    # The value of Level.WARNING, which replaces the bare number once Level exists.
    min_level: int = 30
    first_read_hours: int = 24
    max_events_per_stream: int = 50_000
    max_line_bytes: int = 16_384
    samples_first: int = 3
    samples_recent: int = 3
    escalation_multiple: float = 5.0
    escalation_min_count: int = 10
    resolve_after_hours: int = 24
    learning_days: int = 3
    unhealthy_after_minutes: int = 5
    restart_loop_count: int = 3
    restart_loop_minutes: int = 10
    unreachable_after_minutes: int = 10
    silence_after_hours: int = 3


def _positive_int(value: object) -> int:
    # bool is an int in Python, and JSON `true` must not pass for 1.
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError
    return value


def _level(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValueError
    return value


def _multiple(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(value)
        or value < 1
    ):
        raise ValueError
    return float(value)


_VALIDATORS: dict[str, Callable[[object], Any]] = {
    field.name: _positive_int for field in fields(PipelineSettings)
}
_VALIDATORS["min_level"] = _level
_VALIDATORS["escalation_multiple"] = _multiple


def _warn_once(key: str, reason: str) -> None:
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
        .where(settings.c.key.startswith(PREFIX, autoescape=True))
        .order_by(settings.c.key)
        .limit(_MAX_ROWS)
    )
    chosen: dict[str, Any] = {}
    for key, raw in rows:
        name = key[len(PREFIX) :]
        validate = _VALIDATORS.get(name)
        if validate is None:
            _warn_once(key, "which is not a pipeline setting")
            continue
        try:
            chosen[name] = validate(json.loads(raw))
        except TypeError, ValueError, RecursionError:
            _warn_once(key, "whose value is not valid for it")
    return PipelineSettings(**chosen)


async def set_setting(conn: AsyncConnection, key: str, value: object) -> None:
    statement = insert(settings).values(key=key, value=value)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=[settings.c.key], set_={"value": statement.excluded.value}
        )
    )
