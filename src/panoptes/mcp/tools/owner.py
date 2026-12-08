"""The owner's acts, under `owner`, which only the owner's own app holds (`oauth/clients.py`'s
`owner_allowed`): what the web app's buttons do, through the same store functions as its routes
(`api/issues.py`, `facts.py`, `suggestions.py`, `quiet_hours.py`, `streams.py`, `routines.py`),
with the same checks and the web's own sentences when one refuses. Each is the owner's own act,
so learning reads it as it reads one from the web app. None answers with the owner's words.

Settings, sources, notification channels and sign-in have no tool here: those stay in the web
app, whatever a grant holds.
"""

from typing import Annotated, Any, Literal, cast

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select

from panoptes.auth.grants import Scope
from panoptes.db.schema import issues, sources, streams
from panoptes.mcp.models import (
    IssueActed,
    IssueAction,
    Named,
    PlaceHost,
    Places,
    PlaceStream,
    QuietHoursList,
    QuietLine,
    QuietText,
    Refusal,
    Result,
    RoutineLine,
    RoutineRun,
    Routines,
    RoutineText,
    Severity,
    StreamNamed,
    SuggestionLine,
    Suggestions,
    SuggestionText,
    Tuned,
)
from panoptes.mcp.present import ACT_BYTES, RESOURCE_BYTES
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.mcp.tools.read import Id
from panoptes.notify import push
from panoptes.store import actions, facts, quiet_hours
from panoptes.store import notify as notify_store
from panoptes.store import routines as routine_store
from panoptes.store import suggestions as suggestion_store
from panoptes.store.notify import get_notification_settings
from panoptes.store.suggestions import Outcome
from panoptes.store.views import MUTED_FOREVER

__all__ = ["OWNER_TOOLS"]

_MINUTE_MS = 60_000
_OWNER = frozenset({Scope.READ, Scope.OWNER})
_ACTS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
SAY_MINUTES = "Say for how many minutes to mute, or null for until you unmute it."
SAY_PIN = "Say which pin, or null to take the pin off."
NO_REASON = "reason must not be empty."


class IssueActArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Id
    action: IssueAction
    # Each needed only by the action it belongs to; present but null means "until unmuted" and
    # "no pin", so that leaving one out is never read as either.
    minutes: StrictInt | None = None
    pin: Severity | None = None
    reason: Annotated[StrictStr, Field(max_length=4_000)] | None = None


def _not_found(issue_id: int) -> Refusal:
    return Refusal(code="not_found", detail=f"There is no issue {issue_id}.")


async def act_on_issue(call: ToolCall) -> Result:
    args = cast(IssueActArguments, call.arguments)
    given = args.model_fields_set
    try:
        reason = actions.owner_reason(args.reason)
    except ValueError as refused:
        return Refusal(code="invalid", detail=str(refused))
    issue_id, now_ms = args.id, call.now_ms
    acted = IssueActed(issue_id=issue_id, action=args.action)
    async with call.state.engine.begin() as conn:
        match args.action:
            case "resolve":
                was = await conn.scalar(select(issues.c.status).where(issues.c.id == issue_id))
                if not await actions.resolve(conn, issue_id, now_ms, reason=reason):
                    return _not_found(issue_id)
                return acted.model_copy(update={"again": was == "resolved"})
            case "reopen":
                reopened = await actions.reopen(conn, issue_id, now_ms)
                if reopened is None:
                    return _not_found(issue_id)
                return acted.model_copy(update={"again": not reopened})
            case "mute":
                if "minutes" not in given:
                    return Refusal(code="invalid", detail=SAY_MINUTES)
                minutes = args.minutes
                if minutes is not None and not actions.mute_minutes_ok(minutes):
                    return Refusal(code="invalid", detail=actions.MUTE_RANGE)
                until = MUTED_FOREVER if minutes is None else now_ms + minutes * _MINUTE_MS
                found = await actions.set_mute(conn, issue_id, until, now_ms=now_ms, reason=reason)
            case "unmute":
                found = await actions.set_mute(conn, issue_id, None, now_ms=now_ms)
            case "pin":
                if "pin" not in given:
                    return Refusal(code="invalid", detail=SAY_PIN)
                found = await actions.set_pin(conn, issue_id, args.pin, now_ms)
            case "ignore":
                outcome, rule_id = await actions.ignore(conn, issue_id, now_ms, reason=reason)
                if outcome is actions.Ignored.NO_SUCH_ISSUE:
                    return _not_found(issue_id)
                if outcome is actions.Ignored.NOT_A_LOG_PATTERN:
                    return Refusal(code="invalid", detail=actions.NOT_A_LOG_PATTERN)
                return acted.model_copy(update={"rule_id": rule_id})
            case "reason":
                if reason is None:
                    return Refusal(code="invalid", detail=NO_REASON)
                kept = await actions.give_reason(conn, issue_id, reason)
                if kept is None:
                    return _not_found(issue_id)
                if not kept:
                    return Refusal(code="invalid", detail=actions.NO_ACTION_FOR_REASON)
                found = True
    if not found:
        return _not_found(issue_id)
    return acted


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RuleArguments(_Arguments):
    action: Literal["add", "remove"]
    id: Id | None = None
    kind: Literal["stream", "regex"] | None = None
    stream_id: Id | None = None
    value: Annotated[StrictStr, Field(max_length=4_000)] | None = None
    note: Annotated[StrictStr, Field(max_length=4_000)] | None = None


class FactArguments(_Arguments):
    action: Literal["add", "change", "remove"]
    id: Id | None = None
    text: Annotated[StrictStr, Field(max_length=4_000)] | None = None
    source_id: Id | None = None
    stream_id: Id | None = None


class SuggestionArguments(_Arguments):
    action: Literal["accept", "dismiss", "undo"]
    id: Id
    # As the app showed it, so that a decision is never made on a row changed meanwhile.
    revision: Annotated[StrictInt, Field(ge=0)]


class HoursArguments(_Arguments):
    action: Literal["remove"]
    id: Id


class StreamPinArguments(_Arguments):
    id: Id
    pin: Severity | None = None


class RoutineArguments(_Arguments):
    action: Literal["rename", "on_miss", "forget"]
    id: Id
    name: Annotated[StrictStr, Field(max_length=4_000)] | None = None
    on_miss: StrictStr | None = None


NO_SUCH_RULE = "There is no such ignore rule."
NO_SUCH_STREAM = "There is no such stream."
NO_SUCH_FACT = "There is no such fact."
NO_SUCH_SCOPE = "There is no such host or stream."
NO_SUCH_SUGGESTION = "There is no such suggestion."
NO_SUCH_HOURS = "There are no such quiet hours."
NO_SUCH_ROUTINE = "There is no such routine."
SAY_ID = "Say which one, by its id."
SAY_KIND = "Say which kind of rule: stream or regex."
SAY_TEXT = "Write the fact first."
_FACT_SENTENCES = (facts.EMPTY, facts.TOO_LONG, facts.HOLDS_SECRET, facts.FULL)


def _missing(detail: str) -> Refusal:
    return Refusal(code="not_found", detail=detail)


def _invalid(detail: str) -> Refusal:
    return Refusal(code="invalid", detail=detail)


async def ignore_rule(call: ToolCall) -> Result:
    args = cast(RuleArguments, call.arguments)
    if args.action == "remove":
        if args.id is None:
            return _invalid(SAY_ID)
        async with call.state.engine.begin() as conn:
            if not await actions.delete_rule(conn, args.id):
                return _missing(NO_SUCH_RULE)
        return Tuned(what="ignore_rule", id=args.id, action="remove")
    if args.kind is None:
        return _invalid(SAY_KIND)
    value = (args.value or "") if args.kind == "regex" else ""
    problem = actions.rule_problem(
        kind=args.kind, stream_id=args.stream_id, value=value, note=args.note
    )
    if problem is not None:
        return _invalid(problem)
    async with call.state.engine.begin() as conn:
        if args.stream_id is not None and not await actions.stream_exists(conn, args.stream_id):
            return _missing(NO_SUCH_STREAM)
        made, resolved = await actions.add_rule(
            conn,
            kind=args.kind,
            stream_id=args.stream_id,
            value=value,
            note=args.note,
            now_ms=call.now_ms,
        )
    return Tuned(what="ignore_rule", id=made.id, action="add", resolved=resolved)


async def fact(call: ToolCall) -> Result:
    args = cast(FactArguments, call.arguments)
    engine = call.state.engine
    if args.action == "remove":
        if args.id is None:
            return _invalid(SAY_ID)
        async with engine.begin() as conn:
            if not await facts.remove(conn, args.id):
                return _missing(NO_SUCH_FACT)
        return Tuned(what="fact", id=args.id, action="remove")
    if args.text is None:
        return _invalid(SAY_TEXT)
    async with engine.connect() as conn:
        problem = await facts.text_problem(conn, call.state.box, args.text)
    if problem is not None:
        return _invalid(problem)
    if args.action == "change":
        if args.id is None:
            return _invalid(SAY_ID)
        async with engine.begin() as conn:
            if not await facts.edit(conn, args.id, args.text):
                return _missing(NO_SUCH_FACT)
        return Tuned(what="fact", id=args.id, action="change")
    try:
        async with facts.write_locked(engine) as conn:
            created = await facts.add(
                conn,
                text=args.text,
                source_id=args.source_id,
                stream_id=args.stream_id,
                now_ms=call.now_ms,
            )
    except ValueError as error:
        if str(error) in _FACT_SENTENCES:
            return _invalid(str(error))
        return _missing(NO_SUCH_SCOPE)
    return Tuned(what="fact", id=created, action="add")


async def suggestion(call: ToolCall) -> Result:
    args = cast(SuggestionArguments, call.arguments)
    engine, now_ms = call.state.engine, call.now_ms
    match args.action:
        case "accept":
            decided = await suggestion_store.accept(engine, args.id, args.revision, now_ms)
        case "undo":
            decided = await suggestion_store.undo(engine, args.id, args.revision, now_ms)
        case "dismiss":
            async with engine.begin() as conn:
                decided = await suggestion_store.dismiss(conn, args.id, args.revision, now_ms)
    if decided.outcome is Outcome.NO_SUCH:
        return _missing(NO_SUCH_SUGGESTION)
    if decided.outcome is not Outcome.DONE or decided.suggestion is None:
        # Decided meanwhile, or at another revision than the app showed: read it again.
        return Refusal(code="stale", detail=decided.sentence or NO_SUCH_SUGGESTION)
    return Tuned(
        what="suggestion",
        id=args.id,
        action=args.action,
        revision=decided.suggestion.revision,
        said=decided.sentence,
    )


async def quiet_hours_tool(call: ToolCall) -> Result:
    args = cast(HoursArguments, call.arguments)
    async with call.state.engine.begin() as conn:
        if not await quiet_hours.remove(conn, args.id):
            return _missing(NO_SUCH_HOURS)
    return Tuned(what="quiet_hours", id=args.id, action="remove")


async def pin_stream(call: ToolCall) -> Result:
    args = cast(StreamPinArguments, call.arguments)
    if "pin" not in args.model_fields_set:
        return _invalid(SAY_PIN)
    async with call.state.engine.begin() as conn:
        if not await actions.set_stream_pin(conn, args.id, args.pin, call.now_ms):
            return _missing(NO_SUCH_STREAM)
    return Tuned(what="stream", id=args.id, action="pin")


async def routine(call: ToolCall) -> Result:
    args = cast(RoutineArguments, call.arguments)
    if args.action == "rename" and (problem := routine_store.name_problem(args.name)):
        return _invalid(problem)
    if args.action == "on_miss" and args.on_miss not in routine_store.ON_MISS:
        return _invalid(routine_store.CHOICE)
    async with call.state.engine.begin() as conn:
        if args.action == "forget":
            if not await routine_store.forget(conn, args.id, call.now_ms):
                return _missing(NO_SUCH_ROUTINE)
        else:
            if await routine_store.get(conn, args.id) is None:
                return _missing(NO_SUCH_ROUTINE)
            if args.action == "rename" and args.name is not None:
                await routine_store.rename(conn, args.id, args.name.strip())
            if args.action == "on_miss" and args.on_miss is not None:
                await routine_store.set_on_miss(conn, args.id, args.on_miss)
    return Tuned(what="routine", id=args.id, action=args.action)


class TuningArguments(_Arguments):
    part: Literal["suggestions", "quiet_hours", "places"]


# A decided suggestion is shown as the web shows it: accepted or dismissed. The rest never are.
_SHOWN = {"open", "accepted", "dismissed"}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


async def _suggestions(call: ToolCall) -> Result:
    async with call.state.engine.connect() as conn:
        found = await suggestion_store.listing(conn, call.now_ms)
        shown = [s for s in found.open + found.recent if s.status.value in _SHOWN]
        hosts, streams = await suggestion_store.names(conn, shown)
    lines = []
    for s in shown:
        by_assistant = suggestion_store.by_assistant(s.kind)
        lines.append(
            SuggestionLine(
                id=s.id,
                kind=s.kind,
                status=cast(Any, s.status.value),
                revision=s.revision,
                created_ms=s.created_ms,
                decided_ms=s.decided_ms,
                undoable=suggestion_store.undoable(s),
                by_assistant=by_assistant,
                host_id=s.source_id,
                stream_id=s.stream_id,
                issue_id=s.issue_id,
                untrusted=SuggestionText(
                    title=s.title,
                    why=s.why,
                    host=None if s.source_id is None else hosts.get(s.source_id),
                    stream=None if s.stream_id is None else streams.get(s.stream_id),
                    proposer=_text(s.evidence.get("name")) if by_assistant else None,
                    reason=_text(s.evidence.get("reason")) if by_assistant else None,
                ),
            )
        )
    return Suggestions(suggestions=lines, open_total=found.open_total)


async def _quiet_hours(call: ToolCall) -> Result:
    # Imported here: the web's route module holds the one rule for the zone's name.
    from panoptes.api.quiet_hours import zone_name

    async with call.state.engine.connect() as conn:
        found = await quiet_hours.named(conn)
        settings = await get_notification_settings(conn)
    lines = [
        QuietLine(
            id=item.hours.id,
            scope="stream" if item.hours.stream_id is not None else "host",
            host_id=item.host_id,
            stream_id=item.hours.stream_id,
            weekdays=item.hours.weekdays,
            start_minute=item.hours.start_minute,
            minutes=item.hours.minutes,
            origin="owner" if item.hours.origin == "owner" else "suggestion",
            untrusted=QuietText(
                host=item.host, stream=item.name if item.hours.stream_id is not None else None
            ),
        )
        for item in found
    ]
    return QuietHoursList(zone=zone_name(settings, call.now_ms), hours=lines)


async def _places(call: ToolCall) -> Result:
    async with call.state.engine.connect() as conn:
        hosts = (
            await conn.execute(
                select(sources.c.id, sources.c.name)
                .where(sources.c.enabled)
                .order_by(sources.c.name, sources.c.id)
            )
        ).all()
        kept = (
            await conn.execute(
                select(streams.c.id, streams.c.source_id, streams.c.name)
                .where(~streams.c.gone)
                .order_by(streams.c.name, streams.c.id)
            )
        ).all()
    by_host: dict[int, list[PlaceStream]] = {}
    for stream in kept:
        by_host.setdefault(stream.source_id, []).append(
            PlaceStream(id=stream.id, untrusted=StreamNamed(name=stream.name))
        )
    return Places(
        hosts=[
            PlaceHost(id=host.id, streams=by_host.get(host.id, []), untrusted=Named(name=host.name))
            for host in hosts
        ]
    )


async def tuning(call: ToolCall) -> Result:
    args = cast(TuningArguments, call.arguments)
    if args.part == "suggestions":
        return await _suggestions(call)
    if args.part == "places":
        return await _places(call)
    return await _quiet_hours(call)


class RoutinesArguments(_Arguments):
    host: Id


# A routine that runs every few minutes would otherwise fill the answer with its week.
MOST_RUNS = 24
_WEEK_MS = 7 * 86_400_000
_RUN_STATES = {"ok", "late", "missed", "unknown", "running"}
_FRAMES = {"local", "utc", "either"}
NO_SUCH_HOST = "There is no such host."


def _run(run: routine_store.Run | None) -> RoutineRun | None:
    if run is None or run.state not in _RUN_STATES:
        return None
    return RoutineRun(
        slot_ms=run.slot_ms, start_ms=run.start_ms, end_ms=run.end_ms, state=cast(Any, run.state)
    )


async def routines(call: ToolCall) -> Result:
    args = cast(RoutinesArguments, call.arguments)
    async with call.state.engine.connect() as conn:
        if not await conn.scalar(select(sources.c.id).where(sources.c.id == args.host)):
            return _missing(NO_SUCH_HOST)
        kept = await routine_store.for_source(conn, args.host)
        ids = [r.id for r in kept]
        runs = await routine_store.runs_since(conn, ids, call.now_ms - _WEEK_MS)
        last = await routine_store.last_runs(conn, ids)
        names = await routine_store.stream_names(conn, [r.stream_id for r in kept])
        issues_of = await routine_store.open_issues(conn, ids, call.now_ms)
    lines = []
    for r in kept:
        if r.schedule.frame not in _FRAMES or r.on_miss not in routine_store.ON_MISS:
            continue
        shown = [run for run in map(_run, runs.get(r.id, [])) if run is not None]
        issue = issues_of.get(r.id)
        lines.append(
            RoutineLine(
                id=r.id,
                stream_id=r.stream_id,
                period_minutes=r.schedule.period_minutes,
                weekdays=r.schedule.weekdays,
                phase_minute=r.schedule.phase_minute,
                tolerance_minutes=r.schedule.tolerance_minutes,
                frame=cast(Any, r.schedule.frame),
                usual_minutes=r.usual_minutes,
                long_minutes=r.long_minutes,
                on_miss=cast(Any, r.on_miss),
                last_run=_run(last.get(r.id)),
                runs=shown[-MOST_RUNS:],
                issue_id=None if issue is None else issue["id"],
                needs_you=bool(issue and issue["needs_you"]),
                untrusted=RoutineText(name=r.name, stream=names.get(r.stream_id, "")),
            )
        )
    return Routines(host_id=args.host, routines=lines)


class DeviceArguments(_Arguments):
    action: Literal["pair", "unpair"]
    token: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64,200}$")] | None = None
    key: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_-]{80,100}$")] | None = None
    environment: Literal["sandbox", "production"] | None = None
    name: Annotated[StrictStr, Field(max_length=200)] | None = None


SAY_PHONE = "Give the phone's token, key, environment and name."
NO_PHONE = "This app has no phone paired."
BAD_KEY = "The phone's key is not a P-256 public key."


async def device(call: ToolCall) -> Result:
    args = cast(DeviceArguments, call.arguments)
    grant_id = call.grant.id
    if args.action == "unpair":
        async with call.state.engine.begin() as conn:
            if not await notify_store.unpair_phone(conn, grant_id):
                return _missing(NO_PHONE)
        return Tuned(what="device", id=grant_id, action="remove")
    if args.token is None or args.key is None or args.environment is None or args.name is None:
        return _invalid(SAY_PHONE)
    if problem := notify_store.channel_problems({"name": args.name}).get("name"):
        return _invalid(problem)
    try:
        raw = push.unb64(args.key)
        push.public_key(raw)
    except ValueError:
        return _invalid(BAD_KEY)
    address = push.Device(token=args.token, key=raw, environment=args.environment).stored()
    async with call.state.engine.begin() as conn:
        channel_id = await notify_store.pair_phone(
            conn,
            call.state.box,
            grant_id=grant_id,
            name=args.name.strip(),
            address=address,
            now_ms=call.now_ms,
        )
    return Tuned(what="device", id=channel_id, action="add")


_ID = {"type": "integer", "minimum": 1}


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ("action",)) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


OWNER_TOOLS = (
    ToolSpec(
        name="act_on_issue",
        scope=_OWNER,
        description=(
            "Do to an issue what the web app's buttons do. `minutes` for mute (null: until "
            "unmuted), `pin` for pin (null: none), `reason` for resolve, mute, ignore or reason."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "id": _ID,
                "action": {
                    "enum": ["resolve", "reopen", "mute", "unmute", "pin", "ignore", "reason"]
                },
                "minutes": {"type": ["integer", "null"]},
                "pin": {"enum": ["alert", "digest", "ignore", None]},
                "reason": {"type": ["string", "null"]},
            },
            "required": ["id", "action"],
            "additionalProperties": False,
        },
        annotations=_ACTS,
        results=(IssueActed,),
        budget=ACT_BYTES,
        handler=act_on_issue,
        arguments=IssueActArguments,
        target=lambda args: f"issue:{args.id}",
    ),
    ToolSpec(
        name="ignore_rule",
        scope=_OWNER,
        description=(
            "Add an ignore rule, by `kind` (`stream`, or `regex` with `value`), with a `note`, or "
            "remove one by `id`."
        ),
        input_schema=_schema(
            {
                "action": {"enum": ["add", "remove"]},
                "id": _ID,
                "kind": {"enum": ["stream", "regex"]},
                "stream_id": _ID,
                "value": {"type": "string"},
                "note": {"type": "string"},
            }
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=ignore_rule,
        arguments=RuleArguments,
        target=lambda args: None if args.id is None else f"ignore_rule:{args.id}",
    ),
    ToolSpec(
        name="fact",
        scope=_OWNER,
        description=(
            "Add a fact, for the hub or a host's or stream's id, change its `text`, or remove it "
            "by `id`."
        ),
        input_schema=_schema(
            {
                "action": {"enum": ["add", "change", "remove"]},
                "id": _ID,
                "text": {"type": "string"},
                "source_id": _ID,
                "stream_id": _ID,
            }
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=fact,
        arguments=FactArguments,
        target=lambda args: None if args.id is None else f"fact:{args.id}",
    ),
    ToolSpec(
        name="suggestion",
        scope=_OWNER,
        description="Accept, dismiss or undo a suggestion, at the `revision` the app showed.",
        input_schema=_schema(
            {
                "action": {"enum": ["accept", "dismiss", "undo"]},
                "id": _ID,
                "revision": {"type": "integer", "minimum": 0},
            },
            required=("action", "id", "revision"),
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=suggestion,
        arguments=SuggestionArguments,
        target=lambda args: f"suggestion:{args.id}",
    ),
    ToolSpec(
        name="quiet_hours",
        scope=_OWNER,
        description="Remove quiet hours by `id`.",
        input_schema=_schema(
            {"action": {"enum": ["remove"]}, "id": _ID}, required=("action", "id")
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=quiet_hours_tool,
        arguments=HoursArguments,
        target=lambda args: f"quiet_hours:{args.id}",
    ),
    ToolSpec(
        name="pin_stream",
        scope=_OWNER,
        description="Pin every issue of a stream that has no pin of its own (null: none).",
        input_schema=_schema(
            {"id": _ID, "pin": {"enum": ["alert", "digest", "ignore", None]}},
            required=("id",),
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=pin_stream,
        arguments=StreamPinArguments,
        target=lambda args: f"stream:{args.id}",
    ),
    ToolSpec(
        name="routine",
        scope=_OWNER,
        description=(
            "Rename a routine, say whether a miss is an `alert` or for the `digest`, or forget it."
        ),
        input_schema=_schema(
            {
                "action": {"enum": ["rename", "on_miss", "forget"]},
                "id": _ID,
                "name": {"type": "string"},
                "on_miss": {"enum": ["digest", "alert"]},
            },
            required=("action", "id"),
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=routine,
        arguments=RoutineArguments,
        target=lambda args: f"routine:{args.id}",
    ),
    ToolSpec(
        name="tuning",
        scope=_OWNER,
        description=(
            "Read what Tuning lists: the `suggestions` to decide, the `quiet_hours`, or the "
            "`places` (hosts and their streams) a fact or a rule can be for."
        ),
        input_schema=_schema(
            {"part": {"enum": ["suggestions", "quiet_hours", "places"]}}, required=("part",)
        ),
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        results=(Suggestions, QuietHoursList, Places),
        budget=RESOURCE_BYTES,
        handler=tuning,
        arguments=TuningArguments,
    ),
    ToolSpec(
        name="routines",
        scope=_OWNER,
        description="Read a host's routines, with each one's schedule, last run and recent runs.",
        input_schema=_schema({"host": _ID}, required=("host",)),
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        results=(Routines,),
        budget=RESOURCE_BYTES,
        handler=routines,
        arguments=RoutinesArguments,
        target=lambda args: f"host:{args.host}",
    ),
    ToolSpec(
        name="device",
        scope=_OWNER,
        description=(
            "Pair this phone for alerts, by its APNs `token`, its P-256 public `key` "
            "(base64url), its `environment` and `name`; or unpair it."
        ),
        input_schema=_schema(
            {
                "action": {"enum": ["pair", "unpair"]},
                "token": {"type": "string"},
                "key": {"type": "string"},
                "environment": {"enum": ["sandbox", "production"]},
                "name": {"type": "string"},
            }
        ),
        annotations=_ACTS,
        results=(Tuned,),
        budget=ACT_BYTES,
        handler=device,
        arguments=DeviceArguments,
    ),
)
