"""The owner's acts, under `owner`, which only the owner's own app holds (`oauth/clients.py`'s
`owner_allowed`): what the web app's buttons do, through the same store functions as its routes
(`api/issues.py`), with the same checks and the web's own sentences when one refuses. Each is the
owner's own act, so learning reads it as it reads one from the web app.

Settings, sources, notification channels and sign-in have no tool here: those stay in the web
app, whatever a grant holds.
"""

from typing import Annotated, cast

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select

from panoptes.auth.grants import Scope
from panoptes.db.schema import issues
from panoptes.mcp.models import IssueActed, IssueAction, Refusal, Result, Severity
from panoptes.mcp.present import ACT_BYTES
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.mcp.tools.read import Id
from panoptes.store import actions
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


_ID = {"type": "integer", "minimum": 1}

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
)
