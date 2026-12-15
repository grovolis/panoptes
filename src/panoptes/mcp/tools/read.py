"""The four reads under `read`: what is wrong in one call (`overview`), the issues by filter
(`list_issues`), one issue, story or digest in detail (`get`), and the doctor's checks (`doctor`).

Each reads through the same queries as the web app's pages, so that a program and the owner are
told one thing, and answers with a model of the contract, which the server presents. Each bounds
the entries it reads before they are presented, since what is cut by the budget is still built.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, tzinfo
from typing import Annotated, Any, Literal, cast, get_args

from mcp.types import ToolAnnotations
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationInfo,
    field_validator,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.auth.grants import Scope
from panoptes.digest.schedule import digest_zone
from panoptes.doctor import Check, DoctorSnapshot
from panoptes.mcp.models import (
    BySeverity,
    ChangeText,
    CheckText,
    DigestDetail,
    DigestEntry,
    DigestEntryText,
    DigestText,
    Doctor,
    DoctorCheck,
    EventText,
    EventType,
    HostLine,
    HostState,
    HubState,
    IssueChange,
    IssueDetail,
    IssueDetailText,
    IssueEvent,
    IssueLine,
    IssueList,
    IssueSample,
    IssueSpike,
    IssueStatus,
    IssueText,
    IssueWindow,
    MemberText,
    Named,
    NeedLine,
    NeedText,
    NoisyStream,
    NoisyText,
    Overview,
    Refusal,
    Result,
    SampleText,
    StoryDetail,
    StoryMember,
    StoryText,
)
from panoptes.mcp.present import DOCTOR_BYTES, GET_BYTES, LIST_BYTES, OVERVIEW_BYTES
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.notify.alerts import digest_zone_or_utc
from panoptes.pipeline.scheduler import scheduled_interval, scheduled_next_ms
from panoptes.store import digests as store_digests
from panoptes.store.assistant import (
    IssueFilter,
    IssueSort,
    ListedIssue,
    issue_page,
    noisy_streams,
)
from panoptes.store.notify import get_notification_settings
from panoptes.store.stories import read_story, stories_of, story_refs
from panoptes.store.views import (
    ASSISTANT_EVENTS,
    MAX_ASSISTANT_EVENTS,
    Need,
    issue_detail,
    read_hub_summary,
)
from panoptes.store.windows import Window

__all__ = [
    "ID_SCHEMA",
    "READ_ONLY",
    "READ_TOOLS",
    "Id",
    "ReadArguments",
    "choice",
    "digest",
    "hub_zone",
    "iso",
    "known",
    "parse_cursor",
]

TOP = 3
# Open issues enough that a quiet hub says where they are.
NOISY_OPEN = 10
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MAX_EVENTS = 20
MAX_SAMPLES = 2
_CHANGE_KIND = IssueChange.model_fields["kind"].annotation
# Of the lines kept around the newest beginning, as many either side of the one it began with.
WINDOW_SIDE = 5
MAX_MEMBERS = 25
MAX_STORY_HOSTS = 10
MAX_DIGEST_ITEMS = 200
MAX_WORDS = 200
_MAX_ID = 2**53
_HOST_ORDER = {"unreachable": 0, "attention": 1, "not_read": 2, "healthy": 3, "off": 4}
_CHECK_ORDER = {"fail": 0, "warn": 1, "ok": 2}
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

Id = Annotated[StrictInt, Field(ge=1, le=_MAX_ID)]
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class ReadArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def choice(model: type[BaseModel], field: str) -> Any:
    return model.model_fields[field].annotation


def _not_found(what: str) -> Refusal:
    return Refusal(code="not_found", detail=f"There is no {what}.")


async def hub_zone(conn: AsyncConnection) -> tzinfo:
    """The hub's time zone: the digest's, which the owner set for the day the hub keeps."""
    return digest_zone_or_utc(await get_notification_settings(conn))


def iso(ms: int, zone: tzinfo) -> str:
    """A time as ISO 8601 in `zone`, to the second, beside the milliseconds a program computes
    with: an assistant reads the one and reckons with the other."""
    return datetime.fromtimestamp(ms / 1000, zone).isoformat(timespec="seconds")


def _at(ms: int | None, zone: tzinfo) -> str | None:
    return None if ms is None else iso(ms, zone)


def known(value: Any, choices: Any) -> Any:
    """`value` when it is one of the contract's `choices` (a `Literal`, or one or None), else
    None: a stored value written by an older or newer Panoptes may be none of them."""
    allowed = {arg for part in get_args(choices) for arg in (get_args(part) or (part,))}
    return value if value is not None and value in allowed else None


# --- overview ----------------------------------------------------------------------------------


class OverviewArguments(ReadArguments):
    host: Id | None = None


def _need_line(need: Need, stories: Mapping[int, Any]) -> NeedLine | None:
    reason = known(need.reason, choice(NeedLine, "reason"))
    if reason is None:
        return None
    story = None if need.issue_id is None else stories.get(need.issue_id)
    return NeedLine(
        reason=reason,
        issue_id=need.issue_id,
        story_id=None if story is None else story.id,
        host_id=need.source.id,
        stream_id=None if need.stream is None else need.stream.id,
        since_ms=need.since_ms,
        folded=need.folded,
        untrusted=NeedText(
            title=need.title,
            host=need.source.name,
            stream=None if need.stream is None else need.stream.name,
        ),
    )


def _by_severity(counts: Mapping[str | None, int]) -> BySeverity:
    found = {"alert": 0, "digest": 0, "ignore": 0, "unjudged": 0}
    for severity, count in counts.items():
        found[severity if severity in found and severity != "unjudged" else "unjudged"] += count
    return BySeverity(**found)


async def overview(call: ToolCall) -> Result:
    args = cast(OverviewArguments, call.arguments)
    async with call.state.engine.connect() as conn:
        found = await read_hub_summary(
            conn,
            now_ms=call.now_ms,
            interval_seconds=await scheduled_interval(call.state, conn),
            limit=TOP,
            only=args.host,
            next_pass_ms=scheduled_next_ms(call.state),
        )
        if args.host is not None and not found.hosts:
            return _not_found(f"host {args.host}")
        told = [need.issue_id for need in found.first if need.issue_id is not None]
        stories = await story_refs(conn, told, now_ms=call.now_ms)
        zone = await hub_zone(conn)
        quiet_but_full = found.state == "quiet" and found.open_issues >= NOISY_OPEN
        noisy = await noisy_streams(conn, source_id=args.host, limit=TOP) if quiet_but_full else []
    hosts = sorted(found.hosts, key=lambda host: (_HOST_ORDER.get(host.state, 5), host.id))
    top = [line for need in found.first if (line := _need_line(need, stories)) is not None]
    return Overview(
        # Worked out by the hub, never stored, so always one of the contract's.
        state=cast(HubState, found.state),
        needs=found.needs,
        open=found.open_issues,
        by_severity=_by_severity(found.by_severity),
        maintenance=found.maintenance,
        top=top,
        last_run_ms=found.last_run_ms,
        last_run_at=_at(found.last_run_ms, zone),
        next_run_ms=found.next_run_ms,
        next_run_at=_at(found.next_run_ms, zone),
        noisy=[
            NoisyStream(
                host_id=one.source_id,
                stream_id=one.stream_id,
                open=one.open,
                ignore=one.ignore,
                issue_id=one.issue_id,
                untrusted=NoisyText(host=one.source_name, stream=one.stream_name, title=one.title),
            )
            for one in noisy
        ],
        hosts=[
            HostLine(
                id=host.id,
                state=cast(HostState, host.state),
                last_read_ms=host.last_read_ms,
                open=host.open_issues,
                untrusted=Named(name=host.name),
            )
            for host in hosts
        ],
    )


# --- list_issues -------------------------------------------------------------------------------


Words = Annotated[StrictStr, Field(min_length=1, max_length=MAX_WORDS)]
_ONE_ID = re.compile(r"[1-9][0-9]{0,15}")
_VALUE_AND_ID = re.compile(r"(0|[1-9][0-9]{0,15})\.([1-9][0-9]{0,15})")


class ListArguments(ReadArguments):
    host: Id | None = None
    stream: Id | None = None
    status: Literal["open", "resolved", "all"] = "open"
    severity: Literal["alert", "digest", "ignore"] | None = None
    # Leaves out the issues judged below it; those not yet judged are kept.
    min_severity: Literal["digest", "alert"] | None = None
    kind: Literal["log", "observation"] | None = None
    topic: Words | None = None
    story: Id | None = None
    # Held in the title or the topic, as typed, whatever its case.
    q: Words | None = None
    # Only issues seen at or after this time, in milliseconds since the epoch.
    since: Annotated[StrictInt, Field(ge=0, le=_MAX_ID)] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT
    sort: IssueSort = "newest"
    cursor: StrictStr | None = None

    @field_validator("cursor")
    @classmethod
    def _cursor_fits_sort(cls, value: str | None, info: ValidationInfo) -> str | None:
        # A cursor is read only under the sort that made it, so that a page is never skipped.
        if value is not None and parse_cursor(info.data.get("sort", "newest"), value) is None:
            raise ValueError("cursor")
        return value


def parse_cursor(sort: str, text: str) -> tuple[int, ...] | None:
    if sort == "newest":
        return (int(text),) if _ONE_ID.fullmatch(text) else None
    found = _VALUE_AND_ID.fullmatch(text)
    return None if found is None else (int(found[1]), int(found[2]))


def _issue_line(row: ListedIssue, story_id: int | None, zone: tzinfo) -> IssueLine | None:
    kind, status = known(row.kind, choice(IssueLine, "kind")), known(row.status, IssueStatus)
    # Stored by a Panoptes that knew more kinds or states than this one: left out, never sent.
    if kind is None or status is None:
        return None
    return IssueLine(
        id=row.id,
        host_id=row.source_id,
        stream_id=row.stream_id,
        kind=kind,
        severity=known(row.severity, choice(IssueLine, "severity")),
        status=status,
        story_id=story_id,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        last_seen_at=iso(row.last_seen_ms, zone),
        count=row.count,
        untrusted=IssueText(
            title=row.title,
            topic=_text(row.topic),
            host=row.source_name,
            stream=row.stream_name,
        ),
    )


async def issues(call: ToolCall) -> Result:
    args = cast(ListArguments, call.arguments)
    wanted = IssueFilter(
        status=args.status,
        source_id=args.host,
        stream_id=args.stream,
        kind=args.kind,
        severity=args.severity,
        min_severity=args.min_severity,
        topic=args.topic,
        story_id=args.story,
        q=args.q,
        seen_since=args.since,
    )
    cursor = None if args.cursor is None else parse_cursor(args.sort, args.cursor)
    async with call.state.engine.connect() as conn:
        page, matched = await issue_page(
            conn, wanted, sort=args.sort, cursor=cursor, limit=args.limit
        )
        of = await stories_of(conn, [row.id for row in page])
        zone = await hub_zone(conn)
    rows = [line for row in page if (line := _issue_line(row, of.get(row.id), zone)) is not None]
    return IssueList(sort=args.sort, issues=rows, omitted=max(0, matched - len(rows)))


def _list_target(args: ListArguments) -> str | None:
    # The ids it was narrowed to; the other filters are choices, not targets.
    ids = (("host", args.host), ("stream", args.stream), ("story", args.story))
    parts = [f"{name}:{value}" for name, value in ids if value]
    return "+".join(parts) or None


# --- get ---------------------------------------------------------------------------------------


class GetArguments(ReadArguments):
    kind: Literal["issue", "story", "digest"]
    # A digest is also found by `latest` or by the day it is dated, `YYYY-MM-DD`.
    id: StrictInt | StrictStr
    # Where a story's members or a digest's items go on, as the page before gave it.
    cursor: Annotated[StrictStr, Field(pattern=r"^(0|[1-9][0-9]{0,5})$")] | None = None

    @field_validator("id")
    @classmethod
    def _id_fits_kind(cls, value: int | str, info: ValidationInfo) -> int | str:
        # On the field, so that a refusal names `id` rather than the arguments as a whole.
        if isinstance(value, int):
            if not 1 <= value <= _MAX_ID:
                raise ValueError("id")
        elif info.data.get("kind") != "digest" or not (value == "latest" or _day(value)):
            raise ValueError("id")
        return value


def _day(text: str) -> date | None:
    if not _DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _newest(events: Sequence[Any]) -> list[Any]:
    """The newest `MAX_EVENTS` of the hub's and the owner's events and the newest
    `MAX_ASSISTANT_EVENTS` of assistants', in the detail's order, newest first: counted apart, so
    that no number of grants can crowd the issue's own history out."""
    kept: list[Any] = []
    hub = assistants = 0
    for event in events:
        if event.type in ASSISTANT_EVENTS:
            if assistants < MAX_ASSISTANT_EVENTS:
                kept.append(event)
                assistants += 1
        elif hub < MAX_EVENTS:
            kept.append(event)
            hub += 1
    return kept


def _window(kept: Window) -> IssueWindow:
    """The lines either side of the one the problem began with, at most `WINDOW_SIDE` each."""
    start = max(0, kept.trigger - WINDOW_SIDE)
    return IssueWindow(
        onset_ms=kept.onset_ms,
        trigger=kept.trigger - start,
        lines=[
            IssueSample(at_ms=at, untrusted=SampleText(origin="log", text=text))
            for at, text in kept.lines[start : kept.trigger + WINDOW_SIDE + 1]
        ],
    )


def _event(event: Any, zone: tzinfo) -> IssueEvent | None:
    event_type = known(event.type, EventType)
    if event_type is None:
        return None
    detail = event.detail if isinstance(event.detail, Mapping) else {}
    shown = IssueEvent(
        at_ms=event.at_ms,
        at=iso(event.at_ms, zone),
        type=event_type,
        by=known(detail.get("by"), choice(IssueEvent, "by")),
    )
    if event_type != "verdict":
        # Only a verdict's words are given: the owner's reasons on other events stay theirs.
        return shown
    severities = choice(IssueEvent, "severity")
    model, said = _text(detail.get("model")), _text(detail.get("said"))
    return shown.model_copy(
        update={
            "severity": known(detail.get("severity"), severities),
            "before": known(detail.get("before"), severities),
            "untrusted": None
            if model is None and said is None
            else EventText(model=model, reason=said),
        }
    )


async def _issue(conn: AsyncConnection, call: ToolCall, issue_id: int) -> Result:
    detail = await issue_detail(conn, issue_id, now_ms=call.now_ms)
    if detail is None:
        return _not_found(f"issue {issue_id}")
    zone = await hub_zone(conn)
    row = detail.issue
    verdict = detail.verdict if isinstance(detail.verdict, dict) else {}
    samples: list[IssueSample] = []
    window: IssueWindow | None = None
    if Scope.LOGS in call.grant.scopes:
        samples = [
            IssueSample(at_ms=sample.at_ms, untrusted=SampleText(origin="log", text=sample.text))
            for sample in detail.samples[-MAX_SAMPLES:]
        ]
        if detail.windows:
            window = _window(detail.windows[0])
    severities = IssueDetail.model_fields["pin"].annotation
    return IssueDetail(
        id=row.id,
        host_id=row.source.id,
        stream_id=None if row.stream is None else row.stream.id,
        issue_kind=known(row.kind, choice(IssueDetail, "issue_kind")),
        status=known(row.status, IssueStatus),
        severity=known(row.severity, severities),
        level=row.level,
        hard_rule=row.hard_rule,
        muted=row.muted,
        pin=known(row.pin, severities),
        count=row.count,
        first_seen_ms=row.first_seen_ms,
        first_seen_at=iso(row.first_seen_ms, zone),
        last_seen_ms=row.last_seen_ms,
        last_seen_at=iso(row.last_seen_ms, zone),
        episodes=detail.episode_sentence,
        story_id=None if row.story is None else row.story["id"],
        action=known(row.action, IssueDetail.model_fields["action"].annotation),
        last_day=list(row.last_day),
        events=[
            shown for event in _newest(detail.events) if (shown := _event(event, zone)) is not None
        ],
        samples=samples,
        window=window,
        changes=[
            IssueChange(
                at_ms=change.at_ms,
                kind=kind,
                relation=change.relation,
                untrusted=ChangeText(
                    origin="source",
                    host=change.host,
                    stream=change.stream,
                    detail="; ".join(f"{k}: {v}" for k, v in change.detail.items()) or None,
                ),
            )
            for change in detail.linked
            if (kind := known(change.kind, _CHANGE_KIND)) is not None
        ],
        spike=None
        if detail.spike is None
        else IssueSpike(
            start_ms=detail.spike.start_ms,
            end_ms=detail.spike.end_ms,
            lines=detail.spike.lines,
            usual=detail.spike.usual,
            times_usual=detail.spike.times_usual,
        ),
        untrusted=IssueDetailText(
            title=row.title,
            topic=_text(row.topic),
            summary=row.summary,
            cause=_text(verdict.get("cause")),
            action_reason=row.action_reason,
            host=row.source.name,
            stream=None if row.stream is None else row.stream.name,
        ),
    )


async def _story(
    conn: AsyncConnection, call: ToolCall, story_id: int, start: int
) -> tuple[Result, list[str]]:
    """The story, its members from `start`, and every host's name it holds, those of members
    past the cut too."""
    view = await read_story(conn, story_id, now_ms=call.now_ms)
    if view is None:
        return _not_found(f"story {story_id}"), []
    zone = await hub_zone(conn)
    groups = choice(StoryMember, "group")
    joined = choice(StoryMember, "joined_by")
    readable = [
        (member, joined_by)
        for member in view.members
        if (joined_by := known(member.joined_by, joined)) is not None
    ]
    members = [
        StoryMember(
            issue_id=member.issue_id,
            host_id=member.source["id"],
            stream_id=None if member.stream is None else member.stream["id"],
            joined_by=joined_by,
            onset_ms=member.onset_ms,
            last_seen_ms=member.last_seen_ms,
            group=known(member.bucket, groups),
            untrusted=MemberText(
                title=member.title,
                host=member.source["name"],
                stream=None if member.stream is None else member.stream["name"],
            ),
        )
        for member, joined_by in readable[start : start + MAX_MEMBERS]
    ]
    detail = StoryDetail(
        id=view.id,
        began_ms=view.began_ms,
        began_at=iso(view.began_ms, zone),
        resolved_ms=view.resolved_ms,
        group=known(view.group, groups),
        start=start,
        members=members,
        omitted=max(0, len(readable) - start - len(members)),
        cause_issue_id=view.cause_issue_id,
        cause_by=known(view.cause_by, StoryDetail.model_fields["cause_by"].annotation),
        link=view.link,
        evidence=view.evidence,
        untrusted=StoryText(
            title=view.title, cause=_text(view.cause), hosts=view.hosts[:MAX_STORY_HOSTS]
        ),
    )
    return detail, [*view.hosts, *(m.source["name"] for m in view.members)]


def _digest_entry(item: Any) -> DigestEntry | None:
    if not isinstance(item, Mapping):
        return None
    issue_id, count = item.get("issue_id"), item.get("count")
    category = known(item.get("category"), DigestEntry.model_fields["category"].annotation)
    title, host = _text(item.get("title")), _text(item.get("source"))
    # Written by an older or newer Panoptes, an entry that does not read as one is left out.
    if type(issue_id) is not int or category is None or title is None or host is None:
        return None
    return DigestEntry(
        issue_id=issue_id,
        category=category,
        severity=known(item.get("severity"), DigestEntry.model_fields["severity"].annotation),
        count=count if type(count) is int else 0,
        untrusted=DigestEntryText(
            # The model's name for the problem first, as the digest itself names it.
            title=_text(item.get("topic")) or title,
            host=host,
            stream=_text(item.get("stream")),
            summary=_text(item.get("summary")),
        ),
    )


def _stored_names(items: Sequence[Any], key: str) -> list[str]:
    """Every name under `key` (`source` or `stream`) the digest's items hold, those left out or
    unreadable too, so that Strict hides them in the text of those shown."""
    return [
        name
        for item in items
        if isinstance(item, Mapping) and isinstance(name := item.get(key), str) and name
    ]


async def digest(
    conn: AsyncConnection, wanted: int | str, start: int = 0
) -> tuple[Result, list[str], list[str]]:
    """The digest by id, `latest` or the day it is dated, its items from `start`, and every
    host's and every stream's name it stores, for Strict to hide."""
    if isinstance(wanted, int):
        found = await store_digests.get_digest(conn, wanted)
    elif wanted == "latest":
        found = await store_digests.latest_digest(conn)
    else:
        zone = digest_zone((await get_notification_settings(conn)).digest_timezone)
        day = _day(wanted)
        found = None if day is None else await store_digests.digest_on(conn, day, zone)
    if found is None:
        return _not_found("such digest" if wanted == "latest" else f"digest {wanted}"), [], []
    # Written by an older or newer Panoptes, an entry that does not read as one is left out
    # before paging, so that a cursor counts only what is shown.
    readable = [entry for item in found.items if (entry := _digest_entry(item)) is not None]
    entries = readable[start : start + MAX_DIGEST_ITEMS]
    summary = found.summary or {}
    zone = await hub_zone(conn)
    return (
        DigestDetail(
            id=found.row.id,
            period_start_ms=found.row.period_start_ms,
            period_end_ms=found.row.period_end_ms,
            created_ms=found.row.created_ms,
            created_at=iso(found.row.created_ms, zone),
            digest_kind=known(found.row.kind, choice(DigestDetail, "digest_kind")),
            delivered=found.row.delivered,
            start=start,
            items=entries,
            omitted=max(0, len(readable) - start - len(entries)),
            untrusted=(
                DigestText(
                    origin="model",
                    broke=_text(summary.get("broke")),
                    still_broken=_text(summary.get("still_broken")),
                    can_wait=_text(summary.get("can_wait")),
                )
                if summary
                else None
            ),
        ),
        _stored_names(found.items, "source"),
        _stored_names(found.items, "stream"),
    )


async def get(call: ToolCall) -> Result:
    args = cast(GetArguments, call.arguments)
    start = 0 if args.cursor is None else int(args.cursor)
    async with call.state.engine.connect() as conn:
        if args.kind == "digest":
            result, hosts, streams = await digest(conn, args.id, start)
            call.names.extend(hosts)
            call.stream_names.extend(streams)
            return result
        # The validator holds an issue's and a story's id to a whole number.
        wanted = cast(int, args.id)
        if args.kind == "issue":
            return await _issue(conn, call, wanted)
        result, names = await _story(conn, call, wanted, start)
        call.names.extend(names)
        return result


def _get_target(args: GetArguments) -> str:
    return f"{args.kind}:{args.id}"


# --- doctor ------------------------------------------------------------------------------------


def _check(check: Check) -> DoctorCheck:
    return DoctorCheck(
        status=check.status,
        untrusted=CheckText(name=check.name, summary=check.summary, fix=check.fix),
    )


async def doctor(call: ToolCall) -> Result:
    snapshot: DoctorSnapshot = call.state.doctor
    checks, made_ms = await snapshot.checks(call.now_ms)
    ordered: Sequence[Check] = sorted(checks, key=lambda check: _CHECK_ORDER[check.status])
    failed = sum(check.status == "fail" for check in checks)
    return Doctor(
        ok=not failed,
        failed=failed,
        warned=sum(check.status == "warn" for check in checks),
        checked_ms=made_ms,
        checks=[_check(check) for check in ordered],
    )


# --- the specs ---------------------------------------------------------------------------------

ID_SCHEMA = {"type": "integer", "minimum": 1}

READ_TOOLS = (
    ToolSpec(
        name="overview",
        scope=frozenset({Scope.READ}),
        description=(
            "What needs attention now: open counts by severity, the first three things to look "
            "at, each host's state, and why a quiet hub has many open. Optionally one host."
        ),
        input_schema={
            "type": "object",
            "properties": {"host": ID_SCHEMA},
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(Overview,),
        budget=OVERVIEW_BYTES,
        handler=overview,
        arguments=OverviewArguments,
        target=lambda args: None if args.host is None else f"host:{args.host}",
    ),
    ToolSpec(
        name="list_issues",
        scope=frozenset({Scope.READ}),
        description=(
            "Issues as rows, newest first or by `sort`; a log issue's title is its template. "
            "Pass back `cursor` for more."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "host": ID_SCHEMA,
                "stream": ID_SCHEMA,
                "status": {"enum": ["open", "resolved", "all"]},
                "severity": {"enum": ["alert", "digest", "ignore"]},
                "min_severity": {"enum": ["digest", "alert"]},
                "kind": {"enum": ["log", "observation"]},
                "topic": {"type": "string"},
                "story": ID_SCHEMA,
                "q": {"type": "string"},
                "since": {"type": "integer", "description": "Last seen at or after, epoch ms."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
                "sort": {"enum": ["newest", "last_seen", "count"]},
                "cursor": {"type": "string"},
            },
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(IssueList,),
        budget=LIST_BYTES,
        handler=issues,
        arguments=ListArguments,
        target=_list_target,
    ),
    ToolSpec(
        name="get",
        scope=frozenset({Scope.READ}),
        description=(
            "An issue, story or digest by id, a digest also by `latest` or YYYY-MM-DD; pass back "
            "`cursor` for more members or items. Log lines need the logs scope."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"enum": ["issue", "story", "digest"]},
                "id": {"type": ["integer", "string"]},
                "cursor": {"type": "string"},
            },
            "required": ["kind", "id"],
            "additionalProperties": False,
        },
        annotations=READ_ONLY,
        results=(IssueDetail, StoryDetail, DigestDetail),
        budget=GET_BYTES,
        handler=get,
        arguments=GetArguments,
        target=_get_target,
    ),
    ToolSpec(
        name="doctor",
        scope=frozenset({Scope.READ}),
        description=(
            "The hub's checks and how to fix what fails; sources and providers are probed at most "
            "once in five minutes."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
        results=(Doctor,),
        budget=DOCTOR_BYTES,
        handler=doctor,
    ),
)
