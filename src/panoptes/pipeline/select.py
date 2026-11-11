"""Decide which events are worth triaging: the ones at or above the level, and the ones that
read badly whatever their level says."""

import re

from panoptes.pipeline.types import Level, LogEvent

# Plenty of software logs a fatal condition at info, or with no level at all. ASCII only: under
# Unicode case folding a dotless i would match `i` and a long s would match `s`. The
# alternatives are literals with runs of spaces, so a scan is linear in the text.
# A phrase starts at a word (`gopanic:` is not `panic:`) and spaces may be non-breaking, which
# some loggers write. `OutOfMemoryError` is out of memory too.
_SPACE = r"[\s\xa0]+"
BAD_PATTERNS = re.compile(
    r"\b(?:"
    + "|".join(
        (
            rf"out(?:{_SPACE})?of(?:{_SPACE})?memory",
            r"oom-kill",
            rf"killed{_SPACE}process(?![\w-])",
            r"panic:",
            rf"segmentation{_SPACE}fault",
            r"segfault",
            rf"connection{_SPACE}refused",
            rf"no{_SPACE}space{_SPACE}left{_SPACE}on{_SPACE}device",
            rf"read-only{_SPACE}file{_SPACE}system",
            rf"too{_SPACE}many{_SPACE}open{_SPACE}files",
            rf"certificate{_SPACE}has{_SPACE}expired",
            rf"certificate{_SPACE}verify{_SPACE}failed",
            rf"database{_SPACE}is{_SPACE}locked",
            rf"Traceback{_SPACE}\(most{_SPACE}recent{_SPACE}call{_SPACE}last\)",
        )
    )
    + ")",
    re.IGNORECASE | re.ASCII,
)


def is_candidate(event: LogEvent, min_level: Level) -> bool:
    # An event with no level is below every minimum: only its text can make it a candidate.
    if event.level is not None and event.level >= min_level:
        return True
    return BAD_PATTERNS.search(event.text) is not None
