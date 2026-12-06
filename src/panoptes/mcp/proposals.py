"""What an assistant may propose through `propose`, and what the owner's Accept and Undo do with it.

Settling an issue, ignoring what a rule matches, a fact for the model, a mute and quiet hours could
each keep an alert from being sent, so an assistant never makes one: it proposes one, stored as a
suggestion of a kind of its own (`mcp_settle`, `mcp_ignore_rule`, `mcp_fact`, `mcp_snooze`,
`mcp_quiet_hours`) for the owner to accept on the Learning page, as they accept the hub's own. Each
is checked by the rules the owner's own way of making it is checked by, when proposed and again at
Accept, which also checks that its target is still as it was proposed for.

A proposal is frozen (`store/suggestions.py`'s `offer_frozen`): the owner accepts exactly what they
read. Its Undo takes back what accepting it did that is still in place, leaves alone whatever the
owner or the hub has changed since, and closes it for good:

- `mcp_settle` reopens the issue, as it was, while the resolution is still the one it made; not
  once the issue has returned, been reopened or been resolved again some other way.
- `mcp_ignore_rule` deletes the rule, and reopens each issue the rule resolved when it was added
  whose resolution is still that one.
- `mcp_fact` removes the fact while it is as accepted; one the owner has edited is theirs and stays.
- `mcp_snooze` puts the mute back as it was while the mute is still the one it set.
- `mcp_quiet_hours` removes the hours while they are kept.

Each kind's applier is registered when this module is imported, which the app does when it is made.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.crypto import SecretBox
from panoptes.db.schema import issues, quiet_hours, sources, streams
from panoptes.mcp.models import ErrorCode
from panoptes.store import actions
from panoptes.store import facts as facts_store
from panoptes.store import quiet_hours as hours_store
from panoptes.store.grants import Grant, lock_live
from panoptes.store.model import holds_stored_key
from panoptes.store.suggestions import (
    APPLIERS,
    ASSISTANT_PREFIX,
    NotApplicable,
    Proposed,
    Suggestion,
)

SETTLE = f"{ASSISTANT_PREFIX}settle"
IGNORE_RULE = f"{ASSISTANT_PREFIX}ignore_rule"
FACT = f"{ASSISTANT_PREFIX}fact"
SNOOZE = f"{ASSISTANT_PREFIX}snooze"
QUIET_HOURS = f"{ASSISTANT_PREFIX}quiet_hours"

ChangeKind = Literal["settle", "ignore_rule", "fact", "snooze", "quiet_hours"]
KINDS: dict[str, str] = {
    "settle": SETTLE,
    "ignore_rule": IGNORE_RULE,
    "fact": FACT,
    "snooze": SNOOZE,
    "quiet_hours": QUIET_HOURS,
}

_MAX_ID = 2**53
_Id = Annotated[StrictInt, Field(ge=1, le=_MAX_ID)]
# As sent; each is then held to its own rule, as the owner's form holds it.
MAX_TEXT_CHARS = 2_000
_DAY = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
# Names in a card's title are cut, since a title is one line on the Learning page.
_NAME_CHARS = 60
_MINUTE_MS = 60_000

# Refused when proposed: fixed sentences, which never repeat what the assistant sent.
NO_ISSUE = "There is no issue {id}."
NO_STREAM = "There is no stream {id}."
NO_HOST = "There is no host {id}."
ONE_SCOPE = "Name a host or a stream, not both."
SNOOZE_RANGE = "A mute lasts from 1 minute to 365 days."
PATTERN_HOLDS_SECRET = "This pattern holds what looks like a key or a secret. Remove it first."  # noqa: S105  (a sentence)
RESOLVED_ALREADY = "Issue {id} is resolved already."
MUTED_LONGER = "Issue {id} is muted for at least as long already."
FACT_ALREADY = "There is a fact that reads the same already."
HOURS_ALREADY = "There are quiet hours just like these already."
ENDED = "This grant has ended, so it can propose nothing."

# Refused at Accept, for the owner.
GRANT_ENDED = "The assistant's access has ended, so its proposal no longer stands."
ISSUE_GONE = "This issue is no longer kept."
RETURNED = (
    "This issue has come back since this was proposed, and a proposal made before does not "
    "settle it."
)
ALREADY_RESOLVED = "This issue is resolved already."
ALREADY_MUTED = "This issue is muted for at least as long already."
STREAM_GONE = "This stream is no longer there."
HOST_GONE = "This host is no longer there."
REFUSED = "This no longer passes the checks it was proposed under."
ALREADY_FACT = "There is a fact that reads the same already."
FACTS_FULL = facts_store.FULL
ALREADY_HOURS = "There are quiet hours just like these already."


class SettleChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["settle"]
    issue_id: _Id


class SnoozeChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["snooze"]
    issue_id: _Id
    minutes: StrictInt


class FactChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["fact"]
    text: Annotated[StrictStr, Field(min_length=1, max_length=MAX_TEXT_CHARS)]
    host_id: _Id | None = None
    stream_id: _Id | None = None


class IgnoreRuleChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["ignore_rule"]
    rule: Literal["stream", "regex"]
    stream_id: _Id | None = None
    pattern: Annotated[StrictStr, Field(max_length=MAX_TEXT_CHARS)] | None = None


class QuietHoursChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["quiet_hours"]
    host_id: _Id | None = None
    stream_id: _Id | None = None
    days: Annotated[list[_DAY], Field(min_length=1, max_length=7)]
    start: Annotated[StrictStr, Field(pattern=_CLOCK)]
    minutes: StrictInt


Change = Annotated[
    SettleChange | SnoozeChange | FactChange | IgnoreRuleChange | QuietHoursChange,
    Field(discriminator="kind"),
]


@dataclass(frozen=True)
class Refused:
    code: ErrorCode
    sentence: str


@dataclass(frozen=True)
class Built:
    kind: str
    proposed: Proposed


def _cut(name: str) -> str:
    name = " ".join(name.split())
    return name if len(name) <= _NAME_CHARS else name[: _NAME_CHARS - 1] + "…"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def duration(minutes: int) -> str:
    if minutes % (24 * 60) == 0:
        return _plural(minutes // (24 * 60), "day")
    if minutes % 60 == 0:
        return _plural(minutes // 60, "hour")
    return _plural(minutes, "minute")


def _key(grant: Grant, proposal: dict[str, Any]) -> str:
    # The grant and the exact change: the same change sent again by the same grant is the one
    # card, and anything else is a card of its own, so that no open card is ever changed.
    digest = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()[:16]
    return f"grant:{grant.id}:{digest}"


def _evidence(grant: Grant, reason: str) -> dict[str, Any]:
    # The grant's name as it was, since a restore deletes grants and the card should still say
    # who proposed it; the reason is the assistant's, kept as untrusted text.
    return {"by": "assistant", "grant": grant.id, "name": grant.name, "reason": reason}


@dataclass(frozen=True)
class _Issue:
    id: int
    title: str
    status: str
    episode_ms: int
    muted_until_ms: int | None
    where: str


async def _issue(conn: AsyncConnection, issue_id: int) -> _Issue | None:
    c = issues.c
    row = (
        await conn.execute(
            select(
                c.id,
                c.title,
                c.status,
                c.episode_started_ms,
                c.muted_until_ms,
                streams.c.name.label("stream"),
                sources.c.name.label("host"),
            )
            .select_from(
                issues.join(sources, sources.c.id == c.source_id).outerjoin(
                    streams, streams.c.id == c.stream_id
                )
            )
            .where(c.id == issue_id)
        )
    ).one_or_none()
    if row is None:
        return None
    where = row.host if row.stream is None else f"{row.stream} on {row.host}"
    return _Issue(
        row.id, row.title, row.status, row.episode_started_ms, row.muted_until_ms, _cut(where)
    )


@dataclass(frozen=True)
class _Scope:
    source_id: int | None
    stream_id: int | None
    # "the hub", a host's name, or a stream's on its host.
    name: str


async def _scope(
    conn: AsyncConnection, host_id: int | None, stream_id: int | None, *, hub: bool
) -> _Scope | Refused:
    if host_id is not None and stream_id is not None:
        return Refused("invalid", ONE_SCOPE)
    if stream_id is not None:
        row = (
            await conn.execute(
                select(streams.c.source_id, streams.c.name, sources.c.name.label("host"))
                .join(sources, sources.c.id == streams.c.source_id)
                .where(streams.c.id == stream_id, streams.c.gone.is_(False))
            )
        ).one_or_none()
        if row is None:
            return Refused("not_found", NO_STREAM.format(id=stream_id))
        return _Scope(row.source_id, stream_id, _cut(f"{row.name} on {row.host}"))
    if host_id is not None:
        name = await conn.scalar(select(sources.c.name).where(sources.c.id == host_id))
        if name is None:
            return Refused("not_found", NO_HOST.format(id=host_id))
        return _Scope(host_id, None, _cut(name))
    if not hub:
        return Refused("invalid", hours_store.NOT_ONE_SCOPE)
    return _Scope(None, None, "the hub")


async def build(
    conn: AsyncConnection,
    change: SettleChange | SnoozeChange | FactChange | IgnoreRuleChange | QuietHoursChange,
    *,
    grant: Grant,
    reason: str,
    box: SecretBox,
    now_ms: int,
) -> Built | Refused:
    """The suggestion a change would be, checked as the owner's own way of making it is checked,
    or why it is refused. Only reads; the target is checked again at Accept."""
    if isinstance(change, SettleChange | SnoozeChange):
        found = await _issue(conn, change.issue_id)
        if found is None:
            return Refused("not_found", NO_ISSUE.format(id=change.issue_id))
        if isinstance(change, SettleChange):
            return _settle(found, grant, reason)
        return _snooze(found, change.minutes, grant, reason, now_ms)
    if isinstance(change, FactChange):
        return await _fact(conn, change, grant, reason, box)
    if isinstance(change, IgnoreRuleChange):
        return await _rule(conn, change, grant, reason)
    return await _hours(conn, change, grant, reason)


def _settle(found: _Issue, grant: Grant, reason: str) -> Built | Refused:
    if found.status == "resolved":
        return Refused("stale", RESOLVED_ALREADY.format(id=found.id))
    # Bound to the episode it was proposed in, so that an issue that has come back since is not
    # settled by what was said of it before.
    proposal = {"issue_id": found.id, "episode_ms": found.episode_ms, "text": found.title}
    return Built(
        SETTLE,
        Proposed(
            dedupe_key=_key(grant, proposal),
            title=f"Resolve issue {found.id} on {found.where}",
            why=(
                "Accepting resolves it, as Resolve on its page does; if it happens again it "
                "returns as news. It applies only while the issue has not come back since."
            ),
            proposal=proposal,
            evidence=_evidence(grant, reason),
            issue_id=found.id,
        ),
    )


def _snooze(found: _Issue, minutes: int, grant: Grant, reason: str, now_ms: int) -> Built | Refused:
    if not actions.mute_minutes_ok(minutes):
        return Refused("invalid", SNOOZE_RANGE)
    if found.muted_until_ms is not None and found.muted_until_ms >= now_ms + minutes * _MINUTE_MS:
        return Refused("stale", MUTED_LONGER.format(id=found.id))
    proposal = {"issue_id": found.id, "minutes": minutes, "text": found.title}
    return Built(
        SNOOZE,
        Proposed(
            dedupe_key=_key(grant, proposal),
            title=f"Mute issue {found.id} on {found.where} for {duration(minutes)}",
            why=(
                f"Accepting mutes it for {duration(minutes)} from then, as Mute on its page "
                "does: nothing about it is sent until the mute ends."
            ),
            proposal=proposal,
            evidence=_evidence(grant, reason),
            issue_id=found.id,
        ),
    )


async def _fact(
    conn: AsyncConnection, change: FactChange, grant: Grant, reason: str, box: SecretBox
) -> Built | Refused:
    scope = await _scope(conn, change.host_id, change.stream_id, hub=True)
    if isinstance(scope, Refused):
        return scope
    # The facts list's own checks, the hub's stored keys among them, on the text as it is stored.
    problem = facts_store.owner_problem(change.text)
    if problem is None and await holds_stored_key(conn, box, facts_store.cleaned(change.text)):
        problem = facts_store.HOLDS_SECRET
    if problem is not None:
        return Refused("invalid", problem)
    text = facts_store.cleaned(change.text)
    if await facts_store.exists_same(conn, text, scope.source_id, scope.stream_id):
        return Refused("stale", FACT_ALREADY)
    proposal = {"text": text, "source_id": scope.source_id, "stream_id": scope.stream_id}
    return Built(
        FACT,
        Proposed(
            dedupe_key=_key(grant, proposal),
            title=f"Remember a fact about {scope.name}",
            why=(
                f"Accepting adds it to the facts the model is given about {scope.name}, as "
                "adding it on the facts list does."
            ),
            proposal=proposal,
            evidence=_evidence(grant, reason),
            source_id=scope.source_id,
            stream_id=scope.stream_id,
        ),
    )


async def _rule(
    conn: AsyncConnection, change: IgnoreRuleChange, grant: Grant, reason: str
) -> Built | Refused:
    value = (change.pattern or "") if change.rule == "regex" else ""
    problem = actions.rule_problem(
        kind=change.rule, stream_id=change.stream_id, value=value, note=None
    )
    if problem is not None:
        return Refused("invalid", problem)
    where = "every stream"
    if change.stream_id is not None:
        scope = await _scope(conn, None, change.stream_id, hub=False)
        if isinstance(scope, Refused):
            return scope
        where = scope.name
    proposal = {"kind": change.rule, "stream_id": change.stream_id, "text": value}
    title = (
        f"Ignore everything from {where}"
        if change.rule == "stream"
        else f"Ignore lines matching a pattern on {where}"
    )
    return Built(
        IGNORE_RULE,
        Proposed(
            dedupe_key=_key(grant, proposal),
            title=title,
            why=(
                "Accepting adds this ignore rule, as the rules list does, and resolves the open "
                "issues it matches; nothing it matches is alerted on while the rule is kept."
            ),
            proposal=proposal,
            evidence=_evidence(grant, reason),
            stream_id=change.stream_id,
        ),
    )


async def _hours(
    conn: AsyncConnection, change: QuietHoursChange, grant: Grant, reason: str
) -> Built | Refused:
    weekdays = hours_store.weekdays_of(change.days)
    start = hours_store.start_minute_of(change.start)
    scope = await _scope(conn, change.host_id, change.stream_id, hub=False)
    if isinstance(scope, Refused):
        return scope
    source_id = None if scope.stream_id is not None else scope.source_id
    problem = hours_store.check_quiet_hours(
        source_id=source_id,
        stream_id=scope.stream_id,
        weekdays=weekdays,
        start_minute=start,
        minutes=change.minutes,
    )
    if problem is not None:
        return Refused("invalid", problem)
    proposal = {
        "source_id": source_id,
        "stream_id": scope.stream_id,
        "weekdays": weekdays,
        "start_minute": start,
        "minutes": change.minutes,
    }
    if await _same_hours(conn, proposal):
        return Refused("stale", HOURS_ALREADY)
    days = ", ".join(hours_store.day_names(weekdays))
    return Built(
        QUIET_HOURS,
        Proposed(
            dedupe_key=_key(grant, proposal),
            title=(
                f"Quiet hours for {scope.name}: {days} from "
                f"{hours_store.clock_of(start)} for {duration(change.minutes)}"
            ),
            why=(
                f"Accepting adds these quiet hours, which hold back alerts from {scope.name} "
                "while they last, as quiet hours accepted from a suggestion do."
            ),
            proposal=proposal,
            evidence=_evidence(grant, reason),
            source_id=scope.source_id,
            stream_id=scope.stream_id,
        ),
    )


async def _same_hours(conn: AsyncConnection, proposal: dict[str, Any]) -> bool:
    q = quiet_hours.c
    found = await conn.execute(
        select(q.id).where(
            q.source_id.is_(None)
            if proposal["source_id"] is None
            else q.source_id == proposal["source_id"],
            q.stream_id.is_(None)
            if proposal["stream_id"] is None
            else q.stream_id == proposal["stream_id"],
            q.weekdays == proposal["weekdays"],
            q.start_minute == proposal["start_minute"],
            q.minutes == proposal["minutes"],
        )
    )
    return found.first() is not None


# --- Accept and Undo ----------------------------------------------------------------------------


async def _standing(conn: AsyncConnection, suggestion: Suggestion, now_ms: int) -> None:
    """Refuse a proposal whose grant has ended. The grant's row is written first, so that Accept is
    serialised with a revocation, which expires the proposals it ends in its own transaction."""
    if suggestion.grant_id is None or not await lock_live(conn, suggestion.grant_id, now_ms):
        raise NotApplicable(GRANT_ENDED)


def _int(value: Any) -> int:
    # A proposal holds only what `build` wrote; anything else was put there by hand.
    if not isinstance(value, int) or isinstance(value, bool):
        raise NotApplicable(REFUSED)
    return value


def _int_or_none(value: Any) -> int | None:
    return None if value is None else _int(value)


async def _issue_for(conn: AsyncConnection, issue_id: int) -> _Issue:
    found = await _issue(conn, issue_id)
    if found is None:
        raise NotApplicable(ISSUE_GONE)
    return found


class Settle:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        issue_id = _int(suggestion.proposal.get("issue_id"))
        found = await _issue_for(conn, issue_id)
        if found.episode_ms != suggestion.proposal.get("episode_ms"):
            raise NotApplicable(RETURNED)
        if found.status == "resolved":
            raise NotApplicable(ALREADY_RESOLVED)
        await actions.resolve(conn, issue_id, now_ms, proposal=suggestion.id)
        return {"issue_id": issue_id}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        await actions.reopen_if_latest(
            conn,
            _int(applied.get("issue_id")),
            now_ms,
            type_="resolved",
            key="proposal",
            value=suggestion.id,
        )


class IgnoreRule:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        proposal = suggestion.proposal
        kind, value = proposal.get("kind"), proposal.get("text")
        stream_id = _int_or_none(proposal.get("stream_id"))
        if kind not in ("stream", "regex") or not isinstance(value, str):
            raise NotApplicable(REFUSED)
        if actions.rule_problem(kind=kind, stream_id=stream_id, value=value, note=None):
            raise NotApplicable(REFUSED)
        if stream_id is not None and not await _stream_kept(conn, stream_id):
            raise NotApplicable(STREAM_GONE)
        made, resolved = await actions.add_rule(
            conn,
            kind=kind,
            stream_id=stream_id,
            value=value,
            note=None,
            now_ms=now_ms,
            proposal=suggestion.id,
        )
        return {"rule_id": made.id, "resolved": resolved}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        await actions.delete_rule(conn, _int(applied.get("rule_id")))
        for issue_id in await actions.issues_by_proposal(conn, "ignored", suggestion.id):
            await actions.reopen_if_latest(
                conn, issue_id, now_ms, type_="ignored", key="proposal", value=suggestion.id
            )


async def _stream_kept(conn: AsyncConnection, stream_id: int) -> bool:
    found = await conn.execute(
        select(streams.c.id).where(streams.c.id == stream_id, streams.c.gone.is_(False))
    )
    return found.first() is not None


async def _scope_kept(conn: AsyncConnection, source_id: int | None, stream_id: int | None) -> None:
    if stream_id is not None:
        found = await conn.scalar(
            select(streams.c.source_id).where(streams.c.id == stream_id, streams.c.gone.is_(False))
        )
        if found is None or (source_id is not None and found != source_id):
            raise NotApplicable(STREAM_GONE)
    elif (
        source_id is not None
        and await conn.scalar(select(sources.c.id).where(sources.c.id == source_id)) is None
    ):
        raise NotApplicable(HOST_GONE)


class Fact:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        proposal = suggestion.proposal
        text = proposal.get("text")
        source_id = _int_or_none(proposal.get("source_id"))
        stream_id = _int_or_none(proposal.get("stream_id"))
        if not isinstance(text, str) or facts_store.owner_problem(text) is not None:
            raise NotApplicable(REFUSED)
        await _scope_kept(conn, source_id, stream_id)
        if await facts_store.exists_same(conn, text, source_id, stream_id):
            raise NotApplicable(ALREADY_FACT)
        if await facts_store.count(conn) >= facts_store.MAX_FACTS:
            raise NotApplicable(FACTS_FULL)
        fact_id = await facts_store.add(
            conn,
            text=text,
            source_id=source_id,
            stream_id=stream_id,
            now_ms=now_ms,
            origin=facts_store.SUGGESTION,
            suggestion_id=suggestion.id,
        )
        return {"fact_id": fact_id, "text": facts_store.cleaned(text)}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        # Edited by the owner, it is the owner's fact now (`facts.edit` makes it so), and stays.
        await facts_store.remove_suggested(
            conn, _int(applied.get("fact_id")), suggestion.id, applied.get("text")
        )


class Snooze:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        issue_id = _int(suggestion.proposal.get("issue_id"))
        minutes = _int(suggestion.proposal.get("minutes"))
        if not actions.mute_minutes_ok(minutes):
            raise NotApplicable(REFUSED)
        found = await _issue_for(conn, issue_id)
        # From the Accept, as the owner's own mute is counted from when they set it.
        until_ms = now_ms + minutes * _MINUTE_MS
        if found.muted_until_ms is not None and found.muted_until_ms >= until_ms:
            raise NotApplicable(ALREADY_MUTED)
        await actions.set_mute(conn, issue_id, until_ms, now_ms=now_ms, proposal=suggestion.id)
        return {"issue_id": issue_id, "until_ms": until_ms, "before_ms": found.muted_until_ms}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        issue_id = _int(applied.get("issue_id"))
        found = await _issue(conn, issue_id)
        # Changed since, by the owner or by another accepted mute: theirs, and left alone.
        if found is None or found.muted_until_ms != applied.get("until_ms"):
            return
        before = _int_or_none(applied.get("before_ms"))
        await actions.set_mute(
            conn,
            issue_id,
            before if before is not None and before > now_ms else None,
            now_ms=now_ms,
        )


class QuietHours:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        proposal = suggestion.proposal
        source_id = _int_or_none(proposal.get("source_id"))
        stream_id = _int_or_none(proposal.get("stream_id"))
        weekdays = _int(proposal.get("weekdays"))
        start = _int(proposal.get("start_minute"))
        minutes = _int(proposal.get("minutes"))
        if hours_store.check_quiet_hours(
            source_id=source_id,
            stream_id=stream_id,
            weekdays=weekdays,
            start_minute=start,
            minutes=minutes,
        ):
            raise NotApplicable(REFUSED)
        await _scope_kept(conn, source_id, stream_id)
        if await _same_hours(conn, dict(proposal)):
            raise NotApplicable(ALREADY_HOURS)
        made = await hours_store.add(
            conn,
            source_id=source_id,
            stream_id=stream_id,
            weekdays=weekdays,
            start_minute=start,
            minutes=minutes,
            now_ms=now_ms,
            origin="suggestion",
        )
        return {"quiet_hours_id": made}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> None:
        await hours_store.remove(conn, _int(applied.get("quiet_hours_id")))


APPLIERS[SETTLE] = Settle()
APPLIERS[IGNORE_RULE] = IgnoreRule()
APPLIERS[FACT] = Fact()
APPLIERS[SNOOZE] = Snooze()
APPLIERS[QUIET_HOURS] = QuietHours()
