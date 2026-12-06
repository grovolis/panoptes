"""The acts under `act`: a note on an issue (`note_issue`), a record that an assistant has seen one
(`acknowledge_issue`), and a pass asked for now (`run_pass`).

A note and an acknowledgement are each an event of the assistant's own in the issue's history,
named by its grant. Neither changes the issue's status, severity, mute or pin, its place in the
alert queue or anything a pass reads, and neither is ever read as the owner's: the owner's reason
skips them and learning never sees them (`store/actions.py`). Each is kept once however often it
is sent, so that a program retrying after a lost answer adds nothing.

A pass asked for is one the scheduler admits or refuses as busy (`pipeline/scheduler.py`). It runs
as a scheduled pass does, under the run lease every pass shares, reading only what a scheduled
pass reads, except that it never counts a check clear (`pipeline/lifecycle.py`'s `quiet`), so that
it cannot resolve one, and drop an alert held for it, sooner than the schedule would.
"""

import hashlib
import hmac
import re
from typing import Annotated, cast

from mcp.types import ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr

from panoptes.auth.grants import Scope
from panoptes.mcp.aliases import Aliases
from panoptes.mcp.models import Acknowledged, NoteKept, PassAsked, Refusal, Result
from panoptes.mcp.present import ACT_BYTES, Presentation, strip_controls
from panoptes.mcp.registry import NoArguments, ToolCall, ToolSpec
from panoptes.mcp.tools.read import Id
from panoptes.pipeline.scheduler import Admission
from panoptes.store import actions

__all__ = ["ACT_TOOLS"]

# As sent, before controls are taken out and the note is redacted.
MAX_NOTE_CHARS = 2_000
# A program's own name for a note, so that sending it again is recognised; never shown.
_KEY = r"^[A-Za-z0-9._:-]{1,64}$"
# What keys a note sent without a key of its own, apart from every other use of the secret key.
NOTES_LABEL = "mcp-notes"
_FULL = f"Issue {{id}} already holds {actions.MAX_NOTES} notes from this grant since it began."
# A name's alias, as `Aliases.name` makes it for a grant under Strict.
_NAME_ALIAS = re.compile(r"(?<![A-Za-z0-9])host-[0-9a-f]{8}(?![A-Za-z0-9])")
_ACTS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# Each admitted call is a pass of its own, which reads every source.
_PASS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
# Retrying will not help a hub that is not watching, as in a hub stopping or one run without its
# watcher, so it is no `busy`.
_NOT_WATCHING = "This hub is not watching now, so it cannot run a pass."
_BUSY: dict[str, str] = {
    "running": "A pass is running now; overview shows what it found once it ends.",
    "recent": "The last pass ended less than a minute ago; overview shows what it found.",
    "hourly": "Ten passes were asked for in the last hour, the most allowed; ask again later.",
}


def _has_words(text: str) -> str:
    if not strip_controls(text).strip():
        raise ValueError("A note needs words, not only control or invisible characters.")
    return text


class NoteArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Id
    text: Annotated[
        StrictStr, Field(min_length=1, max_length=MAX_NOTE_CHARS), AfterValidator(_has_words)
    ]
    key: Annotated[StrictStr, Field(pattern=_KEY)] | None = None


class IssueArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Id


def _not_found(issue_id: int) -> Refusal:
    return Refusal(code="not_found", detail=f"There is no issue {issue_id}.")


def _named(text: str, call: ToolCall) -> str:
    """Under Strict, `text` with this grant's aliases of the names the hub knows turned back into
    the names, so that the owner can read a note the assistant wrote from what it was shown.
    Nothing else is turned back: an address's alias, another grant's or a look-alike stays."""
    shown: Presentation = call.presentation
    if shown.privacy != "strict" or not _NAME_ALIAS.search(text):
        return text
    # A fresh instance, so that what this one makes is not taken for aliases given in the answer.
    aliases = Aliases(call.state.box, call.grant.id, call.grant.created_ms)
    names: dict[str, str] = {}
    for name in (*shown.known_names, *shown.stream_names):
        if stripped := strip_controls(name):
            names.setdefault(aliases.name(stripped), stripped)
    return _NAME_ALIAS.sub(lambda match: names.get(match.group(), match.group()), text)


def _key(call: ToolCall, stripped: str) -> str:
    """The key of a note sent without one: its words as sent, keyed for the grant, so that the
    same words on an issue are one note. Taken before redaction, since two guesses that redact
    alike would otherwise be one note, and the answer would say so."""
    secret = call.state.box.derive(NOTES_LABEL)
    message = f"{call.grant.id}:{call.grant.created_ms}:{stripped}".encode()
    return "text:" + hmac.new(secret, message, hashlib.sha256).hexdigest()[:32]


async def note_issue(call: ToolCall) -> Result:
    args = cast(NoteArguments, call.arguments)
    # Kept as a log line is stored: controls out first, since one inside a secret would hide it
    # from the redactor, then redacted with the hub's own secrets. Hiding under Strict is for
    # each answer, by the grant that reads it, so it is not done here.
    stripped = strip_controls(args.text).strip()
    text = call.presentation.redactor.redact(_named(stripped, call))
    key = args.key or _key(call, stripped)
    async with call.state.engine.begin() as conn:
        kept = await actions.add_assistant_note(
            conn, args.id, call.grant.id, key, text, name=call.grant.name, now_ms=call.now_ms
        )
    if kept is actions.NoteRefused.NO_SUCH_ISSUE:
        return _not_found(args.id)
    if kept is actions.NoteRefused.FULL:
        return Refusal(code="over_cap", detail=_FULL.format(id=args.id))
    return NoteKept(issue_id=args.id, at_ms=kept.at_ms, again=kept.again)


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


async def run_pass(call: ToolCall) -> Result:
    scheduler = getattr(call.state, "scheduler", None)
    if scheduler is None:
        return Refusal(code="not_found", detail=_NOT_WATCHING)
    admission: Admission = await scheduler.request()
    if admission.outcome == "admitted":
        return PassAsked(at_ms=admission.at_ms)
    if admission.outcome == "stopped":
        return Refusal(code="not_found", detail=_NOT_WATCHING)
    return Refusal(code="busy", detail=_BUSY[admission.outcome])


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
    ToolSpec(
        name="run_pass",
        scope=frozenset({Scope.READ, Scope.ACT}),
        description=(
            "Ask for a pass now; it runs in the background and overview shows what it found. "
            "Refused as busy within a minute of the last pass and past ten in an hour."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        annotations=_PASS,
        results=(PassAsked,),
        budget=ACT_BYTES,
        handler=run_pass,
        arguments=NoArguments,
    ),
)
