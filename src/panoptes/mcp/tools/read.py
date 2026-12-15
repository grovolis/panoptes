"""The four reads under `read`: what is wrong in one call (`overview`), the issues by filter
(`list_issues`), one issue, story or digest in detail (`get`), and the doctor's checks (`doctor`).

Each reads through the same queries as the web app's pages, so that a program and the owner are
told one thing, and answers with a model of the contract, which the server presents. Each bounds
the entries it reads before they are presented, since what is cut by the budget is still built.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import date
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
from panoptes.pipeline.scheduler import scheduled_interval, scheduled_next_ms
from panoptes.store import digests as store_digests
from panoptes.store.notify import get_notification_settings
from panoptes.store.stories import read_story, story_refs
from panoptes.store.views import (
    ASSISTANT_EVENTS,
    MAX_ASSISTANT_EVENTS,
    IssueRow,
    Need,
    count_issues,
    issue_detail,
    list_issues,
    read_hub_summary,
)
from panoptes.store.windows import Window

__all__ = ["READ_TOOLS", "Id", "digest", "known"]

TOP = 3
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
_MAX_ID = 2**53
_HOST_ORDER = {"unreachable": 0, "attention": 1, "not_read": 2, "healthy": 3, "off": 4}
_CHECK_ORDER = {"fail": 0, "warn": 1, "ok": 2}
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

Id = Annotated[StrictInt, Field(ge=1, le=_MAX_ID)]
_READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _choice(model: type[BaseModel], field: str) -> Any:
    return model.model_fields[field].annotation


def _not_found(what: str) -> Refusal:
    return Refusal(code="not_found", detail=f"There is no {what}.")


def known(value: Any, choices: Any) -> Any:
    """`value` when it is one of the contract's `choices` (a `Literal`, or one or None), else
    None: a stored value written by an older or newer Panoptes may be none of them."""
    allowed = {arg for part in get_args(choices) for arg in (get_args(part) or (part,))}
    return value if value is not None and value in allowed else None


# --- overview ----------------------------------------------------------------------------------


class OverviewArguments(_Arguments):
    host: Id | None = None


def _need_line(need: Need, stories: Mapping[int, Any]) -> NeedLine | None:
    reason = known(need.reason, _choice(NeedLine, "reason"))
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
        next_run_ms=found.next_run_ms,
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


class ListArguments(_Arguments):
    host: Id | None = None
    stream: Id | None = None
    status: Literal["open", "resolved", "all"] = "open"
    severity: Literal["alert", "digest", "ignore"] | None = None
    kind: Literal["log", "observation"] | None = None
    # Only issues seen at or after this time, in milliseconds since the epoch.
    since: Annotated[StrictInt, Field(ge=0, le=_MAX_ID)] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT
    cursor: Annotated[StrictStr, Field(pattern=r"^[1-9][0-9]{0,15}$")] | None = None


def _issue_line(row: IssueRow) -> IssueLine | None:
    kind, status = known(row.kind, _choice(IssueLine, "kind")), known(row.status, IssueStatus)
    # Stored by a Panoptes that knew more kinds or states than this one: left out, never sent.
    if kind is None or status is None:
        return None
    return IssueLine(
        id=row.id,
        host_id=row.source.id,
        stream_id=None if row.stream is None else row.stream.id,
        kind=kind,
        severity=known(row.severity, _choice(IssueLine, "severity")),
        status=status,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        count=row.count,
        untrusted=IssueText(
            title=row.title,
            host=row.source.name,
            stream=None if row.stream is None else row.stream.name,
        ),
    )


async def issues(call: ToolCall) -> Result:
    args = cast(ListArguments, call.arguments)
    before = None if args.cursor is None else int(args.cursor)
    filters: dict[str, Any] = {
        "status": args.status,
        "source_id": args.host,
        "stream_id": args.stream,
        "kind": args.kind,
        "severity": args.severity,
        "seen_since": args.since,
    }
    async with call.state.engine.connect() as conn:
        page = await list_issues(
            conn,
            now_ms=call.now_ms,
            limit=args.limit,
            before_id=before,
            with_totals=False,
            with_detail=False,
            **filters,
        )
        matched = await count_issues(conn, before_id=before, **filters)
    rows = [line for row in page.issues if (line := _issue_line(row)) is not None]
    return IssueList(issues=rows, omitted=max(0, matched - len(rows)))


def _list_target(args: ListArguments) -> str | None:
    # The ids it was narrowed to; the other filters are choices, not targets.
    parts = [
        f"{name}:{value}" for name, value in (("host", args.host), ("stream", args.stream)) if value
    ]
    return "+".join(parts) or None


# --- get ---------------------------------------------------------------------------------------


class GetArguments(_Arguments):
    kind: Literal["issue", "story", "digest"]
    # A digest is also found by `latest` or by the day it is dated, `YYYY-MM-DD`.
    id: StrictInt | StrictStr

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


async def _issue(conn: AsyncConnection, call: ToolCall, issue_id: int) -> Result:
    detail = await issue_detail(conn, issue_id, now_ms=call.now_ms)
    if detail is None:
        return _not_found(f"issue {issue_id}")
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
        issue_kind=known(row.kind, _choice(IssueDetail, "issue_kind")),
        status=known(row.status, IssueStatus),
        severity=known(row.severity, severities),
        level=row.level,
        hard_rule=row.hard_rule,
        muted=row.muted,
        pin=known(row.pin, severities),
        count=row.count,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        episodes=detail.episode_sentence,
        story_id=None if row.story is None else row.story["id"],
        action=known(row.action, IssueDetail.model_fields["action"].annotation),
        last_day=list(row.last_day),
        events=[
            IssueEvent(at_ms=event.at_ms, type=event_type)
            for event in _newest(detail.events)
            if (event_type := known(event.type, EventType)) is not None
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


async def _story(conn: AsyncConnection, call: ToolCall, story_id: int) -> tuple[Result, list[str]]:
    """The story, and every host's name it holds, those of members past the cut too."""
    view = await read_story(conn, story_id, now_ms=call.now_ms)
    if view is None:
        return _not_found(f"story {story_id}"), []
    groups = _choice(StoryMember, "group")
    joined = _choice(StoryMember, "joined_by")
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
        for member in view.members[:MAX_MEMBERS]
        if (joined_by := known(member.joined_by, joined)) is not None
    ]
    detail = StoryDetail(
        id=view.id,
        began_ms=view.began_ms,
        resolved_ms=view.resolved_ms,
        group=known(view.group, groups),
        members=members,
        omitted=len(view.members) - len(members),
        cause_issue_id=view.cause_issue_id,
        cause_by=known(view.cause_by, StoryDetail.model_fields["cause_by"].annotation),
        untrusted=StoryText(
            title=view.title, cause=_text(view.cause), hosts=view.hosts[:MAX_STORY_HOSTS]
        ),
    )
    return detail, [*view.hosts, *(m.source["name"] for m in view.members)]


def _digest_entry(item: Mapping[str, Any]) -> DigestEntry | None:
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


async def digest(conn: AsyncConnection, wanted: int | str) -> tuple[Result, list[str], list[str]]:
    """The digest by id, `latest` or the day it is dated, and every host's and every stream's
    name it stores, for Strict to hide."""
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
    read = [_digest_entry(item) for item in found.items[:MAX_DIGEST_ITEMS]]
    entries = [entry for entry in read if entry is not None]
    summary = found.summary or {}
    return (
        DigestDetail(
            id=found.row.id,
            period_start_ms=found.row.period_start_ms,
            period_end_ms=found.row.period_end_ms,
            created_ms=found.row.created_ms,
            digest_kind=known(found.row.kind, _choice(DigestDetail, "digest_kind")),
            delivered=found.row.delivered,
            items=entries,
            omitted=len(found.items) - len(entries),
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
    async with call.state.engine.connect() as conn:
        if args.kind == "digest":
            result, hosts, streams = await digest(conn, args.id)
            call.names.extend(hosts)
            call.stream_names.extend(streams)
            return result
        # The validator holds an issue's and a story's id to a whole number.
        wanted = cast(int, args.id)
        if args.kind == "issue":
            return await _issue(conn, call, wanted)
        result, names = await _story(conn, call, wanted)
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

_ID = {"type": "integer", "minimum": 1}

READ_TOOLS = (
    ToolSpec(
        name="overview",
        scope=frozenset({Scope.READ}),
        description=(
            "What needs attention now, in one call: open counts by severity, the first three "
            "things to look at with their ids, and each host's state. Optionally for one host."
        ),
        input_schema={"type": "object", "properties": {"host": _ID}, "additionalProperties": False},
        annotations=_READ_ONLY,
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
            "Issues as compact rows, newest first, filtered by host, stream, status, severity, "
            "kind or the time they were last seen; pass back `cursor` for the next page."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "host": _ID,
                "stream": _ID,
                "status": {"enum": ["open", "resolved", "all"]},
                "severity": {"enum": ["alert", "digest", "ignore"]},
                "kind": {"enum": ["log", "observation"]},
                "since": {"type": "integer", "description": "Seen at or after, ms since epoch."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
                "cursor": {"type": "string"},
            },
            "additionalProperties": False,
        },
        annotations=_READ_ONLY,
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
            "One issue, story or digest in detail by id; a digest also by `latest` or its date, "
            "YYYY-MM-DD. An issue's stored log lines come only with the logs scope."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "kind": {"enum": ["issue", "story", "digest"]},
                "id": {"type": ["integer", "string"]},
            },
            "required": ["kind", "id"],
            "additionalProperties": False,
        },
        annotations=_READ_ONLY,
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
            "The hub's own checks and how to fix what fails; sources and model providers are "
            "probed at most once in five minutes, otherwise the last checks are given."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
        results=(Doctor,),
        budget=DOCTOR_BYTES,
        handler=doctor,
    ),
)
