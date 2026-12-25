"""What an assistant may propose through `propose`, and how each kind is checked when proposed.

Settling an issue, ignoring what a rule matches, a fact for the model, a mute and quiet hours could
each keep an alert from being sent, and a watch could send more of them, so an assistant never makes
one: it proposes one, stored as a suggestion of a kind of its own (`mcp_settle`, `mcp_ignore_rule`,
`mcp_fact`, `mcp_snooze`, `mcp_quiet_hours`, `mcp_watch`) for the owner to accept on the Tuning
page, as they accept the hub's own. Each is checked by the rules the owner's own way of making it is
checked by, when proposed and again at Accept, which also checks that its target is still as it was
proposed for.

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
- `mcp_watch` removes the watch while it is as accepted; one the owner has changed stays.

The appliers are in `mcp/appliers.py`. Under Strict, nothing answered may depend on a name an alias
stands for: what is judged for the answer (length, the checks, whether it is the same proposal
again) is the change as sent, and only what is stored has this grant's aliases turned back.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issues, quiet_hours, sources, streams
from panoptes.learning.decisions_request import clean_fact, model_problem
from panoptes.mcp.models import ErrorCode
from panoptes.mcp.present import strip_controls
from panoptes.pipeline.redact import Redactor
from panoptes.store import actions
from panoptes.store import facts as facts_store
from panoptes.store import quiet_hours as hours_store
from panoptes.store import watches as watches_store
from panoptes.store.grants import Grant
from panoptes.store.suggestions import ASSISTANT_PREFIX, Proposed

SETTLE = f"{ASSISTANT_PREFIX}settle"
IGNORE_RULE = f"{ASSISTANT_PREFIX}ignore_rule"
FACT = f"{ASSISTANT_PREFIX}fact"
SNOOZE = f"{ASSISTANT_PREFIX}snooze"
QUIET_HOURS = f"{ASSISTANT_PREFIX}quiet_hours"
WATCH = f"{ASSISTANT_PREFIX}watch"

ChangeKind = Literal["settle", "ignore_rule", "fact", "snooze", "quiet_hours", "watch"]
KINDS: dict[str, str] = {
    "settle": SETTLE,
    "ignore_rule": IGNORE_RULE,
    "fact": FACT,
    "snooze": SNOOZE,
    "quiet_hours": QUIET_HOURS,
    "watch": WATCH,
}

_MAX_ID = 2**53
_Id = Annotated[StrictInt, Field(ge=1, le=_MAX_ID)]
# As sent; each is then held to its own rule, as the owner's form holds it.
MAX_TEXT_CHARS = 2_000
_DAY = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
# Names in a card's title are cut, since a title is one line on the Tuning page.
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
WATCH_ALREADY = "The owner has a watch just as wide and at least as loud already."
NOT_WATCHED_SO = "Issue {id} cannot be watched that way: it has no topic, or no stream."
ENDED = "This grant has ended, so it can propose nothing."
FACT_ORDERS = (
    "A fact says how the setup is; one that reads as an order, such as to ignore, mute or never "
    "alert on something, is not kept."
)
# `model_problem`'s words, as the facts list would say them.
_FACT_PROBLEMS = {
    "empty": facts_store.EMPTY,
    "too_long": facts_store.TOO_LONG,
    "secret": facts_store.HOLDS_SECRET,
    "words": FACT_ORDERS,
}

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
ALREADY_WATCHED = "You have a watch just as wide and at least as loud already."
TOPIC_CHANGED = (
    "What this would watch has changed since it was proposed, such as the issue's topic, so it no "
    "longer stands."
)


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


class WatchChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["watch"]
    issue_id: _Id
    scope: Literal["issue", "topic_host", "topic", "stream"]
    loud: Literal["alert", "digest"]


Change = Annotated[
    SettleChange | SnoozeChange | FactChange | IgnoreRuleChange | QuietHoursChange | WatchChange,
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


def _same(text: str) -> str:
    return text


@dataclass(frozen=True)
class Author:
    """Who proposes, and what of theirs a proposal is made with: the grant, its reason as kept,
    the proposal's key (the same change sent again by the same grant is the one card), the hub's
    redactor and how this grant's aliases are turned back into the names they stand for."""

    grant: Grant
    reason: str
    key: str
    redactor: Redactor
    name_back: Callable[[str, Callable[[str], str]], str]

    def evidence(self) -> dict[str, Any]:
        # The grant's name as it was, since a restore deletes grants and the card should still
        # say who proposed it; the reason is the assistant's, kept as untrusted text.
        return {
            "by": "assistant",
            "grant": self.grant.id,
            "name": self.grant.name,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Issue:
    id: int
    title: str
    status: str
    episode_ms: int
    muted_until_ms: int | None
    where: str


async def find_issue(conn: AsyncConnection, issue_id: int) -> Issue | None:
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
    return Issue(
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
    change: SettleChange
    | SnoozeChange
    | FactChange
    | IgnoreRuleChange
    | QuietHoursChange
    | WatchChange,
    *,
    author: Author,
    now_ms: int,
) -> Built | Refused:
    """The suggestion a change would be, checked as the owner's own way of making it is checked,
    or why it is refused. Only reads; the target is checked again at Accept."""
    if isinstance(change, SettleChange | SnoozeChange):
        found = await find_issue(conn, change.issue_id)
        if found is None:
            return Refused("not_found", NO_ISSUE.format(id=change.issue_id))
        if isinstance(change, SettleChange):
            return _settle(found, author)
        return _snooze(found, change.minutes, author, now_ms)
    if isinstance(change, FactChange):
        return await _fact(conn, change, author)
    if isinstance(change, IgnoreRuleChange):
        return await _rule(conn, change, author)
    if isinstance(change, WatchChange):
        return await _watch(conn, change, author, now_ms)
    return await _hours(conn, change, author)


def _settle(found: Issue, author: Author) -> Built | Refused:
    if found.status == "resolved":
        return Refused("stale", RESOLVED_ALREADY.format(id=found.id))
    # Bound to the episode it was proposed in, so that an issue that has come back since is not
    # settled by what was said of it before.
    proposal = {"issue_id": found.id, "episode_ms": found.episode_ms, "title": found.title}
    return Built(
        SETTLE,
        Proposed(
            dedupe_key=author.key,
            title=f"Resolve issue {found.id} on {found.where}",
            why=(
                "Accepting resolves it, as Resolve on its page does; if it happens again it "
                "returns as news. It applies only while the issue has not come back since."
            ),
            proposal=proposal,
            evidence=author.evidence(),
            issue_id=found.id,
        ),
    )


def _snooze(found: Issue, minutes: int, author: Author, now_ms: int) -> Built | Refused:
    if not actions.mute_minutes_ok(minutes):
        return Refused("invalid", SNOOZE_RANGE)
    if found.muted_until_ms is not None and found.muted_until_ms >= now_ms + minutes * _MINUTE_MS:
        return Refused("stale", MUTED_LONGER.format(id=found.id))
    proposal = {"issue_id": found.id, "minutes": minutes, "title": found.title}
    return Built(
        SNOOZE,
        Proposed(
            dedupe_key=author.key,
            title=f"Mute issue {found.id} on {found.where} for {duration(minutes)}",
            why=(
                f"Accepting mutes it for {duration(minutes)} from then, as Mute on its page "
                "does: nothing about it is sent until the mute ends."
            ),
            proposal=proposal,
            evidence=author.evidence(),
            issue_id=found.id,
        ),
    )


async def _fact(conn: AsyncConnection, change: FactChange, author: Author) -> Built | Refused:
    scope = await _scope(conn, change.host_id, change.stream_id, hub=True)
    if isinstance(scope, Refused):
        return scope
    # The facts list's checks, on the text as sent, whose secrets they find by shape alone; then
    # those a fact the hub's own model proposed is held to, since an assistant is no more trusted
    # an author than that model. A secret only the hub knows is kept redacted rather than
    # refused, and the length was judged as sent, so that no answer depends on either.
    raw = clean_fact(strip_controls(change.text))
    sent = clean_fact(author.redactor.redact(raw))
    problem = facts_store.owner_problem(raw)
    said = model_problem(sent, author.redactor) if problem is None else None
    if said is not None and said != "too_long":
        problem = _FACT_PROBLEMS[said]
    if problem is not None:
        return Refused("invalid", problem)
    text = clean_fact(author.redactor.redact(author.name_back(strip_controls(change.text), _same)))
    # Only a text whose aliases changed nothing is compared, since whether a fact holding a name
    # is kept already would tell what the alias stands for; Accept compares every one.
    if text == sent and await facts_store.exists_same(conn, text, scope.source_id, scope.stream_id):
        return Refused("stale", FACT_ALREADY)
    proposal = {"text": text, "source_id": scope.source_id, "stream_id": scope.stream_id}
    return Built(
        FACT,
        Proposed(
            dedupe_key=author.key,
            title=f"Remember a fact about {scope.name}",
            why=(
                f"Accepting adds it to the facts the model is given about {scope.name}, as "
                "adding it on the facts list does."
            ),
            proposal=proposal,
            evidence=author.evidence(),
            source_id=scope.source_id,
            stream_id=scope.stream_id,
        ),
    )


async def _rule(conn: AsyncConnection, change: IgnoreRuleChange, author: Author) -> Built | Refused:
    sent = strip_controls(change.pattern or "") if change.rule == "regex" else ""
    problem = actions.rule_problem(
        kind=change.rule, stream_id=change.stream_id, value=sent, note=None
    )
    if problem is not None:
        return Refused("invalid", problem)
    where = "every stream"
    if change.stream_id is not None:
        scope = await _scope(conn, None, change.stream_id, hub=False)
        if isinstance(scope, Refused):
            return scope
        where = scope.name
    # A name turned back is escaped, so that its dots match only dots.
    pattern = author.name_back(sent, re.escape) if change.rule == "regex" else None
    proposal = {"kind": change.rule, "stream_id": change.stream_id, "pattern": pattern}
    title = (
        f"Ignore everything from {where}"
        if change.rule == "stream"
        else f"Ignore lines matching a pattern on {where}"
    )
    return Built(
        IGNORE_RULE,
        Proposed(
            dedupe_key=author.key,
            title=title,
            why=(
                "Accepting adds this ignore rule, as the rules list does, and resolves the open "
                "issues it matches; nothing it matches is alerted on while the rule is kept."
            ),
            proposal=proposal,
            evidence=author.evidence(),
            stream_id=change.stream_id,
        ),
    )


async def _hours(
    conn: AsyncConnection, change: QuietHoursChange, author: Author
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
    if await same_hours(conn, proposal):
        return Refused("stale", HOURS_ALREADY)
    days = ", ".join(hours_store.day_names(weekdays))
    return Built(
        QUIET_HOURS,
        Proposed(
            dedupe_key=author.key,
            title=(
                f"Quiet hours for {scope.name}: {days} from "
                f"{hours_store.clock_of(start)} for {duration(change.minutes)}"
            ),
            why=(
                f"Accepting adds these quiet hours, which hold back alerts from {scope.name} "
                "while they last, as quiet hours accepted from a suggestion do."
            ),
            proposal=proposal,
            evidence=author.evidence(),
            source_id=scope.source_id,
            stream_id=scope.stream_id,
        ),
    )


def watch_choice(loud: str) -> watches_store.Choice:
    """How a proposed watch speaks: each time what it matches begins or comes back, as the
    owner's own form starts. Never through quiet hours, which only the owner may choose."""
    return watches_store.Choice(loud=loud, cadence="once")


async def _watch(
    conn: AsyncConnection, change: WatchChange, author: Author, now_ms: int
) -> Built | Refused:
    found = await find_issue(conn, change.issue_id)
    if found is None:
        return Refused("not_found", NO_ISSUE.format(id=change.issue_id))
    way = await watches_store.way(conn, change.issue_id, change.scope)
    if way is None:
        return Refused("invalid", NOT_WATCHED_SO.format(id=change.issue_id))
    if change.scope == watches_store.STREAM:
        scope = await _scope(conn, None, way.matches["stream_id"], hub=False)
        if isinstance(scope, Refused):
            return scope
    if await watches_store.kept_as_loud(conn, change.scope, way, change.loud):
        return Refused("stale", WATCH_ALREADY)
    if await watches_store.full(conn):
        return Refused("over_cap", watches_store.FULL)
    matched, anyway = (await watches_store.would_match(conn, change.issue_id, now_ms))[change.scope]
    # The topic is a model's words, so the title names the issue it is the topic of, and the card
    # shows the topic itself as text.
    what = {
        watches_store.ISSUE: f"issue {found.id} on {found.where}",
        watches_store.TOPIC_HOST: f"the topic of issue {found.id} on its host",
        watches_store.TOPIC: f"the topic of issue {found.id} on every host",
        watches_store.STREAM: f"everything from {found.where}",
    }[change.scope]
    sent = "alerts you" if change.loud == "alert" else "puts it in the digest"
    return Built(
        WATCH,
        Proposed(
            dedupe_key=author.key,
            title=f"Watch {what}",
            why=(
                f"Accepting adds a watch that {sent} each time this begins or comes back, "
                "whatever the model makes of it. Quiet hours still hold. You can change or remove "
                "it under Watches."
            ),
            proposal={
                "issue_id": found.id,
                "scope": change.scope,
                "loud": change.loud,
                "title": way.title,
                "matches": way.matches,
            },
            evidence=author.evidence() | {"matched": matched, "alerted_anyway": anyway},
            issue_id=found.id,
        ),
    )


async def same_hours(conn: AsyncConnection, proposal: dict[str, Any]) -> bool:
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
