"""The acts under `act`: what an assistant may add to an issue, a note (`note_issue`) or that it
has seen it (`acknowledge_issue`).

Each is an event of the assistant's own in the issue's history, named by its grant. Neither
changes the issue's status, severity, mute or pin, its place in the alert queue or anything a pass
reads, and neither is ever read as the owner's: the owner's reason skips them and learning never
sees them (`store/actions.py`). Each is kept once however often it is sent, so that a program
retrying after a lost answer adds nothing.
"""

import hashlib
from typing import Annotated, cast

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from panoptes.auth.grants import Scope
from panoptes.mcp.models import Acknowledged, NoteKept, NoteText, Refusal, Result
from panoptes.mcp.present import ACT_BYTES, strip_controls
from panoptes.mcp.registry import ToolCall, ToolSpec
from panoptes.store import actions

__all__ = ["ACT_TOOLS"]

MAX_NOTE_CHARS = 2_000
_MAX_ID = 2**53
# A program's own name for a note, so that sending it again is recognised; never shown.
_KEY = r"^[A-Za-z0-9._:-]{1,64}$"
_EMPTY = "The note has nothing left once control characters are taken out."
_FULL = f"Issue {{id}} already holds {actions.MAX_NOTES} notes from this grant."
_ACTS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

Id = Annotated[StrictInt, Field(ge=1, le=_MAX_ID)]


class NoteArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Id
    text: Annotated[StrictStr, Field(min_length=1, max_length=MAX_NOTE_CHARS)]
    key: Annotated[StrictStr, Field(pattern=_KEY)] | None = None


class IssueArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Id


def _not_found(issue_id: int) -> Refusal:
    return Refusal(code="not_found", detail=f"There is no issue {issue_id}.")


async def note_issue(call: ToolCall) -> Result:
    args = cast(NoteArguments, call.arguments)
    # Kept as a log line is stored: controls out first, since one inside a secret would hide it
    # from the redactor, then redacted with the hub's own secrets. Hiding under Strict is for
    # each answer, by the grant that reads it, so it is not done here.
    text = call.presentation.redactor.redact(strip_controls(args.text)).strip()
    if not text:
        return Refusal(code="invalid", detail=_EMPTY)
    # Without a key of its own, the same words on the same issue are the same note, so that a
    # retry is still kept once.
    key = args.key or "text:" + hashlib.sha256(text.encode()).hexdigest()[:32]
    async with call.state.engine.begin() as conn:
        kept = await actions.add_assistant_note(
            conn, args.id, call.grant.id, key, text, name=call.grant.name, now_ms=call.now_ms
        )
    if kept is actions.NoteRefused.NO_SUCH_ISSUE:
        return _not_found(args.id)
    if kept is actions.NoteRefused.FULL:
        return Refusal(code="over_cap", detail=_FULL.format(id=args.id))
    return NoteKept(
        issue_id=args.id,
        at_ms=kept.at_ms,
        again=kept.again,
        untrusted=NoteText(origin="assistant", text=kept.text),
    )


async def acknowledge_issue(call: ToolCall) -> Result:
    args = cast(IssueArguments, call.arguments)
    async with call.state.engine.begin() as conn:
        done = await actions.acknowledge(
            conn, args.id, call.grant.id, name=call.grant.name, now_ms=call.now_ms
        )
    if done is None:
        return _not_found(args.id)
    return Acknowledged(
        issue_id=args.id, at_ms=done.at_ms, episode_ms=done.episode_ms, again=done.again
    )


_ID = {"type": "integer", "minimum": 1}

ACT_TOOLS = (
    ToolSpec(
        name="note_issue",
        scope=frozenset({Scope.READ, Scope.ACT}),
        description=(
            "Add a note to an issue's history, shown to the owner as yours; it changes nothing "
            "else. At most 2,000 characters; the same `key`, or the same words, is kept once."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "id": _ID,
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_NOTE_CHARS},
                "key": {"type": "string", "pattern": _KEY},
            },
            "required": ["id", "text"],
            "additionalProperties": False,
        },
        annotations=_ACTS,
        results=(NoteKept,),
        budget=ACT_BYTES,
        handler=note_issue,
        arguments=NoteArguments,
        target=lambda args: f"issue:{args.id}",
    ),
    ToolSpec(
        name="acknowledge_issue",
        scope=frozenset({Scope.READ, Scope.ACT}),
        description=(
            "Record in an issue's history that you have seen it, once for each time it began; "
            "its status, severity and alerts are unchanged."
        ),
        input_schema={
            "type": "object",
            "properties": {"id": _ID},
            "required": ["id"],
            "additionalProperties": False,
        },
        annotations=_ACTS,
        results=(Acknowledged,),
        budget=ACT_BYTES,
        handler=acknowledge_issue,
        arguments=IssueArguments,
        target=lambda args: f"issue:{args.id}",
    ),
)
