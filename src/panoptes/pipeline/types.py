from dataclasses import dataclass
from enum import IntEnum


class Level(IntEnum):
    # Spaced like the standard library's levels, so a stored number stays meaningful.
    DEBUG = 10
    INFO = 20
    WARNING = 30
    ERROR = 40
    CRITICAL = 50


@dataclass(frozen=True, slots=True)
class RawLine:
    ts_ns: int
    text: str
    stderr: bool = False


@dataclass(frozen=True, slots=True)
class LogEvent:
    # The time of the event's first line; `text` is its lines joined with "\n".
    ts_ns: int
    text: str
    level: Level | None
    lines: int
