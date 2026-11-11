"""Decide which events are worth triaging: the ones at or above the level, and the ones that
read badly whatever their level says."""

import re

from panoptes.pipeline.types import Level, LogEvent

# Plenty of software logs a fatal condition at info, or with no level at all. ASCII only: under
# Unicode case folding a dotless i would match `i` and a long s would match `s`. The
# alternatives are plain literals, so a scan is linear in the text.
BAD_PATTERNS = re.compile(
    "|".join(
        (
            r"out\s+of\s+memory",
            r"oom-kill",
            r"killed\s+process",
            r"panic:",
            r"segmentation\s+fault",
            r"segfault",
            r"connection\s+refused",
            r"no\s+space\s+left\s+on\s+device",
            r"read-only\s+file\s+system",
            r"too\s+many\s+open\s+files",
            r"certificate\s+has\s+expired",
            r"certificate\s+verify\s+failed",
            r"database\s+is\s+locked",
            r"Traceback\s+\(most\s+recent\s+call\s+last\)",
        )
    ),
    re.IGNORECASE | re.ASCII,
)


def is_candidate(event: LogEvent, min_level: Level) -> bool:
    # An event with no level is below every minimum: only its text can make it a candidate.
    if event.level is not None and event.level >= min_level:
        return True
    return BAD_PATTERNS.search(event.text) is not None
