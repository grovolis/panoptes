"""Two reads under `read`. `list` finds what the others take, the streams, stories and digests by
id, since `read_logs` and the filters take a stream's id that was otherwise found only through an
issue; and it reads the timeline's events, around an issue or a time, and the owner's watches,
which are kinds of it and not tools of their own since every client pays for the tool list on
every turn. `stats` gives the hub's figures over a few days, which tell where the issues come from
and what judging them cost.

Each reads through `store/assistant.py` and answers with a model of the contract, bounding what
it reads before the server presents it.
"""

import re
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Annotated, Any, Literal, cast

from pydantic import Field, StrictInt, StrictStr, ValidationInfo, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.auth.grants import Scope
from panoptes.mcp.models import (
    DigestLine,
    DigestList,
    IssueStatus,
    ModelUse,
    Place,
    Refusal,
    Result,
    Stats,
    StoryLine,
    StoryLineText,
    StoryList,
    StreamDays,
    StreamLine,
    StreamList,
    StreamText,
    TemplateLine,
    TemplateText,
    TimelineLine,
    TimelineList,
    TimelineText,
    VerdictSplit,
    WatchLine,
    WatchList,
    WatchText,
)
from panoptes.mcp.present import LIST_BYTES
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.mcp.tools.read import (
    ID_SCHEMA,
    MAX_STORY_HOSTS,
    READ_ONLY,
    Id,
    ReadArguments,
    choice,
    hub_zone,
    iso,
    known,
    parse_cursor,
)
from panoptes.store import assistant
from panoptes.store import digests as store_digests
from panoptes.store import watches as store_watches
from panoptes.store.events import DAY_MS, HOUR_MS, Cursor, Event, kept_since, read_events
from panoptes.store.stories import read_stories

__all__ = ["LIST_TOOLS"]

DEFAULT_LIST = 20
MAX_LIST = 50
DEFAULT_DAYS = 7
MAX_DAYS = 30
TEMPLATES = 10
STREAMS = 15
# What an event's window holds either side of what it is around, and how far back the newest are
# read when it is around nothing.
AROUND_MS = HOUR_MS
BACK_MS = 7 * DAY_MS
_MAX_MS = 10**15
_MS = r"(0|[1-9][0-9]{0,14})"
# An event's cursor: its window, then the time of the last one given and how many of that
# millisecond were. The window is fixed in it, so an issue that comes back does not move it.
_WINDOW = re.compile(rf"{_MS}\.{_MS}\.{_MS}\.([1-9][0-9]{{0,5}})")


def _window_of(cursor: str) -> tuple[int, int, Cursor] | None:
    found = _WINDOW.fullmatch(cursor)
    if found is None:
        return None
    start, end, last, given = (int(part) for part in found.groups())
    return (start, end, Cursor(last, given)) if start <= last <= end else None


class ListArguments(ReadArguments):
    kind: Literal["streams", "stories", "digests", "watches", "events"]
    # Streams, watches and events only: those of one host.
    host: Id | None = None
    # Events only: those around when an issue last began, or around a time.
    issue: Id | None = None
    at: Annotated[StrictInt, Field(ge=0, le=_MAX_MS)] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_LIST)] = DEFAULT_LIST
    cursor: StrictStr | None = None

    @field_validator("host")
    @classmethod
    def _host_of_streams(cls, value: int | None, info: ValidationInfo) -> int | None:
        if value is not None and info.data.get("kind") not in ("streams", "watches", "events"):
            raise ValueError("host")
        return value

    @field_validator("issue", "at")
    @classmethod
    def _around_events(cls, value: int | None, info: ValidationInfo) -> int | None:
        # One or the other: an issue's own time is what `at` would be.
        if value is not None and (
            info.data.get("kind") != "events" or info.data.get("issue") is not None
        ):
            raise ValueError(info.field_name)
        return value

    @field_validator("cursor")
    @classmethod
    def _cursor_fits_kind(cls, value: str | None, info: ValidationInfo) -> str | None:
        # A stream's cursor is its host's id and its own; an event's, its window and where in it
        # the last given stands; any other's, its id.
        if info.data.get("kind") == "events":
            if value is not None and _window_of(value) is None:
                raise ValueError("cursor")
            return value
        sort = "count" if info.data.get("kind") == "streams" else "newest"
        if value is not None and parse_cursor(sort, value) is None:
            raise ValueError("cursor")
        return value


def _event_line(event: Event, call: ToolCall) -> TimelineLine | None:
    kind = known(event.kind, choice(TimelineLine, "kind"))
    if kind is None:
        return None
    detail = None
    if event.service is not None:
        detail = event.service.to or event.service.image
    elif event.window is not None:
        detail = event.window.words
        # Its words may name a host other than the one it is listed by.
        call.names.extend(told.host.name for told in event.window.events)
    issue_id = None
    if event.issue is not None:
        issue_id = event.issue.id
    elif event.host is not None:
        issue_id = event.host.issue_id
    return TimelineLine(
        kind=kind,
        at_ms=event.at_ms,
        until_ms=event.until_ms,
        host_id=event.source.id,
        stream_id=None if event.stream is None else event.stream.id,
        issue_id=issue_id,
        more_issues=0 if event.alert is None else event.alert.more,
        resolved_by=known(
            None if event.issue is None else event.issue.resolved_by,
            choice(TimelineLine, "resolved_by"),
        ),
        times_usual=None if event.spike is None else event.spike.times_usual,
        untrusted=TimelineText(
            host=event.source.name,
            stream=None if event.stream is None else event.stream.name,
            title=None if event.issue is None else event.issue.title,
            detail=detail,
        ),
    )


async def _events(conn: AsyncConnection, args: ListArguments, call: ToolCall) -> Result:
    now_ms = call.now_ms
    after = None
    if args.cursor is not None and (window := _window_of(args.cursor)) is not None:
        start, end, after = window
    else:
        around = args.at
        if args.issue is not None:
            around = await assistant.began_ms(conn, args.issue)
            if around is None:
                return Refusal(code="not_found", detail=f"There is no issue {args.issue}.")
        if around is None:
            start, end = now_ms - BACK_MS, now_ms
        else:
            start, end = max(0, around - AROUND_MS), min(around + AROUND_MS, now_ms)
    # A time to come has no window yet.
    start = min(start, end)
    # Before what the hub keeps some kinds would be missing, so nothing is given from there, and
    # the answer says so.
    kept = await kept_since(conn, now_ms)
    page = await read_events(
        conn,
        since_ms=max(start, kept),
        now_ms=now_ms,
        cursor=after or Cursor(end, 0),
        limit=args.limit,
        source_id=args.host,
    )
    zone = await hub_zone(conn)
    lines = [line for event in page.events if (line := _event_line(event, call)) is not None]
    resumed = after is not None and bool(lines) and lines[0].at_ms == after.at_ms
    return TimelineList(
        from_ms=start,
        from_at=iso(start, zone),
        to_ms=end,
        to_at=iso(end, zone),
        kept_from_ms=kept if kept > start else None,
        kept_from_at=iso(kept, zone) if kept > start else None,
        given=after.given if after is not None and resumed else 0,
        events=lines,
        omitted=0 if page.next is None else 1,
    )


async def _watches(conn: AsyncConnection, args: ListArguments, now_ms: int) -> Result:
    before = None if args.cursor is None else int(args.cursor)
    kept = [
        watch
        for watch in await store_watches.listing(conn)
        # A topic's watch covers every host, so it is among those of any.
        if args.host is None or watch.source_id in (None, args.host)
    ]
    kept.sort(key=lambda watch: watch.id, reverse=True)
    after = [watch for watch in kept if before is None or watch.id < before]
    seen = await store_watches.adds(conn, now_ms)
    lines = []
    for watch in after[: args.limit]:
        matched, anyway = seen.get(watch.id, (0, 0))
        lines.append(
            WatchLine(
                id=watch.id,
                scope=cast(Any, watch.scope),
                host_id=watch.source_id,
                stream_id=watch.stream_id,
                loud=cast(Any, watch.loud),
                cadence=cast(Any, watch.cadence),
                every_minutes=watch.every_minutes,
                through_quiet=watch.through_quiet,
                created_ms=watch.created_ms,
                matched=matched,
                alerted_anyway=anyway,
                untrusted=WatchText(
                    host=watch.host,
                    stream=watch.service,
                    title=None if watch.scope == store_watches.STREAM else watch.title,
                ),
            )
        )
    return WatchList(watches=lines, omitted=len(after) - len(lines))


async def list_(call: ToolCall) -> Result:
    args = cast(ListArguments, call.arguments)
    if args.kind in ("events", "watches"):
        async with call.state.engine.connect() as conn:
            if args.kind == "events":
                return await _events(conn, args, call)
            return await _watches(conn, args, call.now_ms)
    cursor = (
        None
        if args.cursor is None
        else parse_cursor("count" if args.kind == "streams" else "newest", args.cursor)
    )
    async with call.state.engine.connect() as conn:
        zone = await hub_zone(conn)
        if args.kind == "streams":
            after = None if cursor is None else (cursor[0], cursor[1])
            streams, total = await assistant.stream_page(
                conn, source_id=args.host, cursor=after, limit=args.limit
            )
            return StreamList(
                streams=[
                    StreamLine(
                        id=stream.id,
                        host_id=stream.source_id,
                        open=stream.open,
                        gone=stream.gone,
                        no_logs=not stream.logs,
                        ignored=stream.ignored,
                        last_line_ms=stream.last_event_ms,
                        untrusted=StreamText(host=stream.source_name, stream=stream.name),
                    )
                    for stream in streams
                ],
                omitted=max(0, total - len(streams)),
            )
        before = None if cursor is None else cursor[0]
        if args.kind == "stories":
            ids, total = await assistant.story_ids(conn, before_id=before, limit=args.limit)
            views = {view.id: view for view in await read_stories(conn, ids, now_ms=call.now_ms)}
            stories = [views[story_id] for story_id in ids if story_id in views]
            for view in stories:
                call.names.extend(view.hosts)
            groups = choice(StoryLine, "group")
            return StoryList(
                stories=[
                    StoryLine(
                        id=view.id,
                        began_ms=view.began_ms,
                        began_at=iso(view.began_ms, zone),
                        resolved_ms=view.resolved_ms,
                        group=known(view.group, groups),
                        members=len(view.members),
                        cause_issue_id=view.cause_issue_id,
                        untrusted=StoryLineText(
                            title=view.title, hosts=view.hosts[:MAX_STORY_HOSTS]
                        ),
                    )
                    for view in stories
                ],
                omitted=max(0, total - len(stories)),
            )
        rows = (await store_digests.list_digests(conn, before))[: args.limit]
        items = await assistant.digest_items(conn, [row.id for row in rows])
        total = await assistant.digests_from(conn, before)
    kinds = choice(DigestLine, "digest_kind")
    return DigestList(
        digests=[
            DigestLine(
                id=row.id,
                period_start_ms=row.period_start_ms,
                period_end_ms=row.period_end_ms,
                created_ms=row.created_ms,
                created_at=iso(row.created_ms, zone),
                digest_kind=known(row.kind, kinds),
                delivered=row.delivered,
                items=items.get(row.id, 0),
            )
            for row in rows
        ],
        omitted=max(0, total - len(rows)),
    )


def _list_target(args: ListArguments) -> str:
    # The issue it asked around says more than the host it kept to.
    if args.issue is not None:
        return f"{args.kind}+issue:{args.issue}"
    return args.kind if args.host is None else f"{args.kind}+host:{args.host}"


# --- stats -------------------------------------------------------------------------------------


class StatsArguments(ReadArguments):
    days: Annotated[StrictInt, Field(ge=1, le=MAX_DAYS)] = DEFAULT_DAYS
    host: Id | None = None


def _midnight(day: date, zone: tzinfo) -> int:
    return int(datetime.combine(day, time(), zone).timestamp() * 1000)


def day_starts(now_ms: int, days: int, zone: tzinfo) -> tuple[date, list[int]]:
    """The first of `days` days in `zone` ending today, and each day's first ms with the next
    day's last: a day of the hub is as long as its zone makes it."""
    today = datetime.fromtimestamp(now_ms / 1000, zone).date()
    first = today - timedelta(days=days - 1)
    return first, [_midnight(first + timedelta(days=n), zone) for n in range(days + 1)]


async def stats(call: ToolCall) -> Result:
    args = cast(StatsArguments, call.arguments)
    async with call.state.engine.connect() as conn:
        zone = await hub_zone(conn)
        first, starts = day_starts(call.now_ms, args.days, zone)
        found = await assistant.figures(
            conn, starts=starts, source_id=args.host, templates=TEMPLATES, stream_limit=STREAMS
        )
    severities = choice(TemplateLine, "severity")
    return Stats(
        days=args.days,
        first_day=first.isoformat(),
        issues=found.issues,
        verdicts=VerdictSplit(
            **{
                severity: count
                for severity, count in found.verdicts.items()
                if severity in VerdictSplit.model_fields
            }
        ),
        model=ModelUse(
            calls=found.calls,
            failed=found.failed,
            input_tokens=found.input_tokens,
            output_tokens=found.output_tokens,
            cost_micro=found.cost_micro,
        ),
        templates=[
            TemplateLine(
                issue_id=template.issue_id,
                host_id=template.source_id,
                stream_id=template.stream_id,
                severity=known(template.severity, severities),
                status=known(template.status, IssueStatus),
                seen=template.seen,
                untrusted=TemplateText(
                    title=template.title,
                    host=template.source_name,
                    stream=template.stream_name,
                ),
            )
            for template in found.templates
        ],
        streams=[
            StreamDays(
                host_id=stream.source_id,
                stream_id=stream.stream_id,
                issues=stream.issues,
                lines=stream.lines,
                untrusted=Place(host=stream.source_name, stream=stream.stream_name),
            )
            for stream in found.streams
        ],
    )


LIST_TOOLS = (
    ToolSpec(
        name="list",
        scope=frozenset({Scope.READ}),
        description=(
            "Streams (with the ids read_logs takes), stories, digests, the owner's watches, or "
            "events: what happened on every host within an hour of an `issue`'s start or `at` "
            "(epoch ms). Pass back `cursor` for more."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"enum": ["streams", "stories", "digests", "watches", "events"]},
                "host": ID_SCHEMA,
                "issue": ID_SCHEMA,
                "at": {"type": "integer"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST},
                "cursor": {"type": "string"},
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(StreamList, StoryList, DigestList, TimelineList, WatchList),
        budget=LIST_BYTES,
        handler=list_,
        arguments=ListArguments,
        target=_list_target,
    ),
    ToolSpec(
        name="stats",
        scope=frozenset({Scope.READ}),
        description=(
            "Daily figures: new issues and lines per stream, verdicts by severity, the "
            "templates seen most, model calls and spend."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": MAX_DAYS},
                "host": ID_SCHEMA,
            },
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(Stats,),
        budget=LIST_BYTES,
        handler=stats,
        arguments=StatsArguments,
        target=lambda args: None if args.host is None else f"host:{args.host}",
    ),
)
