"""The acts under `act`: a note on an issue (`note_issue`), a record that an assistant has seen one
(`acknowledge_issue`), a pass asked for now (`run_pass`), and, with `logs` too, an assessment
previewed (`assess_issue`).

A note and an acknowledgement are each an event of the assistant's own in the issue's history,
named by its grant. Neither changes the issue's status, severity, mute or pin, its place in the
alert queue or anything a pass reads, and neither is ever read as the owner's: the owner's reason
skips them and learning never sees them (`store/actions.py`). Each is kept once however often it
is sent, so that a program retrying after a lost answer adds nothing.

A pass asked for is one the scheduler admits or refuses as busy (`pipeline/scheduler.py`). It runs
as a scheduled pass does, under the run lease every pass shares, reading only what a scheduled
pass reads, except that it never counts a check clear (`pipeline/lifecycle.py`'s `quiet`), so that
it cannot resolve one, and drop an alert held for it, sooner than the schedule would.

An assessment previewed is the owner's assessment from the issue's page, sent under the same claim,
gate, spending cap and hub privacy level, whose verdict is answered and never saved
(`triage/assess.py`'s `preview_issue`): only its cost is recorded, so the issue, its alerts and
everything a pass reads stay as they were. It needs `logs`, since the request carries the issue's
stored log lines to the provider.

A proposal (`propose`) changes nothing: it is stored as a suggestion for the owner to accept or
dismiss on the Learning page (`mcp/proposals.py`), within caps counted on the grant's row
(`store/suggestions.py`'s `offer_frozen`). Its reason is the assistant's text, kept redacted and
untrusted, and never given back.
"""

import hashlib
import hmac
import re
from collections.abc import Callable
from typing import Annotated, Any, cast

from mcp.types import ToolAnnotations
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr

from panoptes.auth.grants import Scope
from panoptes.mcp import proposals
from panoptes.mcp.aliases import Aliases
from panoptes.mcp.models import (
    Acknowledged,
    AssessmentPreview,
    ErrorCode,
    NoteKept,
    PassAsked,
    PreviewText,
    ProposalKept,
    Refusal,
    Result,
)
from panoptes.mcp.present import ACT_BYTES, Presentation, strip_controls
from panoptes.mcp.registry import NoArguments, ToolCall, ToolSpec
from panoptes.mcp.tools.read import Id, known
from panoptes.pipeline.scheduler import Admission
from panoptes.store import actions
from panoptes.store import suggestions as suggestions_store
from panoptes.store.suggestions import OPEN_PER_GRANT, SUBMISSIONS_PER_DAY, Submitted
from panoptes.triage import assess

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

# Each call is a request of its own to the provider, paid for, which reads none of the hub's
# sources but reaches the provider.
_ASK = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
# An assessment this hub cannot make as things stand is `not_found`, as a pass asked of a hub not
# watching is, since asking again cannot help.
_CODES: dict[assess.PreviewRefusal, ErrorCode] = {
    "no_issue": "not_found",
    "cannot": "not_found",
    "spent": "budget_spent",
    "busy": "busy",
}


def _has_words(text: str) -> str:
    if not strip_controls(text).strip():
        raise ValueError("Text needs words, not only control or invisible characters.")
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


def _same(name: str) -> str:
    return name


def _named(text: str, call: ToolCall, escape: Callable[[str], str] = _same) -> str:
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
    return _NAME_ALIAS.sub(
        lambda match: escape(names[match.group()]) if match.group() in names else match.group(),
        text,
    )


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


def _text(value: str | None) -> str | None:
    return value or None


async def assess_issue(call: ToolCall) -> Result:
    args = cast(IssueArguments, call.arguments)
    state = call.state
    found = await assess.preview_issue(
        state.engine,
        state.box,
        args.id,
        call.now_ms,
        redactor=state.redactor,
        assessing=state.assessing,
        previews=state.previews,
    )
    verdict = found.verdict
    if verdict is None:
        if found.code == "no_issue":
            return _not_found(args.id)
        return Refusal(code=_CODES[found.code or "busy"], detail=found.refused or assess.UNEXPECTED)
    call.names.extend(found.names)
    # Left out with its reason when the issue's page would not offer it.
    action = verdict.action if found.action_fits else None
    severities = AssessmentPreview.model_fields["model_severity"].annotation
    return AssessmentPreview(
        issue_id=args.id,
        severity=known(str(verdict.severity), severities),
        model_severity=known(
            None if verdict.model_severity is None else str(verdict.model_severity), severities
        ),
        action=known(
            None if action is None else str(action),
            AssessmentPreview.model_fields["action"].annotation,
        ),
        untrusted=PreviewText(
            origin="model",
            summary=verdict.summary,
            cause=_text(verdict.cause),
            next_step=_text(verdict.next_step),
            action_reason=_text(verdict.action_reason) if action is not None else None,
            topic=_text(verdict.topic),
        ),
    )


# As sent, before controls are taken out and the reason is redacted.
MAX_REASON_CHARS = 500
# Proposing changes nothing, and the same proposal sent again by a grant is answered as the one
# already waiting, but one sent after that was decided is a proposal of its own.
_PROPOSE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
_OPEN_FULL = (
    f"This grant has {OPEN_PER_GRANT} proposals waiting for the owner, the most allowed; propose "
    "more once the owner has decided some."
)
_DAY_FULL = (
    f"{SUBMISSIONS_PER_DAY} proposals were made in the last day across every grant, the most "
    "allowed; propose again later."
)


class ProposeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    change: proposals.Change
    reason: Annotated[
        StrictStr, Field(min_length=1, max_length=MAX_REASON_CHARS), AfterValidator(_has_words)
    ]


def _proposal_target(args: Any) -> str | None:
    change = args.change
    if isinstance(change, proposals.SettleChange | proposals.SnoozeChange):
        return f"issue:{change.issue_id}"
    if getattr(change, "stream_id", None) is not None:
        return f"stream:{change.stream_id}"
    if getattr(change, "host_id", None) is not None:
        return f"host:{change.host_id}"
    return None


# What keys a proposal, apart from every other use of the secret key.
PROPOSALS_LABEL = "mcp-proposals"


def _proposal_key(call: ToolCall, change: BaseModel) -> str:
    """The key of a proposal: the change as sent, keyed for the grant, so that the same change
    sent again is the one card. Taken before any alias is turned back, since two changes that
    name one host, by its alias and by a guess at its name, would otherwise be one card, and the
    answer would say so."""
    secret = call.state.box.derive(PROPOSALS_LABEL)
    sent = change.model_dump_json()
    message = f"{call.grant.id}:{call.grant.created_ms}:{sent}".encode()
    return f"grant:{call.grant.id}:" + hmac.new(secret, message, hashlib.sha256).hexdigest()[:32]


async def propose(call: ToolCall) -> Result:
    args = cast(ProposeArguments, call.arguments)
    redactor = call.presentation.redactor
    change = args.change
    kind = proposals.KINDS[change.kind]
    if isinstance(change, proposals.IgnoreRuleChange) and change.pattern is not None:
        pattern = strip_controls(change.pattern)
        # Refused, since a rule cannot be kept redacted; and counted as a proposal of the day,
        # since whether a guess is refused tells whether the hub holds it.
        if redactor.redact(pattern) != pattern:
            async with call.state.engine.begin() as conn:
                counted = await suggestions_store.count_refusal(
                    conn, kind, grant_id=call.grant.id, now_ms=call.now_ms
                )
            if counted is Submitted.ENDED:
                return Refusal(code="scope", detail=proposals.ENDED)
            if counted is Submitted.DAY_FULL:
                return Refusal(code="over_cap", detail=_DAY_FULL)
            return Refusal(code="invalid", detail=proposals.PATTERN_HOLDS_SECRET)
    author = proposals.Author(
        grant=call.grant,
        # Kept as a note is: controls out, this grant's aliases turned back into names under
        # Strict, then redacted with the hub's secrets. Never answered.
        reason=redactor.redact(_named(strip_controls(args.reason).strip(), call)),
        key=_proposal_key(call, change),
        redactor=redactor,
        name_back=lambda text, escape: _named(text, call, escape),
    )
    # Read apart from the write below, which takes the grant's row before it reads anything.
    async with call.state.engine.connect() as conn:
        built = await proposals.build(conn, change, author=author, now_ms=call.now_ms)
    if isinstance(built, proposals.Refused):
        return Refusal(code=built.code, detail=built.sentence)
    async with call.state.engine.begin() as conn:
        kept = await suggestions_store.offer_frozen(
            conn, built.kind, built.proposed, grant_id=call.grant.id, now_ms=call.now_ms
        )
    if kept.outcome is Submitted.ENDED:
        return Refusal(code="scope", detail=proposals.ENDED)
    if kept.outcome is Submitted.OPEN_FULL:
        return Refusal(code="over_cap", detail=_OPEN_FULL)
    if kept.outcome is Submitted.DAY_FULL:
        return Refusal(code="over_cap", detail=_DAY_FULL)
    if kept.suggestion_id is None:
        raise RuntimeError("A proposal kept without its suggestion.")
    return ProposalKept(
        suggestion_id=kept.suggestion_id,
        kind=args.change.kind,
        again=kept.outcome is Submitted.AGAIN,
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
    ToolSpec(
        name="assess_issue",
        scope=frozenset({Scope.READ, Scope.ACT, Scope.LOGS}),
        description=(
            "Ask the model for its verdict on an issue now and get it as a preview; nothing is "
            "saved, but the call counts against the hub's spending cap."
        ),
        input_schema={
            "type": "object",
            "properties": {"id": _ID},
            "required": ["id"],
            "additionalProperties": False,
        },
        annotations=_ASK,
        results=(AssessmentPreview,),
        budget=ACT_BYTES,
        handler=assess_issue,
        arguments=IssueArguments,
        target=lambda args: f"issue:{args.id}",
    ),
    ToolSpec(
        name="propose",
        scope=frozenset({Scope.READ, Scope.ACT}),
        description=(
            "Propose a change for the owner to accept or dismiss on the Learning page; nothing "
            "changes until they accept it. Kinds: settle or snooze an issue, an ignore_rule, a "
            "fact, quiet_hours."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "change": {
                    "type": "object",
                    "properties": {
                        "kind": {"enum": list(proposals.KINDS)},
                        "issue_id": _ID,
                        "minutes": {"type": "integer"},
                        "text": {"type": "string"},
                        "host_id": _ID,
                        "stream_id": _ID,
                        "rule": {"enum": ["stream", "regex"]},
                        "pattern": {"type": "string"},
                        "days": {"type": "array", "items": {"type": "string"}},
                        "start": {"type": "string"},
                    },
                    "required": ["kind"],
                },
                "reason": {"type": "string", "minLength": 1, "maxLength": MAX_REASON_CHARS},
            },
            "required": ["change", "reason"],
            "additionalProperties": False,
        },
        annotations=_PROPOSE,
        results=(ProposalKept,),
        budget=ACT_BYTES,
        handler=propose,
        arguments=ProposeArguments,
        target=_proposal_target,
    ),
)
