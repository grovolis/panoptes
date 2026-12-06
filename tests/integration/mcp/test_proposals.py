"""`propose`, under `act`: each kind kept as a suggestion that changes nothing until the owner
accepts it, checked by the owner's own rules, frozen, bound to its target, within its caps, and
taken back and closed by Undo."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.types import ToolAnnotations
from sqlalchemy.ext.asyncio import AsyncEngine
from test_note_ack import call, events, parts, refusal

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.auth.grants import Privacy, Scope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.mcp import proposals
from panoptes.mcp.aliases import Aliases
from panoptes.store import actions, facts, suggestions
from panoptes.store.grants import (
    EPOCH_FILE,
    Grant,
    check_epoch,
    create_token_grant,
    revoke,
    revoking,
)
from panoptes.store.quiet_hours import LENGTH, NOT_ONE_SCOPE
from panoptes.store.secrets import put_secret
from panoptes.store.suggestions import (
    NOT_REOPENED,
    OPEN_PER_GRANT,
    SUBMISSIONS_PER_DAY,
    Outcome,
    Status,
)
from panoptes.store.views import Ref
from seed import DAY, MIN, Seed

HELD = "zqheldsecret0123456789"
REASON = "Zq the log says the disk was replaced."


async def grant_for(
    engine: AsyncEngine,
    clock: Clock,
    *scopes: Scope,
    privacy: Privacy = "standard",
    name: str = "Laptop agent",
) -> tuple[Grant, str]:
    async with engine.begin() as conn:
        return await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ, Scope.ACT, *scopes}),
            privacy=privacy,
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )


async def acting(engine: AsyncEngine, clock: Clock, **values: Any) -> str:
    return (await grant_for(engine, clock, **values))[1]


async def propose(app: FastAPI, token: str, reason: str = REASON, **change: Any) -> dict[str, Any]:
    result = await call(app, token, "propose", change=change, reason=reason)
    structured, summary = parts(result)
    assert not result.is_error, structured
    # Never the reason: an assistant reads its own words back nowhere.
    assert "Zq" not in json.dumps(structured) + summary
    return structured


async def refused(app: FastAPI, token: str, **change: Any) -> tuple[str, str]:
    result = await call(app, token, "propose", change=change, reason=REASON)
    assert result.is_error
    structured, _ = parts(result)
    return structured["code"], structured["detail"]


class Hub:
    """A host `nas` with streams `app` and `db`, and issues on `app`."""

    def __init__(self, engine: AsyncEngine, clock: Clock) -> None:
        self.engine = engine
        self.clock = clock
        self.seed = Seed(engine, clock.now_ms)

    async def make(self) -> Hub:
        self.source = await self.seed.source("nas")
        self.app = await self.seed.stream(self.source, "app")
        self.db = await self.seed.stream(self.source, "db")
        return self

    async def issue(self, title: str = "ERROR disk full", **values: Any) -> int:
        return await self.seed.issue(self.source, self.app, title, **values)


@pytest.fixture
async def hub(engine: AsyncEngine, clock: Clock) -> Hub:
    return await Hub(engine, clock).make()


async def row(engine: AsyncEngine, suggestion_id: int) -> suggestions.Suggestion:
    async with engine.connect() as conn:
        found = await suggestions.get(conn, suggestion_id)
    assert found is not None
    return found


async def accept(engine: AsyncEngine, clock: Clock, suggestion_id: int) -> suggestions.Decided:
    found = await row(engine, suggestion_id)
    return await suggestions.accept(engine, suggestion_id, found.revision, clock.now_ms)


async def undo(engine: AsyncEngine, clock: Clock, suggestion_id: int) -> suggestions.Decided:
    found = await row(engine, suggestion_id)
    return await suggestions.undo(engine, suggestion_id, found.revision, clock.now_ms)


async def issue_row(engine: AsyncEngine, issue_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.issues).where(schema.issues.c.id == issue_id))
        ).one()


async def count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


# What a proposal may write: its suggestion, the count it is held to, its record and the grant's
# last use, which the gate writes for every call.
WRITTEN = {"suggestions", "proposal_submissions", "mcp_audit", "grants"}


async def snapshot(engine: AsyncEngine) -> dict[str, list[Any]]:
    tables = [table for table in schema.metadata.sorted_tables if table.name not in WRITTEN]
    async with engine.connect() as conn:
        return {
            table.name: list(await conn.execute(sa.select(table).order_by(*table.c)))
            for table in tables
        }


def changes(hub: Hub, issue: int) -> list[dict[str, Any]]:
    return [
        {"kind": "settle", "issue_id": issue},
        {"kind": "snooze", "issue_id": issue, "minutes": 60},
        {"kind": "fact", "text": "The nightly backup restarts app at 02:00.", "stream_id": hub.app},
        {"kind": "ignore_rule", "rule": "regex", "pattern": "disk full", "stream_id": hub.app},
        {"kind": "ignore_rule", "rule": "stream", "stream_id": hub.db},
        {
            "kind": "quiet_hours",
            "stream_id": hub.app,
            "days": ["mon", "tue"],
            "start": "02:00",
            "minutes": 30,
        },
    ]


async def test_propose_needs_act_and_says_it_changes_nothing(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    async with engine.begin() as conn:
        _, reading = await create_token_grant(
            conn,
            name="Reader",
            scopes=frozenset({Scope.READ, Scope.LOGS}),
            privacy="standard",
            audience="lan",
            expires_ms=clock.now_ms + DAY,
            now_ms=clock.now_ms,
        )
    async with connect(mcp_app, reading) as client:
        assert "propose" not in [tool.name for tool in (await client.list_tools()).tools]
    assert await refusal(
        mcp_app, reading, "propose", change={"kind": "settle", "issue_id": issue}, reason="x"
    ) == ("scope")
    token = await acting(engine, clock)
    async with connect(mcp_app, token) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert listed["propose"].annotations == ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
    )
    assert await count(engine, schema.suggestions) == 0


async def test_each_kind_is_kept_for_the_owner_and_nothing_else_changes(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue(status="new", severity="alert", hard_rule=True)
    await hub.seed.put(schema.alert_queue, issue_id=issue, queued_ms=clock.now_ms - MIN)
    token = await acting(engine, clock)
    before = await snapshot(engine)
    kept = []
    for change in changes(hub, issue):
        result = await call(mcp_app, token, "propose", change=change, reason=REASON)
        structured, summary = parts(result)
        assert not result.is_error
        assert structured == {"suggestion_id": structured["suggestion_id"], "kind": change["kind"]}
        assert summary == (
            f"Proposal {structured['suggestion_id']} ({change['kind']}) is waiting for the "
            "owner, who decides it on the Learning page; nothing has changed."
        )
        kept.append(structured["suggestion_id"])
    assert await snapshot(engine) == before
    for suggestion_id, change in zip(kept, changes(hub, issue), strict=True):
        found = await row(engine, suggestion_id)
        assert found.kind == proposals.KINDS[change["kind"]]
        assert found.status is Status.OPEN
        assert found.evidence["name"] == "Laptop agent"
        assert found.evidence["reason"] == REASON
    assert await count(engine, schema.proposal_submissions) == len(kept)


async def test_the_reason_is_kept_redacted_and_names_come_back_for_a_strict_grant(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, hub: Hub
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    issue = await hub.issue()
    grant, token = await grant_for(engine, clock, privacy="strict")
    alias = Aliases(box, grant.id, grant.created_ms).name("nas")
    reason = f"Zq {alias} said\x1b[31m {HELD}‮ ok."
    kept = await propose(mcp_app, token, reason=reason, kind="settle", issue_id=issue)
    found = await row(engine, kept["suggestion_id"])
    assert found.evidence["reason"] == "Zq nas said[31m [redacted] ok."


async def test_the_same_proposal_again_is_the_one_card_and_counted_once(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    first = await propose(mcp_app, token, kind="snooze", issue_id=issue, minutes=60)
    result = await call(
        mcp_app,
        token,
        "propose",
        change={"kind": "snooze", "issue_id": issue, "minutes": 60},
        reason="Another reason entirely.",
    )
    structured, summary = parts(result)
    assert structured == first | {"again": True}
    assert "already waiting" in summary
    # Frozen: the card keeps the words it was made with.
    assert (await row(engine, first["suggestion_id"])).evidence["reason"] == REASON
    # Another mute is another card.
    other = await propose(mcp_app, token, kind="snooze", issue_id=issue, minutes=120)
    assert other["suggestion_id"] != first["suggestion_id"]
    assert await count(engine, schema.proposal_submissions) == 2


async def test_an_open_proposal_is_never_refreshed(engine: AsyncEngine, clock: Clock) -> None:
    async with engine.begin() as conn:
        with pytest.raises(ValueError):
            await suggestions.offer(conn, proposals.FACT, [], clock.now_ms)


async def test_each_kind_is_checked_by_the_owner_s_own_rules(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, hub: Hub
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    issue = await hub.issue()
    token = await acting(engine, clock)
    cases: list[tuple[dict[str, Any], tuple[str, str]]] = [
        ({"kind": "fact", "text": "x" * 301}, ("invalid", facts.TOO_LONG)),
        ({"kind": "fact", "text": " \t "}, ("invalid", facts.EMPTY)),
        (
            {"kind": "fact", "text": "The key is sk-ant-" + "a" * 40},
            ("invalid", facts.HOLDS_SECRET),
        ),
        ({"kind": "fact", "text": f"The channel uses {HELD}."}, ("invalid", facts.HOLDS_SECRET)),
        (
            {"kind": "fact", "text": "Both.", "host_id": hub.source, "stream_id": hub.app},
            ("invalid", proposals.ONE_SCOPE),
        ),
        (
            {"kind": "fact", "text": "Gone.", "stream_id": 999},
            ("not_found", "There is no stream 999."),
        ),
        ({"kind": "ignore_rule", "rule": "stream"}, ("invalid", actions.CHOOSE_STREAM)),
        (
            {"kind": "ignore_rule", "rule": "regex", "pattern": "(unclosed"},
            ("invalid", "This is not a pattern Panoptes can read. Check its brackets and escapes."),
        ),
        (
            {"kind": "ignore_rule", "rule": "regex", "pattern": ".*"},
            ("invalid", "This pattern matches every line, so it would ignore everything."),
        ),
        (
            {"kind": "ignore_rule", "rule": "regex", "pattern": f"token {HELD}"},
            ("invalid", proposals.PATTERN_HOLDS_SECRET),
        ),
        (
            {
                "kind": "quiet_hours",
                "stream_id": hub.app,
                "days": ["mon"],
                "start": "02:00",
                "minutes": 10,
            },
            ("invalid", LENGTH),
        ),
        (
            {"kind": "quiet_hours", "days": ["mon"], "start": "02:00", "minutes": 30},
            ("invalid", NOT_ONE_SCOPE),
        ),
        ({"kind": "snooze", "issue_id": issue, "minutes": 0}, ("invalid", proposals.SNOOZE_RANGE)),
        (
            {"kind": "snooze", "issue_id": issue, "minutes": actions.MAX_MUTE_MINUTES + 1},
            ("invalid", proposals.SNOOZE_RANGE),
        ),
        ({"kind": "settle", "issue_id": 999}, ("not_found", "There is no issue 999.")),
    ]
    for change, expected in cases:
        assert await refused(mcp_app, token, **change) == expected, change
    # The arguments' own shapes are the arguments model's.
    for change in (
        {"kind": "delete_everything"},
        {"kind": "settle"},
        {
            "kind": "quiet_hours",
            "stream_id": hub.app,
            "days": ["noday"],
            "start": "2am",
            "minutes": 30,
        },
        {"kind": "settle", "issue_id": issue, "extra": 1},
    ):
        code, _ = await refused(mcp_app, token, **change)
        assert code == "invalid", change
    assert await count(engine, schema.suggestions) == 0
    assert await count(engine, schema.proposal_submissions) == 0


async def test_a_change_already_made_is_stale(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    resolved = await hub.issue(status="resolved")
    muted = await hub.issue("ERROR other", muted_until_ms=clock.now_ms + DAY)
    token = await acting(engine, clock)
    assert (await refused(mcp_app, token, kind="settle", issue_id=resolved))[0] == "stale"
    assert (await refused(mcp_app, token, kind="snooze", issue_id=muted, minutes=60))[0] == "stale"
    async with engine.begin() as conn:
        await facts.add(conn, text="App restarts nightly.", stream_id=hub.app, now_ms=clock.now_ms)
    code, _ = await refused(
        mcp_app, token, kind="fact", text="app  RESTARTS nightly.", stream_id=hub.app
    )
    assert code == "stale"


async def test_accept_applies_each_kind_and_undo_takes_it_back_and_closes_it(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    other = await hub.issue("ERROR other")
    token = await acting(engine, clock)
    settle = await propose(mcp_app, token, kind="settle", issue_id=issue)
    snooze = await propose(mcp_app, token, kind="snooze", issue_id=other, minutes=90)
    fact = await propose(
        mcp_app, token, kind="fact", text="Backups run at two.", host_id=hub.source
    )
    rule = await propose(mcp_app, token, kind="ignore_rule", rule="stream", stream_id=hub.db)
    hours = await propose(
        mcp_app,
        token,
        kind="quiet_hours",
        host_id=hub.source,
        days=["sun"],
        start="23:30",
        minutes=60,
    )
    clock.advance(MIN)
    for kept in (settle, snooze, fact, rule, hours):
        decided = await accept(engine, clock, kept["suggestion_id"])
        assert decided.outcome is Outcome.DONE, decided
    assert (await issue_row(engine, issue)).status == "resolved"
    assert (await issue_row(engine, other)).muted_until_ms == clock.now_ms + 90 * MIN
    async with engine.connect() as conn:
        [kept_fact] = await facts.all_facts(conn)
        assert (kept_fact.text, kept_fact.source_id, kept_fact.origin) == (
            "Backups run at two.",
            hub.source,
            "suggestion",
        )
        [made] = await actions.list_rules(conn)
        assert (made.kind, made.stream) == ("stream", Ref(hub.db, "db"))
        [quiet] = list(await conn.execute(sa.select(schema.quiet_hours)))
        assert (quiet.source_id, quiet.start_minute, quiet.minutes) == (hub.source, 1410, 60)
    resolved = [detail for kind, detail in await events(engine, issue) if kind == "resolved"]
    assert resolved == [{"by": "owner", "from": "untriaged", "proposal": settle["suggestion_id"]}]
    clock.advance(MIN)
    for kept in (settle, snooze, fact, rule, hours):
        decided = await undo(engine, clock, kept["suggestion_id"])
        assert decided.outcome is Outcome.DONE, decided
        assert decided.suggestion is not None and decided.suggestion.status is Status.UNDONE
    assert (await issue_row(engine, issue)).status == "untriaged"
    assert (await issue_row(engine, other)).muted_until_ms is None
    for table in (schema.facts, schema.ignore_rules, schema.quiet_hours):
        assert await count(engine, table) == 0
    # Closed for good: neither Undo nor Accept opens it again.
    again = await undo(engine, clock, settle["suggestion_id"])
    assert again.outcome is Outcome.WRONG_STATE
    assert (await accept(engine, clock, settle["suggestion_id"])).outcome is Outcome.WRONG_STATE
    async with engine.connect() as conn:
        listed = await suggestions.listing(conn, clock.now_ms)
    assert listed.open == []
    assert {s.status for s in listed.recent} == {Status.UNDONE}


async def test_accept_checks_the_target_again(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    settle = await propose(mcp_app, token, kind="settle", issue_id=issue)
    rule = await propose(mcp_app, token, kind="ignore_rule", rule="stream", stream_id=hub.db)
    fact = await propose(mcp_app, token, kind="fact", text="Db is a replica.", stream_id=hub.db)
    async with engine.begin() as conn:
        await actions.resolve(conn, issue, clock.now_ms)
    await hub.seed.update(schema.streams, hub.db, gone=True)
    for kept, sentence in (
        (settle, proposals.ALREADY_RESOLVED),
        (rule, proposals.STREAM_GONE),
        (fact, proposals.STREAM_GONE),
    ):
        decided = await accept(engine, clock, kept["suggestion_id"])
        assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, sentence)
        assert (await row(engine, kept["suggestion_id"])).status is Status.EXPIRED
    assert await count(engine, schema.ignore_rules) == 0
    assert await count(engine, schema.facts) == 0


async def test_settle_is_bound_to_the_episode_it_was_proposed_in(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue(status="open")
    token = await acting(engine, clock)
    settle = await propose(mcp_app, token, kind="settle", issue_id=issue)
    # It resolved and came back: a new episode, which the old proposal knew nothing of.
    await hub.seed.update(
        schema.issues, issue, status="returned", episode_started_ms=clock.now_ms + MIN
    )
    clock.advance(2 * MIN)
    decided = await accept(engine, clock, settle["suggestion_id"])
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, proposals.RETURNED)
    assert (await issue_row(engine, issue)).status == "returned"


async def test_undo_of_a_rule_reopens_only_what_it_still_resolves(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    kept, returned, again, elsewhere = (
        await hub.issue("ERROR disk full on sda", status="open"),
        await hub.issue("ERROR disk full on sdb", status="untriaged"),
        await hub.issue("ERROR disk full on sdc", status="open"),
        await hub.issue("ERROR network down", status="open"),
    )
    token = await acting(engine, clock)
    rule = await propose(
        mcp_app, token, kind="ignore_rule", rule="regex", pattern="disk full", stream_id=hub.app
    )
    clock.advance(MIN)
    decided = await accept(engine, clock, rule["suggestion_id"])
    assert decided.suggestion is not None and decided.suggestion.applied is not None
    assert decided.suggestion.applied["resolved"] == 3
    for issue_id in (kept, returned, again):
        assert (await issue_row(engine, issue_id)).status == "resolved"
    assert (await issue_row(engine, elsewhere)).status == "open"
    clock.advance(MIN)
    # Later: one came back, as a pass would record it, and the owner reopened another and
    # resolved it again themselves.
    await hub.seed.update(schema.issues, returned, status="returned")
    await hub.seed.insert(
        schema.issue_events, issue_id=returned, at_ms=clock.now_ms, type="returned", detail={}
    )
    async with engine.begin() as conn:
        await actions.reopen(conn, again, clock.now_ms)
        await actions.resolve(conn, again, clock.now_ms)
    clock.advance(MIN)
    assert (await undo(engine, clock, rule["suggestion_id"])).outcome is Outcome.DONE
    assert await count(engine, schema.ignore_rules) == 0
    assert (await issue_row(engine, kept)).status == "open"
    assert (await issue_row(engine, returned)).status == "returned"
    assert (await issue_row(engine, again)).status == "resolved"
    assert (await issue_row(engine, elsewhere)).status == "open"


async def test_undo_leaves_what_the_owner_changed_since(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue(status="open")
    other = await hub.issue("ERROR other")
    token = await acting(engine, clock)
    settle = await propose(mcp_app, token, kind="settle", issue_id=issue)
    snooze = await propose(mcp_app, token, kind="snooze", issue_id=other, minutes=60)
    fact = await propose(mcp_app, token, kind="fact", text="Backups run at two.")
    hours = await propose(
        mcp_app,
        token,
        kind="quiet_hours",
        stream_id=hub.app,
        days=["mon"],
        start="01:00",
        minutes=60,
    )
    for kept in (settle, snooze, fact, hours):
        assert (await accept(engine, clock, kept["suggestion_id"])).outcome is Outcome.DONE
    clock.advance(MIN)
    owners_mute = clock.now_ms + 7 * DAY
    async with engine.begin() as conn:
        # The owner reopened the issue, set a mute of their own, edited the fact and removed the
        # hours.
        await actions.reopen(conn, issue, clock.now_ms)
        await actions.set_mute(conn, other, owners_mute, now_ms=clock.now_ms)
        [kept_fact] = await facts.all_facts(conn)
        await facts.edit(conn, kept_fact.id, "Backups run at three.")
        [quiet_id] = list(await conn.scalars(sa.select(schema.quiet_hours.c.id)))
        await conn.execute(sa.delete(schema.quiet_hours))
    clock.advance(MIN)
    reopened = len(await events(engine, issue))
    for kept in (settle, snooze, fact, hours):
        decided = await undo(engine, clock, kept["suggestion_id"])
        assert decided.outcome is Outcome.DONE
        assert (await row(engine, kept["suggestion_id"])).status is Status.UNDONE
    assert (await issue_row(engine, issue)).status == "open"
    assert len(await events(engine, issue)) == reopened
    assert (await issue_row(engine, other)).muted_until_ms == owners_mute
    async with engine.connect() as conn:
        [kept_fact] = await facts.all_facts(conn)
    assert (kept_fact.text, kept_fact.origin) == ("Backups run at three.", "owner")
    assert quiet_id


async def test_undo_of_a_snooze_puts_back_the_mute_it_replaced(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    earlier = clock.now_ms + 30 * MIN
    issue = await hub.issue(muted_until_ms=earlier)
    token = await acting(engine, clock)
    snooze = await propose(mcp_app, token, kind="snooze", issue_id=issue, minutes=120)
    assert (await accept(engine, clock, snooze["suggestion_id"])).outcome is Outcome.DONE
    assert (await undo(engine, clock, snooze["suggestion_id"])).outcome is Outcome.DONE
    assert (await issue_row(engine, issue)).muted_until_ms == earlier


async def test_accepted_then_revoked_then_undone_stays_closed(
    mcp_app: FastAPI, engine: AsyncEngine, settings: Settings, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue(status="open")
    grant, token = await grant_for(engine, clock)
    settle = await propose(mcp_app, token, kind="settle", issue_id=issue)
    waiting = await propose(mcp_app, token, kind="snooze", issue_id=issue, minutes=60)
    assert (await accept(engine, clock, settle["suggestion_id"])).outcome is Outcome.DONE
    clock.advance(MIN)
    async with revoking(engine, settings.data_dir) as (conn, rotation):
        assert await revoke(conn, grant.id, clock.now_ms, rotation=rotation)
    # Revoking expired the one still open, in its own transaction.
    assert (await row(engine, waiting["suggestion_id"])).status is Status.EXPIRED
    assert (await accept(engine, clock, waiting["suggestion_id"])).outcome is Outcome.WRONG_STATE
    clock.advance(MIN)
    decided = await undo(engine, clock, settle["suggestion_id"])
    assert decided.outcome is Outcome.DONE
    assert (await row(engine, settle["suggestion_id"])).status is Status.UNDONE
    assert (await issue_row(engine, issue)).status == "open"
    async with engine.connect() as conn:
        assert (await suggestions.listing(conn, clock.now_ms)).open == []


async def test_a_dismissed_proposal_is_not_opened_again(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    kept = await propose(mcp_app, token, kind="settle", issue_id=issue)
    found = await row(engine, kept["suggestion_id"])
    async with engine.begin() as conn:
        dismissed = await suggestions.dismiss(conn, found.id, found.revision, clock.now_ms)
    assert dismissed.suggestion is not None
    assert not suggestions.undoable(dismissed.suggestion)
    decided = await undo(engine, clock, kept["suggestion_id"])
    assert (decided.outcome, decided.sentence) == (Outcome.WRONG_STATE, NOT_REOPENED)
    assert (await row(engine, kept["suggestion_id"])).status is Status.DISMISSED


async def test_a_proposal_of_a_grant_that_ran_out_cannot_be_accepted(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    kept = await propose(mcp_app, token, kind="settle", issue_id=issue)
    clock.advance(31 * DAY)
    decided = await accept(engine, clock, kept["suggestion_id"])
    assert (decided.outcome, decided.sentence) == (Outcome.NOT_APPLICABLE, proposals.GRANT_ENDED)
    assert (await issue_row(engine, issue)).status == "untriaged"


async def test_the_epoch_check_at_start_expires_open_proposals(
    mcp_app: FastAPI, engine: AsyncEngine, settings: Settings, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    kept = await propose(mcp_app, token, kind="settle", issue_id=issue)
    (Path(settings.data_dir) / EPOCH_FILE).unlink(missing_ok=True)
    assert await check_epoch(engine, settings.data_dir, clock.now_ms) == 1
    assert (await row(engine, kept["suggestion_id"])).status is Status.EXPIRED


async def test_a_grant_holds_ten_open_proposals_even_sent_at_once(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    sent = await asyncio.gather(
        *(
            call(
                mcp_app,
                token,
                "propose",
                change={"kind": "snooze", "issue_id": issue, "minutes": n + 1},
                reason=REASON,
            )
            for n in range(20)
        )
    )
    codes = [parts(result)[0].get("code") for result in sent]
    assert codes.count(None) == OPEN_PER_GRANT
    assert codes.count("over_cap") == 20 - OPEN_PER_GRANT
    assert await count(engine, schema.suggestions) == OPEN_PER_GRANT
    # A decision frees a place among the open, and nothing else does.
    first = min(r.structured_content["suggestion_id"] for r in sent if not r.is_error)
    found = await row(engine, first)
    async with engine.begin() as conn:
        await suggestions.dismiss(conn, first, found.revision, clock.now_ms)
    await propose(mcp_app, token, kind="snooze", issue_id=issue, minutes=500)
    assert (await refused(mcp_app, token, kind="snooze", issue_id=issue, minutes=501))[0] == (
        "over_cap"
    )


async def test_twenty_a_day_across_grants_even_sent_at_once_and_after_undo(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    tokens = [await acting(engine, clock, name=f"Agent {n}") for n in range(3)]
    sent = await asyncio.gather(
        *(
            call(
                mcp_app,
                tokens[n % 3],
                "propose",
                change={"kind": "snooze", "issue_id": issue, "minutes": n + 1},
                reason=REASON,
            )
            for n in range(25)
        )
    )
    kept = [r.structured_content["suggestion_id"] for r in sent if not r.is_error]
    assert len(kept) == SUBMISSIONS_PER_DAY
    assert await count(engine, schema.proposal_submissions) == SUBMISSIONS_PER_DAY
    # Accepting and undoing frees nothing for the day: the submission still counts.
    for suggestion_id in kept[:2]:
        await accept(engine, clock, suggestion_id)
        await undo(engine, clock, suggestion_id)
    fresh = await acting(engine, clock, name="Fresh agent")
    code, detail = await refused(mcp_app, fresh, kind="snooze", issue_id=issue, minutes=600)
    assert code == "over_cap" and "last day" in detail
    clock.advance(DAY)
    await propose(mcp_app, fresh, kind="snooze", issue_id=issue, minutes=600)


async def test_every_proposal_is_audited_by_its_target(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue()
    token = await acting(engine, clock)
    await propose(mcp_app, token, kind="settle", issue_id=issue)
    await propose(mcp_app, token, kind="fact", text="A fact.", stream_id=hub.app)
    await propose(mcp_app, token, kind="fact", text="Hub fact.")
    await refused(mcp_app, token, kind="settle", issue_id=999)
    await refused(mcp_app, token, kind="nothing")
    async with engine.connect() as conn:
        rows = list(
            await conn.execute(
                sa.select(
                    schema.mcp_audit.c.tool,
                    schema.mcp_audit.c.target,
                    schema.mcp_audit.c.outcome,
                    schema.mcp_audit.c.error_code,
                ).order_by(schema.mcp_audit.c.id)
            )
        )
    assert [tuple(r) for r in rows] == [
        ("propose", f"issue:{issue}", "ok", None),
        ("propose", f"stream:{hub.app}", "ok", None),
        ("propose", None, "ok", None),
        ("propose", "issue:999", "refused", "not_found"),
        ("propose", None, "invalid", "invalid"),
    ]


async def test_undo_of_an_earlier_settle_leaves_a_later_one_s_resolution(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, hub: Hub
) -> None:
    issue = await hub.issue(status="open")
    first_token = await acting(engine, clock)
    second_token = await acting(engine, clock, name="Desktop agent")
    first = await propose(mcp_app, first_token, kind="settle", issue_id=issue)
    second = await propose(mcp_app, second_token, kind="settle", issue_id=issue)
    assert (await accept(engine, clock, first["suggestion_id"])).outcome is Outcome.DONE
    clock.advance(MIN)
    async with engine.begin() as conn:
        await actions.reopen(conn, issue, clock.now_ms)
    clock.advance(MIN)
    assert (await accept(engine, clock, second["suggestion_id"])).outcome is Outcome.DONE
    clock.advance(MIN)
    # The resolution now is the second proposal's, which the first's Undo leaves alone.
    assert (await undo(engine, clock, first["suggestion_id"])).outcome is Outcome.DONE
    assert (await issue_row(engine, issue)).status == "resolved"
    assert (await undo(engine, clock, second["suggestion_id"])).outcome is Outcome.DONE
    assert (await issue_row(engine, issue)).status == "open"
