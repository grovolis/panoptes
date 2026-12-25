"""What the owner's Accept and Undo do with an assistant's proposal (`mcp/proposals.py`).

Accept first writes the proposing grant's row, refusing a grant that has ended, so that it is
serialised with a revocation; then it checks the target again, as it is now. Undo reverts what of
the proposal is still as it left it, and says whether anything was. Each applier is registered
when this module is imported, which the app does when it is made.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_events, sources, streams, suggestions
from panoptes.learning.decisions_request import model_problem
from panoptes.mcp.proposals import (
    ALREADY_FACT,
    ALREADY_HOURS,
    ALREADY_MUTED,
    ALREADY_RESOLVED,
    ALREADY_WATCHED,
    FACT,
    FACTS_FULL,
    GRANT_ENDED,
    HOST_GONE,
    IGNORE_RULE,
    ISSUE_GONE,
    QUIET_HOURS,
    REFUSED,
    RETURNED,
    SETTLE,
    SNOOZE,
    STREAM_GONE,
    TOPIC_CHANGED,
    WATCH,
    Issue,
    find_issue,
    same_hours,
    watch_choice,
)
from panoptes.store import actions
from panoptes.store import facts as facts_store
from panoptes.store import quiet_hours as hours_store
from panoptes.store import watches as watches_store
from panoptes.store.grants import lock_live
from panoptes.store.suggestions import APPLIERS, NotApplicable, Status, Suggestion

_MINUTE_MS = 60_000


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


async def _issue_for(conn: AsyncConnection, issue_id: int) -> Issue:
    found = await find_issue(conn, issue_id)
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
    ) -> bool:
        return await actions.reopen_if_latest(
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
        kind, pattern = proposal.get("kind"), proposal.get("pattern")
        stream_id = _int_or_none(proposal.get("stream_id"))
        if kind not in ("stream", "regex") or not isinstance(pattern, str | None):
            raise NotApplicable(REFUSED)
        value = pattern or ""
        if actions.rule_problem(kind=kind, stream_id=stream_id, value=value, note=None):
            raise NotApplicable(REFUSED)
        if stream_id is not None and not await _stream_kept(conn, stream_id):
            raise NotApplicable(STREAM_GONE)
        made, resolved = await actions.add_rule_resolving(
            conn,
            kind=kind,
            stream_id=stream_id,
            value=value,
            note=None,
            now_ms=now_ms,
            proposal=suggestion.id,
        )
        # The issues it resolved, so that its Undo need not search the history for them.
        return {"rule_id": made.id, "resolved": len(resolved), "resolved_ids": resolved}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> bool:
        reverted = await actions.delete_rule(conn, _int(applied.get("rule_id")))
        resolved = applied.get("resolved_ids")
        for issue_id in resolved if isinstance(resolved, list) else []:
            reverted |= await actions.reopen_if_latest(
                conn, _int(issue_id), now_ms, type_="ignored", key="proposal", value=suggestion.id
            )
        return reverted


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
        # The checks it was proposed under, now on the text with the names turned back, which
        # only the owner is told the outcome of.
        if (
            not isinstance(text, str)
            or facts_store.owner_problem(text) is not None
            or model_problem(text) is not None
        ):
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
    ) -> bool:
        # Edited by the owner, it is the owner's fact now (`facts.edit` makes it so), and stays.
        return await facts_store.remove_suggested(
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
        before_proposal = await _muted_by(conn, issue_id, found.muted_until_ms)
        await actions.set_mute(conn, issue_id, until_ms, now_ms=now_ms, proposal=suggestion.id)
        return {
            "issue_id": issue_id,
            "until_ms": until_ms,
            "before_ms": found.muted_until_ms,
            # The accepted proposal that set the mute this one replaced, if one did.
            "before_proposal": before_proposal,
        }

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> bool:
        issue_id = _int(applied.get("issue_id"))
        found = await find_issue(conn, issue_id)
        # Changed since, by the owner or by another accepted mute: theirs, and left alone.
        if found is None or found.muted_until_ms != applied.get("until_ms"):
            return False
        before = _int_or_none(applied.get("before_ms"))
        # The mute it replaced was another proposal's, undone since: putting it back would bring
        # back what the owner took away.
        earlier = _int_or_none(applied.get("before_proposal"))
        if earlier is not None and await _status(conn, earlier) != Status.ACCEPTED:
            before = None
        await actions.set_mute(
            conn,
            issue_id,
            before if before is not None and before > now_ms else None,
            now_ms=now_ms,
        )
        return True


async def _muted_by(conn: AsyncConnection, issue_id: int, until_ms: int | None) -> int | None:
    """The accepted proposal whose mute an issue holds now, if a proposal set it."""
    if until_ms is None:
        return None
    e = issue_events.c
    latest = (
        await conn.execute(
            select(e.type, e.detail)
            .where(e.issue_id == issue_id, e.type.in_(("muted", "unmuted")))
            .order_by(e.at_ms.desc(), e.id.desc())
            .limit(1)
        )
    ).first()
    if latest is None or latest.type != "muted" or not isinstance(latest.detail, dict):
        return None
    proposal = latest.detail.get("proposal")
    if latest.detail.get("until_ms") != until_ms or not isinstance(proposal, int):
        return None
    return proposal


async def _status(conn: AsyncConnection, suggestion_id: int) -> str | None:
    found = await conn.scalar(select(suggestions.c.status).where(suggestions.c.id == suggestion_id))
    return None if found is None else str(found)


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
        if await same_hours(conn, dict(proposal)):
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
    ) -> bool:
        return await hours_store.remove(conn, _int(applied.get("quiet_hours_id")))


class Watch:
    async def apply(
        self, conn: AsyncConnection, suggestion: Suggestion, now_ms: int
    ) -> dict[str, Any]:
        await _standing(conn, suggestion, now_ms)
        proposal = suggestion.proposal
        issue_id = _int(proposal.get("issue_id"))
        scope, loud = proposal.get("scope"), proposal.get("loud")
        if scope not in watches_store.SCOPES or loud not in watches_store.LOUDNESS:
            raise NotApplicable(REFUSED)
        await _issue_for(conn, issue_id)
        way = await watches_store.way(conn, issue_id, scope)
        # A model may have filed the issue under another topic since, which the owner did not read.
        if way is None or not watches_store.same_way(way.matches, proposal.get("matches")):
            raise NotApplicable(TOPIC_CHANGED)
        if scope == watches_store.STREAM and not await _stream_kept(
            conn, _int(way.matches["stream_id"])
        ):
            raise NotApplicable(STREAM_GONE)
        if await watches_store.kept_as_loud(conn, scope, way, loud):
            raise NotApplicable(ALREADY_WATCHED)
        try:
            made = await watches_store.make(
                conn, issue_id, scope, watch_choice(loud), now_ms, origin=watches_store.SUGGESTION
            )
        except ValueError as refused:
            raise NotApplicable(str(refused)) from None
        if made is None:
            raise NotApplicable(ISSUE_GONE)
        return {"watch_id": made.id}

    async def undo(
        self, conn: AsyncConnection, suggestion: Suggestion, applied: dict[str, Any], now_ms: int
    ) -> bool:
        return await watches_store.remove_unchanged(conn, _int(applied.get("watch_id")))


APPLIERS[SETTLE] = Settle()
APPLIERS[IGNORE_RULE] = IgnoreRule()
APPLIERS[FACT] = Fact()
APPLIERS[SNOOZE] = Snooze()
APPLIERS[QUIET_HOURS] = QuietHours()
APPLIERS[WATCH] = Watch()
