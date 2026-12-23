"""The issues: a list that filters and pages, each one in full, what the owner does to one, and
the ignore rules."""

import dataclasses
import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.answers import remembered
from panoptes.api.params import MAX_ID, choice, path_id, whole_number
from panoptes.db.schema import issues as issues_table
from panoptes.digest.schedule import next_digest_ms
from panoptes.errors import log_unexpected
from panoptes.learning.calibration import offer_now
from panoptes.model.status import model_status
from panoptes.pipeline.types import Level
from panoptes.store import actions, conversations
from panoptes.store.buckets import BUCKETS
from panoptes.store.fixes import Fix, Fixes, read_fixes, set_fix
from panoptes.store.groups import as_json as group_json
from panoptes.store.groups import topic_group
from panoptes.store.holding import read_hold
from panoptes.store.linked import LinkedChange
from panoptes.store.looked import record_look
from panoptes.store.notify import get_notification_settings
from panoptes.store.precedents import Times, read_times, summed
from panoptes.store.problems import PROBLEM_SORTS, TABS, problem_page
from panoptes.store.spikes import Spike
from panoptes.store.suggestions import names as suggestion_names
from panoptes.store.views import (
    MAX_LIST,
    MUTED_FOREVER,
    TABLE_GROUPS,
    TABLE_SORTS,
    TYPES,
    IssueDetail,
    IssueRow,
    issue_detail,
    issue_row,
    list_issues,
    table_page,
)
from panoptes.store.windows import Window
from panoptes.triage.actions import Action, fits
from panoptes.triage.agent_text import AgentFacts, agent_text, group_text
from panoptes.triage.assess import ALREADY_ASSESSING, assess_issue

NO_SUCH_ISSUE = "No such issue."
NO_SUCH_RULE = "No such rule."
NOT_IN_A_GROUP = "This issue is not one of a group."
NO_SUCH_STREAM = "No such stream."
CHOOSE_STREAM = actions.CHOOSE_STREAM
MUTE_RANGE = "Mute for 1 minute to 365 days, or until you unmute it."
NOT_A_LOG_PATTERN = "Only a log pattern can be ignored. Mute this issue instead."
MAX_MUTE_MINUTES = actions.MAX_MUTE_MINUTES
MAX_NOTE_CHARS = actions.MAX_RULE_NOTE_CHARS
NOTE_TOO_LONG = actions.RULE_NOTE_TOO_LONG
DEFAULT_LIMIT = 50
MAX_LEVEL = 50
MAX_SEARCH_CHARS = 100
MAX_TOPIC_CHARS = 60
MAX_TITLE_CHARS = 2000
_MINUTE_MS = 60_000

ASSESSMENT_KEYS = (
    "summary",
    "cause",
    "next_step",
    "by",
    "model",
    "note",
    "at_ms",
    "model_severity",
    "base",
    "action",
    "action_reason",
    "given",
)
# The earlier times an issue's page lists, the latest of them.
LATEST_TIMES = 5

logger = logging.getLogger(__name__)

router = APIRouter()


def issue_body(row: IssueRow) -> dict[str, Any]:
    return dataclasses.asdict(row)


def assessment_body(verdict: Any) -> dict[str, Any] | None:
    """The stored verdict with exactly the keys a page reads, each null if the row lacks it."""
    if not isinstance(verdict, dict):
        return None
    return {key: verdict.get(key) for key in ASSESSMENT_KEYS} | {"given": _given(verdict)}


def _given(verdict: dict[str, Any]) -> dict[str, int] | None:
    """What a model's verdict says it was given, only as the two counts a pass writes."""
    raw = verdict.get("given")
    if not isinstance(raw, dict):
        return None
    episodes, facts = raw.get("episodes"), raw.get("facts")
    if type(episodes) is not int or type(facts) is not int:
        return None
    return {"episodes": episodes, "facts": facts}


def _before_body(times: Times | None, fixes: Fixes) -> dict[str, Any] | None:
    if times is None:
        return None
    latest = [
        dataclasses.asdict(one) | {"fix": fixes.texts.get(one.ended_ms)}
        for one in times.earlier[-LATEST_TIMES:]
    ]
    return dataclasses.asdict(summed(times)) | {"latest": latest}


def _fix_body(fix: Fix | None) -> dict[str, Any] | None:
    return None if fix is None else dataclasses.asdict(fix)


def _shown_action(found: IssueDetail) -> Action | None:
    """The suggestion to show: one the issue's page can act on, else none. The stored verdict
    keeps what the model said."""
    raw = found.verdict.get("action") if isinstance(found.verdict, dict) else None
    try:
        action = None if raw is None else Action(raw)
    except ValueError:
        return None
    row = found.issue
    stream_id = None if row.stream is None else row.stream.id
    shown = fits(
        action,
        kind=row.kind,
        stream_id=stream_id,
        status=row.status,
        muted=row.muted,
        hard_rule=row.hard_rule,
    )
    return action if shown else None


def _level_name(level: int | None) -> str | None:
    try:
        return None if level is None else Level(level).name.lower()
    except ValueError:
        return None


def _agent_facts(found: IssueDetail, *, topic: bool = False) -> AgentFacts:
    """An issue's facts for its agent's text, with the model's reading only where a model wrote
    it, not a template or a fallback."""
    verdict = found.verdict if isinstance(found.verdict, dict) else {}
    read = verdict.get("by") == "model"
    row = found.issue
    last_hour = found.hours[-1].count if found.hours else 0
    usual = found.baseline_per_hour
    return AgentFacts(
        source_kind=found.source_kind,
        issue_kind=row.kind,
        level=_level_name(row.level),
        count=row.count,
        first_seen_ms=row.first_seen_ms,
        last_seen_ms=row.last_seen_ms,
        rate_vs_baseline=last_hour / usual if usual else None,
        source_name=row.source.name,
        network=found.network,
        stream_name=None if row.stream is None else row.stream.name,
        image=found.image,
        title=row.title,
        changes=[(c.at_ms, c.kind, c.detail) for c in found.changes],
        summary=str(verdict.get("summary") or "") if read else None,
        cause=str(verdict.get("cause") or "") if read else None,
        next_step=str(verdict.get("next_step") or "") if read else None,
        samples=[s.text for s in found.samples],
        topic=(row.topic or None) if topic else None,
    )


def _agent_details(found: IssueDetail) -> str | None:
    verdict = found.verdict
    if _shown_action(found) is not Action.FIX or not isinstance(verdict, dict):
        return None
    facts = _agent_facts(found)
    # A fix is the model's own suggestion, so its reading is always given, as it always was.
    return agent_text(
        dataclasses.replace(
            facts,
            summary=str(verdict.get("summary") or ""),
            cause=str(verdict.get("cause") or ""),
            next_step=str(verdict.get("next_step") or ""),
        )
    )


def parse_issue_id(raw: str) -> int:
    """The issue named in a path, or a 404 for anything that cannot be one."""
    return path_id(raw, NO_SUCH_ISSUE)


_POSITIVE = "{} must be a positive whole number."


@dataclasses.dataclass(frozen=True)
class _Filters:
    """What narrows the issues, as the list and the table both take it."""

    status: str | None
    kind: str | None
    severity: str | None
    min_level: int | None
    source_id: int | None
    stream_id: int | None
    maintenance: int | None
    q: str | None
    topic: str | None
    title: str | None
    type_: str | None


def _filters_of(request: Request) -> _Filters:
    status = choice(
        request, "status", ("open", "resolved", "all"), "status must be open, resolved or all."
    )
    kind = choice(request, "kind", ("log", "observation"), "kind must be log or observation.")
    severity = choice(
        request,
        "severity",
        ("alert", "digest", "ignore"),
        "severity must be alert, digest or ignore.",
    )
    min_level = whole_number(
        request,
        "min_level",
        0,
        MAX_LEVEL,
        f"min_level must be a whole number from 0 to {MAX_LEVEL}.",
    )
    source_id = whole_number(request, "source_id", 1, MAX_ID, _POSITIVE.format("source_id"))
    stream_id = whole_number(request, "stream_id", 1, MAX_ID, _POSITIVE.format("stream_id"))
    maintenance = whole_number(request, "maintenance", 1, MAX_ID, _POSITIVE.format("maintenance"))
    q = request.query_params.get("q")
    if q is not None and not 1 <= len(q) <= MAX_SEARCH_CHARS:
        raise HTTPException(
            status_code=422, detail=f"q must be 1 to {MAX_SEARCH_CHARS} characters."
        )
    topic = request.query_params.get("topic")
    if topic is not None and not 1 <= len(topic) <= MAX_TOPIC_CHARS:
        raise HTTPException(
            status_code=422, detail=f"topic must be 1 to {MAX_TOPIC_CHARS} characters."
        )
    title = request.query_params.get("title")
    if title is not None and not 1 <= len(title) <= MAX_TITLE_CHARS:
        raise HTTPException(
            status_code=422, detail=f"title must be 1 to {MAX_TITLE_CHARS} characters."
        )
    type_ = choice(
        request,
        "type",
        TYPES,
        "type must be observation, critical, error, warning, info, debug or other.",
    )
    return _Filters(
        status, kind, severity, min_level, source_id, stream_id, maintenance, q, topic, title, type_
    )


@router.get("/api/issues")
@remembered(30)
async def issues(request: Request) -> JSONResponse:
    found = _filters_of(request)
    status, maintenance = found.status, found.maintenance
    limit = whole_number(
        request, "limit", 1, MAX_LIST, f"limit must be a whole number from 1 to {MAX_LIST}."
    )
    before_id = whole_number(request, "before_id", 1, MAX_ID, _POSITIVE.format("before_id"))
    since = whole_number(request, "since", 1, MAX_ID, _POSITIVE.format("since"))
    bucket = choice(
        request, "bucket", BUCKETS, "bucket must be needs, live, wait, stopped or aside."
    )
    after = request.query_params.get("after")
    if maintenance is not None:
        # A window's issues are shown whole, so that what the owner has already dealt with is
        # counted as the line said.
        status, bucket, after = None, None, None
    if bucket is not None and (status or "open") != "open":
        raise HTTPException(status_code=422, detail="bucket can only be given with status=open.")
    if after is not None and bucket is None:
        raise HTTPException(status_code=422, detail="after can only be given with bucket.")
    suggested = request.query_params.get("suggested")
    if suggested is not None and suggested != "1":
        raise HTTPException(status_code=422, detail="suggested must be 1.")
    if maintenance is not None:
        suggested = None
    if suggested is not None and bucket is None:
        raise HTTPException(status_code=422, detail="suggested can only be given with bucket.")
    if suggested is not None and bucket == "aside":
        raise HTTPException(status_code=422, detail="suggested cannot be given with bucket=aside.")
    totals_wanted = request.query_params.get("totals")
    if totals_wanted is not None and totals_wanted != "0":
        raise HTTPException(status_code=422, detail="totals must be 0.")
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        try:
            page = await list_issues(
                conn,
                now_ms=now_ms,
                status=status or "open",
                source_id=found.source_id,
                stream_id=found.stream_id,
                q=found.q,
                min_level=found.min_level,
                kind=found.kind,
                severity=found.severity,
                topic=found.topic,
                title=found.title,
                type_=found.type_,
                limit=DEFAULT_LIMIT if limit is None else limit,
                before_id=before_id,
                bucket=bucket,
                after=after,
                suggested=suggested is not None,
                since=since,
                maintenance=maintenance,
                with_totals=totals_wanted is None,
            )
        except ValueError:
            raise HTTPException(
                status_code=422, detail="after is not a cursor this list gave."
            ) from None
        digest_ms = (
            None
            if page.totals is None
            else next_digest_ms(now_ms, await get_notification_settings(conn))
        )
    totals: dict[str, Any] | None = None
    if page.totals is not None:
        totals = dataclasses.asdict(page.totals) | {"next_digest_ms": digest_ms}
        if page.totals.since is None:
            del totals["since"]
    return JSONResponse(
        {
            "issues": [issue_body(row) for row in page.issues],
            "next": page.next,
            "folds": [dataclasses.asdict(fold) for fold in page.folds],
            "cursor": page.cursor,
            # The hub's clock, so that a row says "Still happening" by the clock that chose its
            # group.
            "now_ms": now_ms,
            "totals": totals,
        }
    )


@router.post("/api/issues/looked")
async def looked(request: Request) -> JSONResponse:
    """Note that the owner is looking at the issues now, and answer the time they looked before
    this visit, from which the page counts what changed."""
    async with request.app.state.engine.begin() as conn:
        since_ms = await record_look(conn, request.app.state.clock())
    return JSONResponse({"since_ms": since_ms})


def window_body(window: Window) -> dict[str, Any]:
    return {
        "onset_ms": window.onset_ms,
        "trigger": window.trigger,
        "lines": [{"at_ms": at, "text": text} for at, text in window.lines],
    }


def _linked_body(change: LinkedChange) -> dict[str, Any]:
    return {
        "at_ms": change.at_ms,
        "before_ms": change.before_ms,
        "kind": change.kind,
        "relation": change.relation,
        "host": {"id": change.host_id, "name": change.host},
        "stream": None
        if change.stream_id is None
        else {"id": change.stream_id, "name": change.stream},
        "detail": change.detail,
    }


def _spike_body(spike: Spike) -> dict[str, Any]:
    return {
        "start_ms": spike.start_ms,
        "end_ms": spike.end_ms,
        "lines": spike.lines,
        "usual": spike.usual,
        "times_usual": spike.times_usual,
        "top": [
            {"count": g.count, "times_usual": g.times_usual, "example": g.example}
            for g in spike.top
        ],
    }


async def _detail(request: Request, wanted: int) -> JSONResponse:
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await issue_detail(conn, wanted, now_ms=now_ms)
        status = await model_status(conn, request.app.state.box, now_ms)
        times = (await read_times(conn, [wanted], now_ms)).get(wanted)
        fixes = await read_fixes(conn, wanted)
        hold = await read_hold(conn, wanted)
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    assessment = assessment_body(found.verdict)
    if assessment is not None:
        shown = _shown_action(found)
        assessment["action"] = None if shown is None else str(shown)
    body = issue_body(found.issue)
    body.update(
        samples=[dataclasses.asdict(s) for s in found.samples],
        hours=[dataclasses.asdict(h) for h in found.hours],
        baseline_per_hour=found.baseline_per_hour,
        events=[dataclasses.asdict(e) for e in found.events],
        changes=[dataclasses.asdict(c) for c in found.changes],
        first_logged_ms=found.first_logged_ms,
        last_logged_ms=found.last_logged_ms,
        assessment=assessment,
        source_first_read_ms=found.source_first_read_ms,
        model=dataclasses.asdict(status),
        agent_details=_agent_details(found),
        related_issues=[issue_body(row) for row in found.related],
        before=_before_body(times, fixes),
        fix=_fix_body(fixes.now),
        can_say_fix=fixes.may_write,
        hold=None if hold is None else dataclasses.asdict(hold),
        last_fix=None
        if fixes.last is None
        else dataclasses.asdict(fixes.last) | {"last_time": fixes.last_time},
        windows=[window_body(w) for w in found.windows],
        linked_changes=[_linked_body(c) for c in found.linked],
        spike=None if found.spike is None else _spike_body(found.spike),
        episodes=None
        if found.episodes is None
        else {name: dataclasses.asdict(e) for name, e in found.episodes.items()},
    )
    return JSONResponse(body)


# The furthest into the table a page may start: far beyond any hub, and a bound on the scan.
MAX_OFFSET = 1_000_000


# Registered before /api/issues/{issue_id}, which would otherwise take the path.
@router.get("/api/issues/table")
@remembered(30)
async def issue_table(request: Request) -> JSONResponse:
    """A page of the table, sorted and grouped by the hub over every row that matches."""
    if request.query_params.get("bucket") is not None:
        raise HTTPException(status_code=422, detail="bucket is not taken by the table.")
    found = _filters_of(request)
    sort = choice(
        request, "sort", TABLE_SORTS, "sort must be issue, host, svc, state, began, last or seen."
    )
    direction = choice(request, "dir", ("asc", "desc"), "dir must be asc or desc.")
    group = choice(request, "group", TABLE_GROUPS, "group must be none, todo or host.")
    offset = whole_number(
        request, "offset", 0, MAX_OFFSET, f"offset must be a whole number from 0 to {MAX_OFFSET}."
    )
    limit = whole_number(
        request, "limit", 1, MAX_LIST, f"limit must be a whole number from 1 to {MAX_LIST}."
    )
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        page = await table_page(
            conn,
            now_ms=now_ms,
            status=found.status or "open",
            source_id=found.source_id,
            stream_id=found.stream_id,
            q=found.q,
            min_level=found.min_level,
            kind=found.kind,
            severity=found.severity,
            topic=found.topic,
            title=found.title,
            type_=found.type_,
            maintenance=found.maintenance,
            sort=sort or "state",
            descending=direction == "desc",
            group=group or "none",
            offset=offset or 0,
            limit=DEFAULT_LIMIT if limit is None else limit,
        )
    return JSONResponse(
        {
            "issues": [issue_body(row) for row in page.issues],
            "total": page.total,
            "offset": offset or 0,
            "groups": [dataclasses.asdict(g) for g in page.groups],
            "now_ms": now_ms,
        }
    )


NOT_FOR_PROBLEMS = "{} is not taken by the problems, which a tab holds."


# Registered before /api/issues/{issue_id}, which would otherwise take the path.
@router.get("/api/issues/problems")
@remembered(30)
async def issue_problems(request: Request) -> JSONResponse:
    """A page of the Issues table, one row for each problem under a tab, sorted by the hub over
    every problem that matches, with how many problems each tab holds under the same filters."""
    for name in ("status", "bucket"):
        if request.query_params.get(name) is not None:
            raise HTTPException(status_code=422, detail=NOT_FOR_PROBLEMS.format(name))
    found = _filters_of(request)
    tab = choice(request, "tab", TABS, "tab must be needs, ongoing, quiet, aside or resolved.")
    sort = choice(
        request, "sort", PROBLEM_SORTS, "sort must be issue, host, svc, state, began, last or seen."
    )
    direction = choice(request, "dir", ("asc", "desc"), "dir must be asc or desc.")
    offset = whole_number(
        request, "offset", 0, MAX_OFFSET, f"offset must be a whole number from 0 to {MAX_OFFSET}."
    )
    limit = whole_number(
        request, "limit", 1, MAX_LIST, f"limit must be a whole number from 1 to {MAX_LIST}."
    )
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        page = await problem_page(
            conn,
            now_ms=now_ms,
            tab=tab or "needs",
            source_id=found.source_id,
            stream_id=found.stream_id,
            q=found.q,
            min_level=found.min_level,
            kind=found.kind,
            severity=found.severity,
            topic=found.topic,
            title=found.title,
            type_=found.type_,
            maintenance=found.maintenance,
            sort=sort or "state",
            descending=direction == "desc",
            offset=offset or 0,
            limit=DEFAULT_LIMIT if limit is None else limit,
        )
    return JSONResponse(
        {
            "problems": [dataclasses.asdict(problem) for problem in page.problems],
            "total": page.total,
            "offset": offset or 0,
            "tab": tab or "needs",
            "tabs": page.tabs,
            "now_ms": now_ms,
        }
    )


# The issues of a group a report holds: enough for any group seen so far, and a bound on the
# reads and on the text the owner pastes.
MAX_GROUP_DETAILS = 100
# As many as a row of the table carries for an action on its whole problem.
MAX_GROUP_IDS = 1_000
GROUP_IDS = f"ids must list 1 to {MAX_GROUP_IDS} issues."


class GroupIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[StrictInt]


@router.post("/api/issues/agent-details")
async def group_agent_details(request: Request, body: GroupIds) -> JSONResponse:
    """One text for the owner's own agent about a group of related issues, each in a section of
    its own, built as an issue's alone is but whatever the model suggested. The ids are those the
    group's row lists, so that the report holds what the owner sees as the group."""
    wanted = list(dict.fromkeys(body.ids))
    if not 1 <= len(wanted) <= MAX_GROUP_IDS or not all(1 <= i <= MAX_ID for i in wanted):
        raise HTTPException(status_code=422, detail=GROUP_IDS)
    now_ms = request.app.state.clock()
    sections: list[AgentFacts] = []
    unread = 0
    async with request.app.state.engine.connect() as conn:
        for issue_id in wanted:
            if len(sections) == MAX_GROUP_DETAILS:
                break
            found = await issue_detail(conn, issue_id, now_ms=now_ms)
            if found is None:
                # Forgotten by housekeeping since the row was read.
                unread += 1
                continue
            sections.append(_agent_facts(found, topic=True))
    return JSONResponse(
        {
            "text": group_text(sections, members=len(wanted), unread=unread) if sections else None,
            "members": len(wanted),
            "included": len(sections),
            "unread": unread,
        }
    )


@router.get("/api/issues/{issue_id}")
async def issue(request: Request, issue_id: str) -> JSONResponse:
    return await _detail(request, parse_issue_id(issue_id))


@router.get("/api/issues/{issue_id}/group")
async def issue_group(request: Request, issue_id: str) -> JSONResponse:
    """The issue's topic group, whole: its host's issues of its topic under every tab, with those
    resolved this time, for the group's pane."""
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.connect() as conn:
        try:
            found = await topic_group(conn, wanted, now_ms=request.app.state.clock())
        except LookupError:
            raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE) from None
    if found is None:
        raise HTTPException(status_code=404, detail=NOT_IN_A_GROUP)
    return JSONResponse(group_json(found))


@router.post("/api/issues/{issue_id}/assess")
async def assess(request: Request, issue_id: str) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    state = request.app.state
    found = await assess_issue(
        state.engine,
        state.box,
        wanted,
        state.clock(),
        redactor=state.redactor,
        assessing=state.assessing,
    )
    if found.refused == NO_SUCH_ISSUE:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    if found.refused == ALREADY_ASSESSING:
        raise HTTPException(status_code=409, detail=ALREADY_ASSESSING)
    if found.refused is not None:
        raise HTTPException(status_code=422, detail=found.refused)
    return await _detail(request, wanted)


# --- actions -----------------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


# The owner's own words for why, kept with the event so that they remember later.
MAX_REASON = 300


class Reason(_Body):
    reason: StrictStr | None = None
    # Why, at one tap, beside or in place of the words.
    why: Literal["expected", "noise", "will_fix", "not_mine"] | None = None
    # The conversation's turn whose offer the owner is taking, which the event then tells.
    conversation_turn: StrictInt | None = None


_MUTE_OFFERS = ("mute_hour", "mute_day", "mute_week")


class Mute(Reason):
    # Required, so that a page that forgets it does not mute for ever.
    for_minutes: StrictInt | None


def _reason(body: Reason | None) -> str | None:
    raw = None if body is None else body.reason
    if raw is None:
        return None
    text = " ".join(raw.split())
    if len(text) > MAX_REASON:
        raise HTTPException(
            status_code=422, detail=f"reason must be at most {MAX_REASON} characters."
        )
    return text or None


class Pin(_Body):
    pin: Literal["alert", "digest", "ignore"] | None
    conversation_turn: StrictInt | None = None


async def _after(
    conn: AsyncConnection,
    turn: int | None,
    issue_id: int,
    offers: set[str],
    event_type: str,
) -> None:
    """Tell the event just written as taken from a conversation, when the turn offered it for
    this issue; a turn that did not is passed over, and the action stands as the owner's own."""
    if turn is not None and await conversations.offered(conn, turn, issue_id, offers):
        await conversations.mark_after(conn, issue_id, event_type)


async def _row_body(request: Request, issue_id: int) -> dict[str, Any]:
    async with request.app.state.engine.connect() as conn:
        found = await issue_row(conn, issue_id, now_ms=request.app.state.clock())
    if found is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)
    return issue_body(found)


async def _answer(request: Request, issue_id: int) -> JSONResponse:
    return JSONResponse(await _row_body(request, issue_id))


def _found(done: bool) -> None:
    if not done:
        raise HTTPException(status_code=404, detail=NO_SUCH_ISSUE)


async def _offer(request: Request, issue_id: int) -> dict[str, Any]:
    """What to add to an action's answer when it has just made calibration's condition true for
    the issue's stream: the suggestion to send its log issues to the digest, to be asked where
    the owner is. Made after the action, in a transaction of its own, and never its failure."""
    now_ms: int = request.app.state.clock()
    i = issues_table.c
    try:
        async with request.app.state.engine.begin() as conn:
            # Only a log issue that is no hard rule says anything of its stream's log issues.
            stream_id = await conn.scalar(
                select(i.stream_id)
                .select_from(issues_table)
                .where(i.id == issue_id, i.kind == "log", i.hard_rule.is_(False))
            )
            if stream_id is None:
                return {}
            found = await offer_now(conn, stream_id, now_ms)
            if found is None:
                return {}
            _, streams = await suggestion_names(conn, [found])
    except Exception as exc:
        log_unexpected(logger, "an offer after an action", exc)
        return {}
    return {
        "offer": {
            "id": found.id,
            "revision": found.revision,
            "title": found.title,
            "why": found.why,
            "stream": {"id": stream_id, "name": streams.get(stream_id, "")},
        }
    }


ActionKind = Literal["resolve", "mute", "unmute", "pin", "ignore", "reopen"]


@dataclasses.dataclass(frozen=True)
class _What:
    """One action as the owner asked it, for one issue or for many."""

    kind: ActionKind
    until_ms: int | None = None
    pin: Literal["alert", "digest", "ignore"] | None = None
    reason: str | None = None
    why: str | None = None
    turn: int | None = None


@dataclasses.dataclass(frozen=True)
class _Applied:
    outcome: Literal["done", "skipped", "no_such_issue", "not_a_log_pattern"]
    rule_id: int | None = None


async def _apply(conn: AsyncConnection, wanted: int, what: _What, now_ms: int) -> _Applied:
    """The one place an owner's action on an issue is written, whether the issue's own route or
    the list's acting on many asked for it, so that both write exactly the same."""
    if what.kind == "mute":
        done = await actions.set_mute(
            conn, wanted, what.until_ms, now_ms=now_ms, reason=what.reason, why=what.why
        )
        if done:
            await _after(conn, what.turn, wanted, set(_MUTE_OFFERS), "muted")
        return _Applied("done" if done else "no_such_issue")
    if what.kind == "unmute":
        done = await actions.set_mute(conn, wanted, None, now_ms=now_ms)
        return _Applied("done" if done else "no_such_issue")
    if what.kind == "pin":
        done = await actions.set_pin(conn, wanted, what.pin, now_ms)
        if done and what.pin is not None:
            await _after(conn, what.turn, wanted, {f"pin_{what.pin}"}, "pinned")
        return _Applied("done" if done else "no_such_issue")
    if what.kind == "resolve":
        was = await conn.scalar(select(issues_table.c.status).where(issues_table.c.id == wanted))
        done = await actions.resolve(conn, wanted, now_ms, reason=what.reason, why=what.why)
        if not done:
            return _Applied("no_such_issue")
        await _after(conn, what.turn, wanted, {"resolve"}, "resolved")
        # Whether this request resolved it, so that a list acting on many does not count one a
        # pass or another tab resolved first.
        return _Applied("skipped" if was == "resolved" else "done")
    if what.kind == "reopen":
        reopened = await actions.reopen(conn, wanted, now_ms)
        if reopened is None:
            return _Applied("no_such_issue")
        return _Applied("done" if reopened else "skipped")
    outcome, rule_id = await actions.ignore(conn, wanted, now_ms, reason=what.reason, why=what.why)
    if outcome is actions.Ignored.NO_SUCH_ISSUE:
        return _Applied("no_such_issue")
    if outcome is actions.Ignored.NOT_A_LOG_PATTERN:
        return _Applied("not_a_log_pattern")
    if outcome is actions.Ignored.DONE:
        await _after(conn, what.turn, wanted, {"ignore_pattern"}, "ignored")
    return _Applied("done", rule_id)


def _offers(what: _What) -> bool:
    """Whether the action may have made calibration's condition true for the issue's stream."""
    if what.kind == "mute":
        # A mute that says the owner is dealing with it is no sign of noise.
        return what.why not in actions.ACTING_ON_IT
    if what.kind == "pin":
        return what.pin in ("digest", "ignore")
    return what.kind == "ignore"


def _until(now_ms: int, minutes: int | None) -> int:
    if minutes is not None and not actions.mute_minutes_ok(minutes):
        raise HTTPException(status_code=422, detail=MUTE_RANGE)
    return MUTED_FOREVER if minutes is None else now_ms + minutes * _MINUTE_MS


async def _one(request: Request, issue_id: str, what: _What) -> dict[str, Any]:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        applied = await _apply(conn, wanted, what, request.app.state.clock())
    _found(applied.outcome != "no_such_issue")
    if applied.outcome == "not_a_log_pattern":
        raise HTTPException(status_code=409, detail=NOT_A_LOG_PATTERN)
    body = await _row_body(request, wanted)
    if what.kind in ("resolve", "reopen"):
        body["changed"] = applied.outcome == "done"
    if what.kind == "ignore":
        body["rule_id"] = applied.rule_id
    return body | (await _offer(request, wanted) if _offers(what) else {})


@router.post("/api/issues/{issue_id}/mute")
async def mute(request: Request, issue_id: str, body: Mute) -> JSONResponse:
    until = _until(request.app.state.clock(), body.for_minutes)
    what = _What(
        "mute", until_ms=until, reason=_reason(body), why=body.why, turn=body.conversation_turn
    )
    return JSONResponse(await _one(request, issue_id, what))


@router.post("/api/issues/{issue_id}/unmute")
async def unmute(request: Request, issue_id: str) -> JSONResponse:
    return JSONResponse(await _one(request, issue_id, _What("unmute")))


@router.post("/api/issues/{issue_id}/pin")
async def pin(request: Request, issue_id: str, body: Pin) -> JSONResponse:
    what = _What("pin", pin=body.pin, turn=body.conversation_turn)
    return JSONResponse(await _one(request, issue_id, what))


@router.post("/api/issues/{issue_id}/resolve")
async def resolve(request: Request, issue_id: str, body: Reason | None = None) -> JSONResponse:
    what = _What(
        "resolve",
        reason=_reason(body),
        why=None if body is None else body.why,
        turn=None if body is None else body.conversation_turn,
    )
    return JSONResponse(await _one(request, issue_id, what))


NO_ACTION_FOR_REASON = "There is no resolve, mute or ignore of yours to give a reason for."


@router.post("/api/issues/{issue_id}/reason")
async def reason(request: Request, issue_id: str, body: Reason) -> JSONResponse:
    """A reason given after the action, as its toast offers."""
    wanted = parse_issue_id(issue_id)
    text = _reason(body)
    if text is None and body.why is None:
        raise HTTPException(status_code=422, detail="reason must not be empty.")
    async with request.app.state.engine.begin() as conn:
        done = await actions.give_reason(conn, wanted, text, body.why)
    _found(done is not None)
    if not done:
        raise HTTPException(status_code=409, detail=NO_ACTION_FOR_REASON)
    return await _answer(request, wanted)


NO_RESOLVE_TO_FIX = "Only an issue you resolved can say what fixed it."


class FixNote(_Body):
    text: StrictStr


async def _keep_fix(request: Request, issue_id: str, text: str | None) -> JSONResponse:
    wanted = parse_issue_id(issue_id)
    async with request.app.state.engine.begin() as conn:
        done = await set_fix(conn, wanted, text, request.app.state.clock())
    _found(done is not None)
    if not done:
        raise HTTPException(status_code=409, detail=NO_RESOLVE_TO_FIX)
    return await _answer(request, wanted)


@router.put("/api/issues/{issue_id}/fix")
async def keep_fix(request: Request, issue_id: str, body: FixNote) -> JSONResponse:
    """What the owner says fixed the issue, kept with their resolve of it."""
    text = " ".join(body.text.split())
    if not 1 <= len(text) <= MAX_REASON:
        raise HTTPException(status_code=422, detail=f"text must be 1 to {MAX_REASON} characters.")
    return await _keep_fix(request, issue_id, text)


@router.delete("/api/issues/{issue_id}/fix")
async def remove_fix(request: Request, issue_id: str) -> JSONResponse:
    return await _keep_fix(request, issue_id, None)


@router.post("/api/issues/{issue_id}/reopen")
async def reopen(request: Request, issue_id: str) -> JSONResponse:
    return JSONResponse(await _one(request, issue_id, _What("reopen")))


@router.post("/api/issues/{issue_id}/ignore")
async def ignore(request: Request, issue_id: str, body: Reason | None = None) -> JSONResponse:
    what = _What(
        "ignore",
        reason=_reason(body),
        why=None if body is None else body.why,
        turn=None if body is None else body.conversation_turn,
    )
    return JSONResponse(await _one(request, issue_id, what))


# The most a selection holds, as the Issues list lets the owner select at most this many.
MAX_BULK = 1000
_FAILED = {"no_such_issue": NO_SUCH_ISSUE, "not_a_log_pattern": NOT_A_LOG_PATTERN}


class Bulk(_Body):
    action: ActionKind
    ids: list[StrictInt]
    for_minutes: StrictInt | None = None
    pin: Literal["alert", "digest", "ignore"] | None = None
    reason: StrictStr | None = None
    why: Literal["expected", "noise", "will_fix", "not_mine"] | None = None
    # The conversation's turn whose offer the owner is taking, for every issue it named.
    conversation_turn: StrictInt | None = None


def _bulk_what(body: Bulk, now_ms: int) -> _What:
    if not 0 < len(body.ids) <= MAX_BULK or len(set(body.ids)) != len(body.ids):
        raise HTTPException(status_code=422, detail=f"Give 1 to {MAX_BULK} issues, each once.")
    given = body.model_fields_set
    # Required, as on the issue's own route, so that a page that forgets it does not mute for
    # ever or unpin.
    if body.action == "mute" and "for_minutes" not in given:
        raise HTTPException(status_code=422, detail=MUTE_RANGE)
    if body.action == "pin" and "pin" not in given:
        raise HTTPException(status_code=422, detail="Choose a pin.")
    reason = _reason(Reason(reason=body.reason))
    return _What(
        body.action,
        until_ms=_until(now_ms, body.for_minutes) if body.action == "mute" else None,
        pin=body.pin,
        reason=reason,
        why=body.why,
        turn=body.conversation_turn,
    )


def _stream_of(found: IssueRow) -> int | None:
    return None if found.stream is None else found.stream.id


@router.post("/api/issues/actions")
async def act_on_many(request: Request, body: Bulk) -> JSONResponse:
    """The list's action on a selection, in one request and one transaction: each issue in a
    savepoint of its own, so that one that cannot be acted on stops nothing after it."""
    now_ms: int = request.app.state.clock()
    what = _bulk_what(body, now_ms)
    applied: list[tuple[int, _Applied]] = []
    async with request.app.state.engine.begin() as conn:
        for wanted in body.ids:
            if not 0 < wanted <= MAX_ID:
                applied.append((wanted, _Applied("no_such_issue")))
                continue
            async with conn.begin_nested():
                applied.append((wanted, await _apply(conn, wanted, what, now_ms)))
    results: list[dict[str, Any]] = []
    offered: set[int] = set()
    async with request.app.state.engine.connect() as conn:
        rows = {
            wanted: await issue_row(conn, wanted, now_ms=now_ms)
            for wanted, done in applied
            if done.outcome in ("done", "skipped")
        }
    for wanted, done in applied:
        found = rows.get(wanted)
        if found is None:
            failed = _FAILED.get(done.outcome, NO_SUCH_ISSUE)
            results.append({"id": wanted, "outcome": "failed", "detail": failed})
            continue
        issue = issue_body(found)
        if what.kind == "ignore":
            issue["rule_id"] = done.rule_id
        # Asked once for each stream, so that a selection of one service's issues brings the
        # offer once and not once for each.
        if done.outcome == "done" and _offers(what) and _stream_of(found) not in offered:
            offer = await _offer(request, wanted)
            if offer:
                offered.add(offer["offer"]["stream"]["id"])
                issue |= offer
        results.append({"id": wanted, "outcome": done.outcome, "issue": issue})
    return JSONResponse({"results": results})


# --- ignore rules ------------------------------------------------------------------------------


class NewRule(_Body):
    kind: Literal["stream", "regex"]
    stream_id: StrictInt | None = None
    value: StrictStr | None = None
    note: StrictStr | None = None


@router.get("/api/ignore-rules")
@remembered(None)
async def ignore_rules(request: Request) -> JSONResponse:
    async with request.app.state.engine.connect() as conn:
        found = await actions.list_rules(conn)
    return JSONResponse({"rules": [dataclasses.asdict(rule) for rule in found]})


@router.post("/api/ignore-rules")
async def add_ignore_rule(request: Request, body: NewRule) -> JSONResponse:
    value = (body.value or "") if body.kind == "regex" else ""
    problem = actions.rule_problem(
        kind=body.kind, stream_id=body.stream_id, value=value, note=body.note
    )
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)
    async with request.app.state.engine.begin() as conn:
        if body.stream_id is not None and not (
            1 <= body.stream_id <= MAX_ID and await actions.stream_exists(conn, body.stream_id)
        ):
            raise HTTPException(status_code=422, detail=NO_SUCH_STREAM)
        made, resolved = await actions.add_rule(
            conn,
            kind=body.kind,
            stream_id=body.stream_id,
            value=value,
            note=body.note,
            now_ms=request.app.state.clock(),
        )
    return JSONResponse(status_code=201, content=dataclasses.asdict(made) | {"resolved": resolved})


@router.delete("/api/ignore-rules/{rule_id}")
async def delete_ignore_rule(request: Request, rule_id: str) -> Response:
    wanted = path_id(rule_id, NO_SUCH_RULE)
    async with request.app.state.engine.begin() as conn:
        if not await actions.delete_rule(conn, wanted):
            raise HTTPException(status_code=404, detail=NO_SUCH_RULE)
    return Response(status_code=204)
