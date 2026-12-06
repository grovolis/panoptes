"""`note_issue` and `acknowledge_issue`, under `act`: what each adds to an issue, that each is kept
once however often it is sent, that neither touches anything an alert depends on, and what each
answers and records."""

import asyncio
import json
from typing import Any, get_args

import sqlalchemy as sa
from fastapi import FastAPI
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.auth.grants import Privacy, Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.mcp.aliases import Aliases
from panoptes.mcp.models import EventType
from panoptes.mcp.present import ACT_BYTES, ERROR_BYTES, size_of
from panoptes.store import actions
from panoptes.store.actions import MAX_NOTES
from panoptes.store.grants import create_token_grant
from panoptes.store.secrets import put_secret
from seed import DAY, MIN, H, Seed

HELD = "zqheldsecret0123456789"
TOKEN = "pno_" + "A" * 43


async def token_for(
    engine: AsyncEngine,
    clock: Clock,
    *scopes: Scope,
    privacy: Privacy = "standard",
    name: str = "Laptop agent",
) -> str:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name=name,
            scopes=frozenset({Scope.READ, *scopes}),
            privacy=privacy,
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )
    return token


async def call(app: FastAPI, token: str, tool: str, **arguments: Any) -> CallToolResult:
    async with connect(app, token) as client:
        try:
            return await client.call_tool(tool, arguments)
        except MCPError as error:
            refused = error
    raise refused


def parts(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    structured, summary = result.structured_content, text.text
    assert size_of(structured, summary) <= (ERROR_BYTES if result.is_error else ACT_BYTES)
    assert len(summary) < 300
    return structured, summary


async def answer(app: FastAPI, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await call(app, token, tool, **arguments)
    assert not result.is_error, result
    return parts(result)[0]


async def refusal(app: FastAPI, token: str, tool: str, **arguments: Any) -> str:
    result = await call(app, token, tool, **arguments)
    assert result.is_error
    code: str = parts(result)[0]["code"]
    return code


async def an_issue(engine: AsyncEngine, clock: Clock, **values: Any) -> int:
    seed = Seed(engine, clock.now_ms)
    source = await seed.source("nas")
    return await seed.issue(source, await seed.stream(source, "app"), "ERROR a", **values)


async def events(engine: AsyncEngine, issue_id: int) -> list[tuple[str, dict[str, Any]]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue_id).order_by(e.id)
        )
        return [(row.type, row.detail) for row in rows]


# The only tables a note or an acknowledgement writes: its event, its record, and the grant's last
# use, which the gate writes for every call.
WRITTEN = {"issue_events", "mcp_audit", "grants"}


async def snapshot(engine: AsyncEngine) -> dict[str, list[Any]]:
    """Every row of every other table."""
    tables = [table for table in schema.metadata.sorted_tables if table.name not in WRITTEN]
    async with engine.connect() as conn:
        return {
            table.name: list(await conn.execute(sa.select(table).order_by(*table.c)))
            for table in tables
        }


async def test_both_need_act_and_are_shown_only_with_it(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    reading = await token_for(engine, clock, Scope.LOGS)
    async with connect(mcp_app, reading) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
    assert "note_issue" not in names and "acknowledge_issue" not in names
    assert await refusal(mcp_app, reading, "note_issue", id=found, text="Seen.") == "scope"
    assert await refusal(mcp_app, reading, "acknowledge_issue", id=found) == "scope"
    assert await events(engine, found) == []
    acting = await token_for(engine, clock, Scope.ACT)
    async with connect(mcp_app, acting) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    for name in ("note_issue", "acknowledge_issue"):
        assert listed[name].annotations == ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )


async def test_a_note_is_kept_redacted_and_answered_as_the_assistant_s(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    text = f"Disk full\x1b[31m; key {HELD} and {TOKEN}‮ here."
    result = await call(mcp_app, token, "note_issue", id=found, text=text, key="a-1")
    structured, summary = parts(result)
    # Nothing of the words comes back: an answer that repeated them as kept would tell which
    # guesses are secrets the hub holds, or under Strict which are names it knows.
    assert structured == {"issue_id": found, "at_ms": clock.now_ms}
    assert summary == f"Noted on issue {found}; its status, severity and alerts are unchanged."
    [(kind, detail)] = await events(engine, found)
    assert kind == "noted"
    assert detail == {
        "by": "assistant",
        "grant": detail["grant"],
        "name": "Laptop agent",
        "key": "a-1",
        "episode": clock.now_ms - 5 * MIN - H,
        "text": "Disk full[31m; key [redacted] and [redacted] here.",
    }


async def test_a_note_sent_again_is_kept_once(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    first = await answer(mcp_app, token, "note_issue", id=found, text="Seen.", key="k")
    clock.advance(MIN)
    again = await answer(mcp_app, token, "note_issue", id=found, text="Seen!", key="k")
    assert again == first | {"again": True}
    # Without a key, the same words are the same note.
    await answer(mcp_app, token, "note_issue", id=found, text="Checked the backup.")
    unkeyed = await answer(mcp_app, token, "note_issue", id=found, text="Checked the backup.")
    assert unkeyed["again"] is True
    assert [kind for kind, _ in await events(engine, found)] == ["noted", "noted"]


async def test_a_note_is_at_most_two_thousand_characters_and_cut_to_its_budget(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    assert await refusal(mcp_app, token, "note_issue", id=found, text="x" * 2001) == "invalid"
    assert await refusal(mcp_app, token, "note_issue", id=found, text="") == "invalid"
    assert await refusal(mcp_app, token, "note_issue", id=found, text="a", key="no spaces") == (
        "invalid"
    )
    # Only controls: nothing left to keep.
    assert await refusal(mcp_app, token, "note_issue", id=found, text="\x07​") == "invalid"
    assert await events(engine, found) == []
    wide = "\U0001f4be" * 2000
    structured = await answer(mcp_app, token, "note_issue", id=found, text=wide)
    assert structured == {"issue_id": found, "at_ms": clock.now_ms}
    [(_, detail)] = await events(engine, found)
    assert detail["text"] == wide


async def test_refusals_for_no_issue_and_a_full_issue(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await token_for(engine, clock, Scope.ACT)
    assert await refusal(mcp_app, token, "note_issue", id=999, text="Seen.") == "not_found"
    assert await refusal(mcp_app, token, "acknowledge_issue", id=999) == "not_found"
    found = await an_issue(engine, clock)
    for n in range(MAX_NOTES):
        await answer(mcp_app, token, "note_issue", id=found, text=f"Note {n}.")
    assert await refusal(mcp_app, token, "note_issue", id=found, text="One more.") == "over_cap"
    # Each episode has room of its own: the issue came back, which is news.
    await Seed(engine, clock.now_ms).update(
        schema.issues, found, episode_started_ms=clock.now_ms + MIN, status="returned"
    )
    clock.advance(2 * MIN)
    await answer(mcp_app, token, "note_issue", id=found, text="It came back.")


async def test_notes_sent_at_once_are_kept_once_and_within_the_cap(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    retried = await asyncio.gather(
        *(call(mcp_app, token, "note_issue", id=found, text="Seen.", key="k") for _ in range(10))
    )
    assert not any(result.is_error for result in retried)
    assert len(await events(engine, found)) == 1
    many = await asyncio.gather(
        *(call(mcp_app, token, "note_issue", id=found, text=f"Note {n}.") for n in range(15))
    )
    codes = [parts(result)[0].get("code") for result in many]
    assert codes.count("over_cap") == 6 and codes.count(None) == 9
    assert len(await events(engine, found)) == MAX_NOTES


async def test_an_acknowledgement_is_kept_once_for_each_episode(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock, episode_started_ms=clock.now_ms - H)
    token = await token_for(engine, clock, Scope.ACT)
    first = await answer(mcp_app, token, "acknowledge_issue", id=found)
    assert first == {"issue_id": found, "at_ms": clock.now_ms, "episode_ms": clock.now_ms - H}
    clock.advance(MIN)
    result = await call(mcp_app, token, "acknowledge_issue", id=found)
    structured, summary = parts(result)
    assert structured == first | {"again": True}
    assert summary == f"Issue {found} was already acknowledged in this episode; nothing changed."
    assert [kind for kind, _ in await events(engine, found)] == ["acknowledged"]


async def test_neither_touches_status_severity_mute_pin_or_the_alert_queue(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(
        engine,
        clock,
        status="new",
        severity="alert",
        pin="alert",
        muted_until_ms=clock.now_ms - MIN,
        hard_rule=True,
    )
    pending = await an_issue(engine, clock, status="untriaged")
    await Seed(engine, clock.now_ms).put(
        schema.alert_queue, issue_id=found, queued_ms=clock.now_ms - MIN
    )
    token = await token_for(engine, clock, Scope.ACT, Scope.LOGS)
    before = await snapshot(engine)
    for issue_id in (found, pending):
        await answer(mcp_app, token, "note_issue", id=issue_id, text="Looked.")
        await answer(mcp_app, token, "acknowledge_issue", id=issue_id)
    assert await snapshot(engine) == before


async def test_a_note_after_the_owner_resolves_leaves_the_owner_s_reason_free(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock, status="open")
    async with engine.begin() as conn:
        await actions.resolve(conn, found, clock.now_ms)
    clock.advance(MIN)
    token = await token_for(engine, clock, Scope.ACT)
    await answer(mcp_app, token, "note_issue", id=found, text="Disk replaced, says the log.")
    await answer(mcp_app, token, "acknowledge_issue", id=found)
    async with engine.begin() as conn:
        assert await actions.give_reason(conn, found, "Replaced the disk.") is True
    resolved = (await events(engine, found))[0]
    assert resolved[0] == "resolved" and resolved[1]["reason"] == "Replaced the disk."


async def test_under_strict_the_answer_tells_nothing_of_what_the_note_names(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT, privacy="strict")
    text = f"nas at 192.0.2.77 said {HELD}."
    result = await call(mcp_app, token, "note_issue", id=found, text=text)
    structured, summary = parts(result)
    sent = json.dumps(structured) + summary
    for word in ("nas", "192.0.2.77", HELD, "host-", "ip-", "[redacted]"):
        assert word not in sent
    assert structured == {"issue_id": found, "at_ms": clock.now_ms}
    # Kept for the owner as written, but for the secret.
    [(_, detail)] = await events(engine, found)
    assert detail["text"] == "nas at 192.0.2.77 said [redacted]."


async def test_two_guesses_that_redact_alike_are_two_notes(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    await answer(mcp_app, token, "note_issue", id=found, text=f"key {HELD}")
    # Kept as the same words, but sent as other words: no answer may say which guess was a secret.
    guess = await answer(mcp_app, token, "note_issue", id=found, text=f"key {TOKEN}")
    assert "again" not in guess
    assert [detail["text"] for _, detail in await events(engine, found)] == [
        "key [redacted]",
        "key [redacted]",
    ]


async def test_a_strict_grant_s_aliases_of_known_names_are_kept_as_the_names(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT, privacy="strict")
    async with engine.connect() as conn:
        row = (
            await conn.execute(sa.select(schema.grants).order_by(schema.grants.c.id.desc()))
        ).first()
    assert row is not None
    mine = Aliases(box, row.id, row.created_ms)
    nas, app, address = mine.name("nas"), mine.name("app"), mine.alias("ip", "192.0.2.77")
    other = Aliases(box, row.id + 1, row.created_ms).name("nas")
    text = f"{nas}/{app} at {address}; {other} and host-0000beef too."
    await answer(mcp_app, token, "note_issue", id=found, text=text)
    [(_, detail)] = await events(engine, found)
    # Only this grant's aliases of the names the hub knows are turned back, so that the owner can
    # read the note; an address, another grant's alias and a look-alike stay as they were.
    assert detail["text"] == f"nas/app at {address}; {other} and host-0000beef too."


async def test_get_lists_notes_by_type_without_their_words_or_whose_they_are(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    one = await token_for(engine, clock, Scope.ACT, name="Zqfirst grant")
    two = await token_for(engine, clock, Scope.ACT, name="Zqsecond grant")
    await answer(mcp_app, one, "note_issue", id=found, text="Zqwords of the first.")
    await answer(mcp_app, two, "acknowledge_issue", id=found)
    for token in (one, two):
        result = await call(mcp_app, token, "get", kind="issue", id=found)
        structured = result.structured_content
        assert structured is not None
        sent = json.dumps(structured)
        assert "Zq" not in sent
        assert [event["type"] for event in structured["events"]] == ["acknowledged", "noted"]


async def test_no_number_of_grants_crowds_the_hub_s_own_events_out_of_get(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    seed = Seed(engine, clock.now_ms)
    for n in range(30):
        await seed.insert(
            schema.issue_events,
            issue_id=found,
            at_ms=clock.now_ms - (60 - n) * MIN,
            type="pinned",
            detail={"by": "owner", "pin": "alert"},
        )
    for grant in range(4):
        token = await token_for(engine, clock, Scope.ACT, name=f"Grant {grant}")
        for n in range(MAX_NOTES):
            await answer(mcp_app, token, "note_issue", id=found, text=f"Note {n}.")
        await answer(mcp_app, token, "acknowledge_issue", id=found)
    result = await call(mcp_app, token, "get", kind="issue", id=found)
    assert result.structured_content is not None
    types = [event["type"] for event in result.structured_content["events"]]
    assert types.count("pinned") == 20
    assert len(types) - types.count("pinned") == 10


async def test_each_call_and_refusal_is_recorded(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT)
    reading = await token_for(engine, clock)
    await call(mcp_app, token, "note_issue", id=found, text="Seen.")
    await call(mcp_app, token, "acknowledge_issue", id=found)
    await call(mcp_app, token, "acknowledge_issue", id=999)
    await call(mcp_app, token, "note_issue", id=found, text="x" * 2001)
    await call(mcp_app, reading, "acknowledge_issue", id=found)
    # Only controls: nothing left to keep, which is an argument the tool cannot take.
    await call(mcp_app, token, "note_issue", id=found, text="\x07\u200b")
    for n in range(MAX_NOTES):
        await call(mcp_app, token, "note_issue", id=found, text=f"Note {n}.")
    async with engine.connect() as conn:
        rows = list(await conn.execute(sa.select(schema.mcp_audit).order_by(schema.mcp_audit.c.id)))
    assert [(r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        ("note_issue", f"issue:{found}", "ok", None),
        ("acknowledge_issue", f"issue:{found}", "ok", None),
        ("acknowledge_issue", "issue:999", "refused", "not_found"),
        ("note_issue", None, "invalid", "invalid"),
        ("acknowledge_issue", None, "refused", "scope"),
        ("note_issue", None, "invalid", "invalid"),
        *[("note_issue", f"issue:{found}", "ok", None)] * (MAX_NOTES - 1),
        ("note_issue", f"issue:{found}", "refused", "over_cap"),
    ]
    assert all(r.result_bytes > 0 for r in rows)


def test_the_contract_names_both_events() -> None:
    assert {"noted", "acknowledged"} <= set(get_args(EventType))
