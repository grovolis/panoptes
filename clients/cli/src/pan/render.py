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
        rows = [[when(event.at_ms), event.type, _verdict(event)] for event in result.events]
        said += ["", table(["WHEN", "EVENT", "WHAT"], rows)]
    for sample in result.samples:
        said += ["", f"Sample at {when(sample.at_ms)}:", clean(sample.untrusted.text)]
    return "\n".join(said)


def _verdict(event: models.IssueEvent) -> str:
    """A verdict's severities, the model that gave it and its words, on one line."""
    parts = []
    if event.severity is not None:
        moved = f"{event.before} -> " if event.before is not None else ""
        parts.append(moved + event.severity)
    if event.untrusted is not None:
        parts += [clean(text) for text in (event.untrusted.model, event.untrusted.reason) if text]
    return ", ".join(parts) or "-"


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


def stream_list(result: models.StreamList) -> str:
    rows = [
        [
            line.id,
            line.host_id,
            line.untrusted.host,
            line.open,
            "gone"
            if line.gone
            else "no logs"
            if line.no_logs
            else "ignored"
            if line.ignored
            else "",
            when(line.last_line_ms),
            line.untrusted.stream,
        ]
        for line in result.streams
    ]
    headers = ["ID", "HOST ID", "HOST", "OPEN", "STATE", "LAST LINE", "STREAM"]
    return _paged(table(headers, rows) if rows else "", result.cursor, "streams")


def story_list(result: models.StoryList) -> str:
    rows = [
        [
            line.id,
            when(line.began_ms),
            "over" if line.resolved_ms is not None else line.group or "-",
            line.members,
            line.untrusted.title,
        ]
        for line in result.stories
    ]
    text = table(["ID", "BEGAN", "STATE", "MEMBERS", "TITLE"], rows) if rows else ""
    return _paged(text, result.cursor, "stories")


def digest_list(result: models.DigestList) -> str:
    rows = [
        [line.id, when(line.period_end_ms), line.digest_kind, line.delivered, line.items]
        for line in result.digests
    ]
    text = table(["ID", "ENDED", "KIND", "DELIVERED", "ITEMS"], rows) if rows else ""
    return _paged(text, result.cursor, "digests")


def watch_list(result: models.WatchList) -> str:
    rows = [
        [
            line.id,
            line.scope.replace("_", " on "),
            line.untrusted.host or "every host",
            line.loud,
            line.cadence
            if line.every_minutes is None
            else f"{line.cadence} {line.every_minutes} min",
            line.matched,
            line.alerted_anyway,
            line.untrusted.title or line.untrusted.stream,
        ]
        for line in result.watches
    ]
    headers = ["ID", "ON", "HOST", "LOUD", "WHEN", "MATCHED", "ANYWAY", "WHAT"]
    return _paged(table(headers, rows) if rows else "", result.cursor, "watches")


def timeline(result: models.TimelineList) -> str:
    rows = [
        [
            when(line.at_ms),
            line.kind.replace("_", " "),
            line.untrusted.host,
            line.untrusted.stream or "-",
            line.issue_id or "-",
            line.untrusted.title
            or line.untrusted.detail
            or ("" if line.times_usual is None else f"{line.times_usual} times the usual lines"),
        ]
        for line in result.events
    ]
    headers = ["AT", "WHAT", "HOST", "STREAM", "ISSUE", "TITLE"]
    return _paged(table(headers, rows) if rows else "", result.cursor, "events")


def _paged(text: str, cursor: str | None, kind: str) -> str:
    if cursor is None:
        return text
    return "\n".join([text, f"Next page: pan list {kind} --cursor {clean(cursor)}"])


def stats(result: models.Stats) -> str:
    said = [f"From {clean(result.first_day)}, {result.days} days: new issues each day "]
    said[0] += " ".join(str(count) for count in result.issues) + "."
    if result.streams:
        rows = [
            [
                line.stream_id,
                line.untrusted.host,
                " ".join(str(count) for count in line.issues),
                " ".join(str(count) for count in line.lines),
                line.untrusted.stream,
            ]
            for line in result.streams
        ]
        said += ["", table(["STREAM", "HOST", "NEW ISSUES", "LINES", "NAME"], rows)]
    if result.templates:
        rows = [
            [line.issue_id, line.seen, _severity(line.severity), line.untrusted.title]
            for line in result.templates
        ]
        said += ["", table(["ISSUE", "SEEN", "SEVERITY", "TEMPLATE"], rows)]
    use = result.model
    said += [
        "",
        f"Model: {use.calls} calls, {use.failed} failed, {use.input_tokens} tokens in, "
        f"{use.output_tokens} out, ${use.cost_micro / 1_000_000:.2f}.",
    ]
    return "\n".join(said)
