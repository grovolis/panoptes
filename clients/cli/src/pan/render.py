"""What pan prints, made safe for a terminal first.

The hub strips control characters from what it sends, but pan does not rely on it: every string
from a hub goes through `clean` before it is printed, so that text from a log can neither move the
cursor, set the window's title, hide a link nor turn the rest of a line around.
"""

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pan import models

# A whole escape sequence, so that its parameters go with it rather than print as text: CSI
# (`ESC [`), OSC (`ESC ]`, up to BEL or ST, or to the end when unterminated), and the two-byte
# rest.
_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]?|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[ -~]?)")
# Controls (C0 and C1 alike), format characters (the bidirectional overrides and isolates, and
# the invisible joiners and marks) and lone surrogates.
_DROPPED = frozenset({"Cc", "Cf", "Cs"})
_BREAKS = frozenset({"Zl", "Zp"})
# A table's cell is cut here, so that one long host name does not push every row off the
# screen. The last column, a title or a log line, is left whole, since it is what was asked for.
CELL = 60


def clean(text: str, *, one_line: bool = True) -> str:
    """`text` with every escape sequence and invisible or control character taken out; line
    breaks become spaces when it is to stay on one line, and are kept otherwise."""
    kept: list[str] = []
    for char in _ESCAPE.sub("", text):
        if char == "\n" and not one_line:
            kept.append(char)
        elif char in "\t\n\r" or unicodedata.category(char) in _BREAKS:
            kept.append(" ")
        elif unicodedata.category(char) not in _DROPPED:
            kept.append(char)
    return "".join(kept)


def cleaned(value: Any) -> Any:
    """A structured result with every string in it, keys included, cleaned, for printing as
    JSON."""
    if isinstance(value, str):
        return clean(value, one_line=False)
    if isinstance(value, dict):
        return {clean(str(key), one_line=False): cleaned(item) for key, item in value.items()}
    if isinstance(value, list):
        return [cleaned(item) for item in value]
    return value


def when(ms: int | None) -> str:
    """A time the hub gave in milliseconds, in this machine's time zone, to the minute."""
    if ms is None:
        return "-"
    try:
        return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError, OverflowError, OSError:
        # Outside the years a date can hold: only a hub that is wrong sends one.
        return "-"


def cell(value: object) -> str:
    text = "-" if value is None else clean(str(value))
    return text if len(text) <= CELL else text[: CELL - 1] + "…"


def table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    """Rows under their headers in columns, the last one left ragged and whole."""
    cells = [
        [cell(value) for value in row[:-1]] + ["-" if row[-1] is None else clean(str(row[-1]))]
        for row in rows
    ]
    widths = [
        max([len(header), *(len(row[i]) for row in cells)]) for i, header in enumerate(headers)
    ]

    def line(values: Sequence[str]) -> str:
        padded = [value.ljust(width) for value, width in zip(values, widths, strict=True)]
        return "  ".join(padded).rstrip()

    return "\n".join([line(list(headers)), *(line(row) for row in cells)])


# --- each result, as a terminal shows it ---------------------------------------------------------


def _severity(value: str | None) -> str:
    return value or "unjudged"


def overview(result: models.Overview) -> str:
    counts = result.by_severity
    said = [
        f"State: {result.state}. Open: {counts.alert} alert, {counts.digest} digest, "
        f"{counts.ignore} ignore, {counts.unjudged} unjudged.",
        f"Last pass: {when(result.last_run_ms)}. Next: {when(result.next_run_ms)}.",
    ]
    if result.top:
        rows = [
            [
                need.reason,
                need.issue_id,
                need.untrusted.host,
                need.untrusted.stream,
                when(need.since_ms),
                need.untrusted.title,
            ]
            for need in result.top
        ]
        said += ["", table(["NEEDS", "ISSUE", "HOST", "STREAM", "SINCE", "TITLE"], rows)]
    if result.hosts:
        rows = [
            [host.id, host.state, host.open, when(host.last_read_ms), host.untrusted.name]
            for host in result.hosts
        ]
        said += ["", table(["HOST", "STATE", "OPEN", "LAST READ", "NAME"], rows)]
    return "\n".join(said)


def issue_list(result: models.IssueList) -> str:
    rows = [
        [
            line.id,
            _severity(line.severity),
            line.status,
            line.untrusted.host,
            line.untrusted.stream,
            when(line.last_seen_ms),
            line.count,
            line.untrusted.title,
        ]
        for line in result.issues
    ]
    headers = ["ID", "SEVERITY", "STATUS", "HOST", "STREAM", "LAST SEEN", "COUNT", "TITLE"]
    said = [table(headers, rows)] if rows else []
    if result.cursor is not None:
        said.append(f"Next page: pan issues --cursor {clean(result.cursor)}")
    return "\n".join(said)


def issue(result: models.IssueDetail) -> str:
    text = result.untrusted
    said = [
        f"Issue {result.id}: {clean(text.title)}",
        f"Host: {clean(text.host)}" + (f", stream: {clean(text.stream)}" if text.stream else ""),
        f"Status: {result.status or '-'}, severity: {_severity(result.severity)}"
        + (", raised by a hard rule" if result.hard_rule else "")
        + (", muted" if result.muted else ""),
        f"Seen {result.count} times, from {when(result.first_seen_ms)} to "
        f"{when(result.last_seen_ms)}.",
    ]
    for label, value in (("Topic", text.topic), ("Summary", text.summary), ("Cause", text.cause)):
        if value:
            said.append(f"{label}: {clean(value)}")
    if result.action:
        said.append(f"Suggested: {result.action}")
    if result.events:
        rows = [[when(event.at_ms), event.type] for event in result.events]
        said += ["", table(["WHEN", "EVENT"], rows)]
    for sample in result.samples:
        said += ["", f"Sample at {when(sample.at_ms)}:", clean(sample.untrusted.text)]
    return "\n".join(said)


def story(result: models.StoryDetail) -> str:
    rows = [
        [
            member.issue_id,
            member.group,
            member.untrusted.host,
            member.untrusted.stream,
            when(member.onset_ms),
            member.untrusted.title,
        ]
        for member in result.members
    ]
    said = [
        f"Story {result.id}: {clean(result.untrusted.title)}",
        f"Began {when(result.began_ms)}.",
    ]
    if result.untrusted.cause:
        said.append(f"Cause: {clean(result.untrusted.cause)}")
    return "\n".join(
        [*said, "", table(["ISSUE", "GROUP", "HOST", "STREAM", "ONSET", "TITLE"], rows)]
    )


def digest(result: models.DigestDetail) -> str:
    said = [
        f"Digest {result.id}, {when(result.period_start_ms)} to {when(result.period_end_ms)}, "
        f"{result.delivered}."
    ]
    if result.untrusted is not None:
        for label, value in (
            ("Broke", result.untrusted.broke),
            ("Still broken", result.untrusted.still_broken),
            ("Can wait", result.untrusted.can_wait),
        ):
            if value:
                said.append(f"{label}: {clean(value)}")
    rows = [
        [
            item.issue_id,
            item.category,
            _severity(item.severity),
            item.count,
            item.untrusted.host,
            item.untrusted.title,
        ]
        for item in result.items
    ]
    if rows:
        said += ["", table(["ISSUE", "CATEGORY", "SEVERITY", "COUNT", "HOST", "TITLE"], rows)]
    return "\n".join(said)


def doctor(result: models.Doctor) -> str:
    rows = [
        [check.status, check.untrusted.name, check.untrusted.summary, check.untrusted.fix]
        for check in result.checks
    ]
    return table(["STATUS", "CHECK", "SUMMARY", "FIX"], rows)


def logs(result: models.Logs) -> str:
    rows = [
        [when(line.last_ms), line.count, line.level, line.became, line.untrusted.text]
        for line in result.lines
    ]
    return table(["LAST", "COUNT", "LEVEL", "BECAME", "LINE"], rows) if rows else ""


def facts(result: models.Facts) -> str:
    rows = [
        [fact.id, fact.scope, fact.untrusted.host or fact.untrusted.stream, fact.untrusted.text]
        for fact in result.facts
    ]
    return table(["ID", "SCOPE", "ABOUT", "FACT"], rows) if rows else ""


def rules(result: models.Rules) -> str:
    rows = [
        [rule.id, rule.kind, rule.untrusted.stream, rule.untrusted.value, rule.untrusted.note]
        for rule in result.rules
    ]
    return table(["ID", "KIND", "STREAM", "VALUE", "NOTE"], rows) if rows else ""


def assessment(result: models.AssessmentPreview) -> str:
    text = result.untrusted
    said = [f"Severity: {result.severity}"]
    if result.model_severity is not None and result.model_severity != result.severity:
        said[0] += f" (the model said {result.model_severity}, before the owner's pins)"
    said.append(f"Summary: {clean(text.summary)}")
    for label, value in (
        ("Topic", text.topic),
        ("Cause", text.cause),
        ("Next step", text.next_step),
    ):
        if value:
            said.append(f"{label}: {clean(value)}")
    if result.action is not None:
        reason = f": {clean(text.action_reason)}" if text.action_reason else ""
        said.append(f"Suggested: {result.action}{reason}")
    return "\n".join(said)


def nothing(_result: models.Result) -> str:
    # An act's summary says all there is.
    return ""
