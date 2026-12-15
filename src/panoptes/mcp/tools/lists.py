"""Two reads under `read` that find what the others take: the streams, stories and digests by id
(`list`), since `read_logs` and the filters take a stream's id that was otherwise found only
through an issue, and the hub's figures over a few days (`stats`), which tell where the issues
come from and what judging them cost.

Each reads through `store/assistant.py` and answers with a model of the contract, bounding what
it reads before the server presents it.
"""

from datetime import date, datetime, time, timedelta, tzinfo
from typing import Annotated, Literal, cast

from pydantic import Field, StrictInt, StrictStr, ValidationInfo, field_validator

from panoptes.auth.grants import Scope
from panoptes.mcp.models import (
    DigestLine,
    DigestList,
    IssueStatus,
    ModelUse,
    Place,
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
    VerdictSplit,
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
from panoptes.store.stories import read_stories

__all__ = ["LIST_TOOLS"]

DEFAULT_LIST = 20
MAX_LIST = 50
DEFAULT_DAYS = 7
MAX_DAYS = 30
TEMPLATES = 10
STREAMS = 15


class ListArguments(ReadArguments):
    kind: Literal["streams", "stories", "digests"]
    # Streams only: those of one host.
    host: Id | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_LIST)] = DEFAULT_LIST
    cursor: StrictStr | None = None

    @field_validator("host")
    @classmethod
    def _host_of_streams(cls, value: int | None, info: ValidationInfo) -> int | None:
        if value is not None and info.data.get("kind") != "streams":
            raise ValueError("host")
        return value

    @field_validator("cursor")
    @classmethod
    def _cursor_fits_kind(cls, value: str | None, info: ValidationInfo) -> str | None:
        # A stream's cursor is its host's id and its own; a story's or a digest's, its id.
        sort = "count" if info.data.get("kind") == "streams" else "newest"
        if value is not None and parse_cursor(sort, value) is None:
            raise ValueError("cursor")
        return value


async def list_(call: ToolCall) -> Result:
    args = cast(ListArguments, call.arguments)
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
            "Streams (with the ids read_logs takes), stories or digests as rows; pass back "
            "`cursor` for more."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"enum": ["streams", "stories", "digests"]},
                "host": ID_SCHEMA,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST},
                "cursor": {"type": "string"},
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(StreamList, StoryList, DigestList),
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
