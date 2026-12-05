"""`note_issue` and `acknowledge_issue`, under `act`: what each adds to an issue, that each is kept
once however often it is sent, that neither touches anything an alert depends on, and what each
answers and records."""

from typing import Any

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


async def snapshot(engine: AsyncEngine) -> dict[str, list[Any]]:
    """Every row an alert, a pass or the owner's own record depends on."""
    tables = (
        schema.issues,
        schema.alert_queue,
        schema.suggestions,
        schema.ignore_rules,
        schema.streams,
    )
    async with engine.connect() as conn:
        return {
            table.name: list(await conn.execute(sa.select(table).order_by(*table.primary_key)))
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
    kept = "Disk full[31m; key [redacted] and [redacted] here."
    assert structured == {
        "issue_id": found,
        "at_ms": clock.now_ms,
        "untrusted": {"origin": "assistant", "text": kept},
    }
    assert summary == f"Noted on issue {found}; its status, severity and alerts are unchanged."
    [(kind, detail)] = await events(engine, found)
    assert kind == "noted"
    assert detail == {
        "by": "assistant",
        "grant": detail["grant"],
        "name": "Laptop agent",
        "key": "a-1",
        "text": kept,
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
    assert structured["truncated"] is True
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
    before = await snapshot(engine)
    token = await token_for(engine, clock, Scope.ACT, Scope.LOGS)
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


async def test_under_strict_the_answer_hides_what_the_note_names(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    found = await an_issue(engine, clock)
    token = await token_for(engine, clock, Scope.ACT, privacy="strict")
    structured = await answer(
        mcp_app, token, "note_issue", id=found, text="nas at 192.0.2.77 is full."
    )
    shown = structured["untrusted"]["text"]
    assert "nas" not in shown and "192.0.2.77" not in shown
    # Kept as written for the owner, who reads it on the issue's page.
    [(_, detail)] = await events(engine, found)
    assert detail["text"] == "nas at 192.0.2.77 is full."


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
    async with engine.connect() as conn:
        rows = list(await conn.execute(sa.select(schema.mcp_audit).order_by(schema.mcp_audit.c.id)))
    assert [(r.tool, r.target, r.outcome, r.error_code) for r in rows] == [
        ("note_issue", f"issue:{found}", "ok", None),
        ("acknowledge_issue", f"issue:{found}", "ok", None),
        ("acknowledge_issue", "issue:999", "refused", "not_found"),
        ("note_issue", None, "invalid", "invalid"),
        ("acknowledge_issue", None, "refused", "scope"),
    ]
    assert all(r.result_bytes > 0 for r in rows)
