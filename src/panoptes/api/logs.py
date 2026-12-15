"""A stream's recent logs, read from its source when asked, joined into events and redacted.

Nothing read here is stored: the source's own logs are the only copy.
"""

import asyncio
import heapq
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import State

from panoptes.api.params import MAX_ID, path_id, whole_number
from panoptes.pipeline.became import IGNORED, ISSUE, WORTH, Shape, made_of, shape_of
from panoptes.pipeline.clusters import Templates
from panoptes.pipeline.ignore import RuleUse
from panoptes.pipeline.normalise import KEY_BLOCK_LINES, may_be_inside_key, to_events
from panoptes.pipeline.redact import Redactor
from panoptes.pipeline.types import Level, LogEvent, RawLine
from panoptes.sources.base import ContainerGone, LogRead, Source, SourceUnreachable
from panoptes.store.became import Stored, stored_for
from panoptes.store.pipeline import stream_templates
from panoptes.store.secrets import held_secrets
from panoptes.store.settings import get_pipeline_settings
from panoptes.store.views import LogTarget, log_target

NO_SUCH_STREAM = "No such stream."
CONTAINER_GONE = "This stream's container no longer exists."
NOT_READING = "Panoptes is not reading this stream's source now."
TOO_SLOW = "Reading these logs took too long. Choose a shorter range."
TOO_MANY = "Too many log reads at once. Try again in a moment."
NO_LIVE = (
    "Home Assistant's logs cannot be followed live, since many of their lines carry no time. "
    "Refresh to see newer entries."
)
# A live tail reads on by time, which a journal whose lines carry no time of their own cannot
# give: every poll would show its undated lines again.
_NO_LIVE_KINDS = frozenset({"home_assistant"})
# Each read streams from Docker and is parsed on the event loop, so a long range of a busy
# container is bounded in time, and only a few run at once.
READ_DEADLINE_S = 10.0
MAX_READS = 2
SLOT_WAIT_S = 1.0
DEFAULT_WINDOW_MS = 15 * 60_000
MAX_RANGE_MS = 7 * 86_400_000
DEFAULT_LIMIT = 500
MAX_LIMIT = 1_000
MAX_FILTER_CHARS = 200
# The levels the view filters by, each with those it stands for: few lines say Debug or Critical,
# so they are shown with their neighbours rather than offered on their own.
LEVELS: dict[str, frozenset[int]] = {
    "info": frozenset({Level.DEBUG, Level.INFO}),
    "warning": frozenset({Level.WARNING}),
    "error": frozenset({Level.ERROR, Level.CRITICAL}),
}
# Twice the most events a request returns, so that a trace or a filter still fills a page. At the
# line cap below that is 32 MiB of lines, the pipeline's own default budget for one read, held
# once as Docker sent them and once as text, so with the context read about 65 MiB at worst.
READ_LINES = 2_000
# The patterns a read answers, beyond those of the lines it returns: a read of thousands of
# distinct lines would otherwise answer each one twice.
MAX_PATTERNS = 200
_PATTERN = re.compile(r"[0-9a-f]{32}")
# What the owner's regex rules may spend on one read's lines in all. Past it the rest of its lines
# are told without them, which may call a line new that a rule would ignore.
_RULE_BUDGET_S = 0.5
# A longer line is cut for the view however the pipeline's own limit is set, which bounds what
# one request holds.
MAX_LINE_BYTES = 16_384
# Read from before a window's start, so that an event the window starts inside is joined and
# redacted whole before it is left out: a secret on the line after its key, or the body of a
# private key block, would otherwise come back without what makes it one. As many lines as the
# pipeline joins in one key block, and only from the minute before, since a multi-line entry is
# written at once and a live tail asks every few seconds.
CONTEXT_LINES = 128
CONTEXT_NS = 60 * 1_000_000_000
_MS = 1_000_000
# Positions in nanoseconds stay within what SQLite and Docker take as a whole number.
_MAX_MS = MAX_ID // _MS

# The same rules the runner applies before anything is stored, so the view shows no more; the
# hub's own secrets are added as each request reads them.
_REDACTOR = Redactor()

router = APIRouter()


def _sentence(reason: str) -> str:
    return reason[:1].upper() + reason[1:] + "."


def _range(request: Request) -> tuple[int, int | None]:
    """The read's start (exclusive) and end (inclusive), in nanoseconds; no end means now."""
    problem = "{} must be a time in milliseconds."
    from_ms = whole_number(request, "from_ms", 0, _MAX_MS, problem.format("from_ms"))
    to_ms = whole_number(request, "to_ms", 0, _MAX_MS, problem.format("to_ms"))
    end_ms = request.app.state.clock() if to_ms is None else to_ms
    start_ms = end_ms - DEFAULT_WINDOW_MS if from_ms is None else from_ms
    if end_ms < start_ms:
        raise HTTPException(status_code=422, detail="to_ms must not be before from_ms.")
    if end_ms - start_ms > MAX_RANGE_MS:
        raise HTTPException(status_code=422, detail="Choose a range of at most 7 days.")
    until_ns = None if to_ms is None else to_ms * _MS + _MS - 1
    return start_ms * _MS - 1, until_ns


def _levels(request: Request) -> frozenset[int] | None:
    """The levels asked for, as a set of the pipeline's numbers, or None for every line."""
    raw = request.query_params.get("level")
    if raw is None:
        return None
    names = raw.split(",")
    if not all(name in LEVELS for name in names):
        known = ", ".join(LEVELS)
        raise HTTPException(status_code=422, detail=f"level must be among {known}.")
    return frozenset().union(*(LEVELS[name] for name in names))


def _flag(request: Request, name: str) -> bool:
    raw = request.query_params.get(name)
    if raw not in (None, "0", "1"):
        raise HTTPException(status_code=422, detail=f"{name} must be 0 or 1.")
    return raw == "1"


def _new_from(request: Request, since_ns: int, after_ns: int | None) -> int:
    """From when a pattern first seen counts as new: the period's start, which a live tail, read
    on from its position, names with from_ms."""
    if after_ns is None:
        return (since_ns + 1) // _MS
    problem = "from_ms must be a time in milliseconds."
    from_ms = whole_number(request, "from_ms", 0, _MAX_MS, problem)
    return after_ns // _MS if from_ms is None else from_ms


def _stream_events(
    lines: list[RawLine], stderr: bool, max_line_bytes: int, *, drop_first: bool
) -> tuple[list[tuple[LogEvent, bool]], bool]:
    """The events of one output stream, and whether any were left out at a cut."""
    events = list(to_events((line for line in lines if line.stderr == stderr), max_line_bytes))
    skip = 0
    if drop_first and events:
        skip, skipped_lines = 1, 0
        # The body of a private key block joins only after the line that opens it, so lines of
        # a block that began before the cut come out one event each and are passed over too, as
        # far as the pipeline would join a block; ordinary lines can look like a key's body.
        while (
            skip < len(events)
            and skipped_lines + events[skip].lines <= KEY_BLOCK_LINES
            and may_be_inside_key(events[skip].text)
        ):
            skipped_lines += events[skip].lines
            skip += 1
    return [(event, stderr) for event in events[skip:]], skip > 0


@dataclass(frozen=True)
class Line:
    ts_ns: int
    stderr: bool
    level: int | None
    # Redacted, as the pipeline stores and judges it.
    text: str
    shape: Shape
    # As the reader is shown it, which a filter is matched against.
    shown: str


@dataclass(frozen=True)
class StreamRead:
    """The lines a read found, each with what became of it, and what is known of the read."""

    source_id: int
    found: list[Line]
    made: list[dict[str, Any]]
    stored: Stored
    # Where the next tail reads from: past every line read, shown or filtered out.
    position: int
    # Whether the source's read was cut, and whether lines were left out at its cut.
    cut: bool
    skipped: bool
    # Some lines were judged without the owner's pattern rules, which ran out of time.
    rules_cut_short: bool
    # Whether the time allowed for the read's processing ran out before its oldest lines, and how
    # much of it the read spent.
    spent: bool = False
    cpu_used_s: float = 0.0


def _matching(
    lines: list[RawLine],
    max_line_bytes: int,
    query: str,
    *,
    start_ns: int,
    cut: bool,
    target: LogTarget,
    redactor: Redactor = _REDACTOR,
    levels: frozenset[int] | None = None,
    view: Callable[[str], str] | None = None,
    cpu_s: float | None = None,
    templates: Templates | None = None,
) -> tuple[list[Line], bool, bool, float]:
    """Every event that begins after `start_ns`, whose text as shown holds `query` and whose level
    is among `levels` when given, oldest first, each with its fingerprint; whether any were left
    out at a cut; whether `cpu_s` seconds of this thread's time ran out first; and how many it
    spent.

    The text shown is the redacted text passed through `view` when given. Joining the lines into
    events counts against `cpu_s` but is not cut short by it; redacting and showing them is, the
    events being taken from the newest back, so that what time leaves out is the oldest.

    With `cut`, the oldest lines may have lost the start of their event to a cap, so each output
    stream's first event is left out, whatever it holds, and any that could be the rest of a
    private key block after it.
    """
    began = time.thread_time()
    deadline = None if cpu_s is None else began + cpu_s
    # Each output stream is joined on its own, so that a line on stdout cannot split a trace on
    # stderr, as in the pipeline.
    out, out_skipped = _stream_events(lines, False, max_line_bytes, drop_first=cut)
    err, err_skipped = _stream_events(lines, True, max_line_bytes, drop_first=cut)
    wanted = query.casefold()
    found: list[Line] = []
    spent = False
    merged = list(heapq.merge(out, err, key=lambda pair: pair[0].ts_ns))
    for event, stderr in reversed(merged):
        if deadline is not None and time.thread_time() > deadline:
            spent = True
            break
        # Begun before the window, so read only for its context.
        if event.ts_ns <= start_ns:
            continue
        # A line that names no level is in none of them.
        if levels is not None and (event.level is None or int(event.level) not in levels):
            continue
        text = redactor.redact(event.text)
        shown = text if view is None else view(text)
        # On the text as shown, so that a filter cannot find a secret the reader is not shown.
        if wanted and wanted not in shown.casefold():
            continue
        level = None if event.level is None else int(event.level)
        shape = shape_of(target.source_id, target.stream_key, text, templates)
        found.append(Line(event.ts_ns, stderr, level, text, shape, shown))
    found.reverse()
    return found, out_skipped or err_skipped, spent, time.thread_time() - began


def _sampled(picked: list[int], shapes: list[str], limit: int) -> list[int]:
    """Of the positions `picked`, oldest first, at most `limit`: lines of each pattern spread over
    the period from its newest, as many of each as its share of them, and one at least of as many
    patterns as there is room for, the rarest first, so that a line that comes once an hour is not
    lost among the noise."""
    if len(picked) <= limit:
        return picked
    by_pattern: dict[str, list[int]] = {}
    for position in picked:
        by_pattern.setdefault(shapes[position], []).append(position)
    rarest = sorted(by_pattern, key=lambda fp: (len(by_pattern[fp]), -by_pattern[fp][-1]))[:limit]
    share = {
        fp: min(len(by_pattern[fp]), max(1, round(limit * len(by_pattern[fp]) / len(picked))))
        for fp in rarest
    }
    # Rounding up the rare ones may overrun the limit, which the commonest give back.
    over = sum(share.values()) - limit
    for fp in reversed(rarest):
        if over <= 0:
            break
        given = min(over, share[fp] - 1)
        share[fp] -= given
        over -= given
    return sorted(p for fp in rarest for p in _spread(by_pattern[fp], share[fp]))


def _spread(positions: list[int], k: int) -> list[int]:
    """`k` of `positions` spread evenly over them from the newest back, so that a pattern's sample
    shows the whole period rather than its last minutes."""
    n = len(positions)
    # A step under one would take a line twice and leave the oldest out.
    if k >= n:
        return list(positions)
    return [positions[n - 1 - round(j * (n - 1) / k)] for j in range(k)]


def _made(
    found: list[Line], stored: Stored, *, new_from_ms: int
) -> tuple[list[dict[str, Any]], bool]:
    """What became of each line found, and whether some were judged without the owner's pattern
    rules, which ran out of time."""
    use = RuleUse(budget_s=_RULE_BUDGET_S, total_s=_RULE_BUDGET_S)
    made = [made_of(line.shape, line.text, stored, use, new_from_ms=new_from_ms) for line in found]
    return made, use.cut_short


def _judged(
    read: StreamRead,
    limit: int,
    *,
    only: bool = False,
    of_pattern: str | None = None,
    sample: bool = False,
) -> dict[str, Any]:
    """The newest `limit` lines found (or a sample of each pattern) with what became of each, the
    patterns they fold into, and what the page sums up from them."""
    found, made, stored = read.found, read.made, read.stored
    folded: dict[str, dict[str, Any]] = {}
    ignored = 0
    for line, what in zip(found, made, strict=True):
        ignored += what["kind"] == IGNORED
        fp = line.shape.fingerprint
        pattern = folded.get(fp)
        if pattern is None:
            pattern = folded[fp] = {
                "fingerprint": fp,
                "text": line.shape.title,
                "level": line.level,
                "lines": 0,
                "first_seen_ms": stored.first_seen_ms.get(fp),
            }
        pattern["lines"] += 1
        if line.level is not None and (pattern["level"] is None or line.level > pattern["level"]):
            pattern["level"] = line.level
        # The newest line's, which is what the pattern is now.
        pattern["last_ms"] = line.ts_ns // _MS
        pattern["made"] = what
    picked = [
        i
        for i, what in enumerate(made)
        if (not only or what["kind"] in WORTH)
        and (of_pattern is None or found[i].shape.fingerprint == of_pattern)
    ]
    if sample:
        kept = _sampled(picked, [line.shape.fingerprint for line in found], limit)
    else:
        kept = picked[-limit:]
    events = [
        {
            "ts_ns": str(found[i].ts_ns),
            "stderr": found[i].stderr,
            "level": found[i].level,
            "text": found[i].text,
            "pattern": found[i].shape.fingerprint,
            "made": made[i],
        }
        for i in kept
    ]
    shown = {event["pattern"] for event in events}
    # Those worth a look first, then the commonest, and every one a shown line is of.
    order = sorted(
        folded.values(), key=lambda p: (p["made"]["kind"] not in WORTH, -p["lines"], p["text"])
    )
    patterns = [p for n, p in enumerate(order) if n < MAX_PATTERNS or p["fingerprint"] in shown]
    named = [p["made"] for p in patterns] + made
    rules = {what["rule"] for what in named if "rule" in what}
    issues = {what["issue"] for what in named if "issue" in what}
    by_id = {issue.id: issue for issue in stored.issues.values()}
    return {
        "events": events,
        "matched": len(picked),
        "limited": len(kept) < len(picked),
        "rules_cut_short": read.rules_cut_short,
        "patterns": patterns,
        "fold": {
            "lines": len(found),
            "patterns": len(folded),
            "in_issue": sum(p["made"]["kind"] == ISSUE for p in folded.values()),
            "ignored": ignored,
        },
        "rules": {str(r): {"note": stored.notes.get(r)} for r in sorted(rules)},
        "issues": {
            str(i): {
                "name": by_id[i].name,
                "level": by_id[i].level,
                "needs": by_id[i].needs,
            }
            for i in sorted(issues)
        },
    }


async def _redactor(state: State) -> Redactor:
    async with state.engine.connect() as conn:
        held = await held_secrets(conn, state.box)
    return Redactor(literals=held.whole, token_literals=held.parts)


# Why a read was refused, for a caller that answers in words of its own.
Refused = Literal["no_stream", "no_live", "gone", "no_logs", "not_reading", "busy", "slow", "down"]


class LogsRefused(Exception):
    """A read refused, with the status and sentence the logs view answers it with."""

    def __init__(self, reason: Refused, status: int, detail: str) -> None:
        super().__init__(detail)
        self.reason: Refused = reason
        self.status = status
        self.detail = detail


async def _read(
    source: Source, container_id: str, since_ns: int, until_ns: int | None, tail: int, size: int
) -> LogRead:
    try:
        return await source.read_logs(
            container_id, since_ns=since_ns, until_ns=until_ns, tail=tail, max_line_bytes=size
        )
    except ContainerGone:
        raise LogsRefused("gone", 404, CONTAINER_GONE) from None
    except SourceUnreachable as exc:
        raise LogsRefused("down", 503, str(exc)) from None


async def _window_and_context(
    source: Source, container_id: str, since_ns: int, until_ns: int | None, line_bytes: int
) -> tuple[LogRead, LogRead | None]:
    window = await _read(source, container_id, since_ns, until_ns, READ_LINES, line_bytes)
    # A read that may have been cut kept only the newest lines, and its oldest may be the middle
    # of an event; lines from before the window would not join on to them, so none are read.
    if window.cut:
        return window, None
    context = await _read(
        source, container_id, since_ns - CONTEXT_NS, since_ns, CONTEXT_LINES, line_bytes
    )
    return window, context


async def read_stream(
    state: State,
    stream_id: int,
    *,
    since_ns: int,
    until_ns: int | None,
    query: str = "",
    levels: frozenset[int] | None = None,
    new_from_ms: int,
    live: bool = False,
    view: Callable[[str], str] | None = None,
    cpu_s: float | None = None,
    page: bool = True,
) -> StreamRead:
    """A stream's lines from its source, joined, redacted, matched and judged, for the logs view
    and for an assistant alike; refused with `LogsRefused`. For the page it takes one of the
    page's two read slots while it reads; an assistant's read passes `page=False` and is bounded
    by programs' own slots instead, so that assistants can never refuse the owner. `view` is the
    text as the reader is shown it, which `query` is matched against; `cpu_s` is what joining,
    redacting and showing may spend of the worker thread's time, joining being counted but not cut
    short."""
    async with state.engine.connect() as conn:
        target = await log_target(conn, stream_id)
        line_bytes = min((await get_pipeline_settings(conn)).max_line_bytes, MAX_LINE_BYTES)
        templates = Templates(await stream_templates(conn, stream_id))
    if target is None:
        raise LogsRefused("no_stream", 404, NO_SUCH_STREAM)
    if live and target.source_kind in _NO_LIVE_KINDS:
        raise LogsRefused("no_live", 422, NO_LIVE)
    if target.gone:
        raise LogsRefused("gone", 404, CONTAINER_GONE)
    if target.no_logs is not None:
        raise LogsRefused("no_logs", 409, _sentence(target.no_logs))
    source: Source | None = state.sources.get(target.source_id)
    # One turned off during a pass stays open here until the pass ends.
    if source is None or not target.enabled:
        raise LogsRefused("not_reading", 503, NOT_READING)
    slots: asyncio.Semaphore | None = state.log_reads if page else None
    if slots is not None:
        try:
            async with asyncio.timeout(SLOT_WAIT_S):
                await slots.acquire()
        except TimeoutError:
            raise LogsRefused("busy", 503, TOO_MANY) from None
    try:
        async with asyncio.timeout(READ_DEADLINE_S):
            window, context = await _window_and_context(
                source, target.container_id, since_ns, until_ns, line_bytes
            )
    except TimeoutError:
        raise LogsRefused("slow", 503, TOO_SLOW) from None
    finally:
        if slots is not None:
            slots.release()
    lines = window.lines
    joined = lines if context is None else context.lines + lines
    cut = window.cut or (context is not None and context.cut)
    # Joining, redacting and fingerprinting a full read takes long enough to hold up other
    # requests.
    found, skipped, spent, used = await asyncio.to_thread(
        _matching,
        joined,
        line_bytes,
        query,
        start_ns=since_ns,
        cut=cut,
        target=target,
        redactor=await _redactor(state),
        levels=levels,
        view=view,
        cpu_s=cpu_s,
        templates=templates,
    )
    async with state.engine.connect() as conn:
        stored = await stored_for(
            conn, stream_id, {line.shape.fingerprint for line in found}, state.clock()
        )
    made, rules_cut_short = await asyncio.to_thread(_made, found, stored, new_from_ms=new_from_ms)
    position = max(
        (line.ts_ns for line in lines), default=since_ns if until_ns is None else until_ns
    )
    return StreamRead(
        target.source_id,
        found,
        made,
        stored,
        position,
        cut,
        skipped,
        rules_cut_short,
        spent,
        used,
    )


@router.get("/api/streams/{stream_id}/logs")
async def stream_logs(request: Request, stream_id: str) -> JSONResponse:
    wanted = path_id(stream_id, NO_SUCH_STREAM)
    after_ns = whole_number(
        request, "after_ns", 0, MAX_ID, "after_ns must be a position in nanoseconds."
    )
    if after_ns is not None:
        now_ns = request.app.state.clock() * _MS
        if abs(now_ns - after_ns) > MAX_RANGE_MS * _MS:
            raise HTTPException(
                status_code=422, detail="after_ns must be within 7 days of the hub's clock."
            )
    # A live tail reads on from its position, whatever range the page last asked for.
    since_ns, until_ns = (after_ns, None) if after_ns is not None else _range(request)
    limit = whole_number(
        request, "limit", 1, MAX_LIMIT, f"limit must be a whole number from 1 to {MAX_LIMIT}."
    )
    query = request.query_params.get("q", "")
    if len(query) > MAX_FILTER_CHARS:
        raise HTTPException(
            status_code=422, detail=f"Keep the filter to {MAX_FILTER_CHARS} characters."
        )
    levels = _levels(request)
    new_from_ms = _new_from(request, since_ns, after_ns)
    pattern = request.query_params.get("pattern")
    if pattern is not None and _PATTERN.fullmatch(pattern) is None:
        raise HTTPException(status_code=422, detail="pattern must be a pattern's fingerprint.")
    try:
        read = await read_stream(
            request.app.state,
            wanted,
            since_ns=since_ns,
            until_ns=until_ns,
            query=query,
            levels=levels,
            new_from_ms=new_from_ms,
            live=after_ns is not None,
        )
    except LogsRefused as refused:
        raise HTTPException(status_code=refused.status, detail=refused.detail) from None
    judged = await asyncio.to_thread(
        _judged,
        read,
        DEFAULT_LIMIT if limit is None else limit,
        only=_flag(request, "only"),
        of_pattern=pattern,
        sample=_flag(request, "sample"),
    )
    skipped, cut, position = read.skipped, read.cut, read.position
    return JSONResponse(
        {
            "events": judged["events"],
            "truncated": judged["limited"] or skipped or cut,
            "until_ns": str(position),
            # Of the lines read, which a cut read leaves short of the range.
            "matched": judged["matched"],
            "cut": cut,
            "patterns": judged["patterns"],
            "fold": judged["fold"],
            "rules": judged["rules"],
            "issues": judged["issues"],
            # Some lines were judged without the owner's pattern rules, which ran out of time.
            "rules_cut_short": judged["rules_cut_short"],
        }
    )
