"""`act_on_issue`, under `owner`: the owner's own app settles, mutes, pins and ignores an issue, and
gives a reason, as the web app's routes do, through the same store functions, with the web's own
refusals. No other grant is shown it or may call it."""

from typing import Any

import sqlalchemy as sa
from fastapi import FastAPI
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncEngine
from test_note_ack import token_for

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.mcp.present import ACT_BYTES, ERROR_BYTES, size_of
from panoptes.oauth.clients import IOS_CLIENT
from panoptes.store import actions
from panoptes.store.grants import create_oauth_grant
from panoptes.store.views import MUTED_FOREVER
from seed import MIN, Seed


async def owner_token(engine: AsyncEngine, clock: Clock) -> str:
    async with engine.begin() as conn:
        issued = await create_oauth_grant(
            conn,
            client_id=IOS_CLIENT,
            name="Panoptes for iOS",
            scopes=frozenset({Scope.READ, Scope.LOGS, Scope.ACT, Scope.OWNER}),
            privacy="standard",
            audience="lan",
            now_ms=clock.now_ms,
        )
    return issued.access_token


async def call(app: FastAPI, token: str, **arguments: Any) -> CallToolResult:
    async with connect(app, token) as client:
        try:
            return await client.call_tool("act_on_issue", arguments)
        except MCPError as error:
            refused = error
    raise refused


def parts(result: CallToolResult) -> tuple[dict[str, Any], str]:
    assert result.structured_content is not None
    (text,) = result.content
    assert isinstance(text, TextContent)
    assert size_of(result.structured_content, text.text) <= (
        ERROR_BYTES if result.is_error else ACT_BYTES
    )
    return result.structured_content, text.text


async def acted(app: FastAPI, token: str, **arguments: Any) -> dict[str, Any]:
    result = await call(app, token, **arguments)
    assert not result.is_error, result
    return parts(result)[0]


async def refused(app: FastAPI, token: str, **arguments: Any) -> dict[str, Any]:
    result = await call(app, token, **arguments)
    assert result.is_error, result
    return parts(result)[0]


async def an_issue(engine: AsyncEngine, clock: Clock, **values: Any) -> int:
    seed = Seed(engine, clock.now_ms)
    source = await seed.source("nas")
    return await seed.issue(source, await seed.stream(source, "app"), "ERROR a", **values)


async def row(engine: AsyncEngine, issue_id: int) -> Any:
    async with engine.connect() as conn:
        return (
            await conn.execute(sa.select(schema.issues).where(schema.issues.c.id == issue_id))
        ).one()


async def events(engine: AsyncEngine, issue_id: int) -> list[tuple[str, dict[str, Any]]]:
    e = schema.issue_events.c
    async with engine.connect() as conn:
        found = await conn.execute(
            sa.select(e.type, e.detail).where(e.issue_id == issue_id).order_by(e.id)
        )
        return [(t, d) for t, d in found]


async def test_only_an_owner_grant_is_shown_it(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    assistant = await token_for(engine, clock, Scope.LOGS, Scope.ACT)
    async with connect(mcp_app, assistant) as client:
        assert "act_on_issue" not in [t.name for t in (await client.list_tools()).tools]
    issue = await an_issue(engine, clock)
    assert (await refused(mcp_app, assistant, id=issue, action="resolve"))["code"] == "scope"
    assert (await row(engine, issue)).status == "untriaged"
    async with connect(mcp_app, await owner_token(engine, clock)) as client:
        assert "act_on_issue" in [t.name for t in (await client.list_tools()).tools]


async def test_resolve_and_reopen_say_when_the_issue_was_so_already(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    done = await acted(mcp_app, token, id=issue, action="resolve", reason="  fixed   the disk ")
    assert done == {"issue_id": issue, "action": "resolve"}
    assert (await row(engine, issue)).status == "resolved"
    assert (await acted(mcp_app, token, id=issue, action="resolve"))["again"] is True
    # Kept as the web keeps the owner's reason: spaces folded, the owner's own event.
    (kind, detail), *_ = await events(engine, issue)
    assert kind == "resolved" and detail["reason"] == "fixed the disk"
    assert detail["by"] == "owner"
    assert "again" not in await acted(mcp_app, token, id=issue, action="reopen")
    assert (await acted(mcp_app, token, id=issue, action="reopen"))["again"] is True


async def test_mute_for_a_while_or_until_unmuted(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    await acted(mcp_app, token, id=issue, action="mute", minutes=90)
    assert (await row(engine, issue)).muted_until_ms == clock.now_ms + 90 * MIN
    # `minutes` is needed, so that an app that leaves it out does not mute for ever by mistake.
    missing = await refused(mcp_app, token, id=issue, action="mute")
    assert missing["code"] == "invalid"
    await acted(mcp_app, token, id=issue, action="mute", minutes=None)
    assert (await row(engine, issue)).muted_until_ms == MUTED_FOREVER
    for minutes in (0, actions.MAX_MUTE_MINUTES + 1):
        out = await refused(mcp_app, token, id=issue, action="mute", minutes=minutes)
        assert out == {"code": "invalid", "detail": actions.MUTE_RANGE}
    await acted(mcp_app, token, id=issue, action="unmute")
    assert (await row(engine, issue)).muted_until_ms is None


async def test_pin_and_take_the_pin_off(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    for pin in ("ignore", "digest", "alert", None):
        await acted(mcp_app, token, id=issue, action="pin", pin=pin)
        assert (await row(engine, issue)).pin == pin
    assert (await refused(mcp_app, token, id=issue, action="pin"))["code"] == "invalid"


async def test_ignore_a_log_pattern_but_not_an_observation(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    done = await acted(mcp_app, token, id=issue, action="ignore", reason="noise")
    assert isinstance(done["rule_id"], int)
    assert (await row(engine, issue)).status == "resolved"
    seed = Seed(engine, clock.now_ms)
    observation = await seed.observation(await seed.source("db-1"), None, "disk")
    out = await refused(mcp_app, token, id=observation, action="ignore")
    assert out == {"code": "invalid", "detail": actions.NOT_A_LOG_PATTERN}


async def test_a_reason_given_after_the_act(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    out = await refused(mcp_app, token, id=issue, action="reason", reason="why")
    assert out == {"code": "invalid", "detail": actions.NO_ACTION_FOR_REASON}
    await acted(mcp_app, token, id=issue, action="resolve")
    await acted(mcp_app, token, id=issue, action="reason", reason="the disk was swapped")
    (_, detail), *_ = await events(engine, issue)
    assert detail["reason"] == "the disk was swapped"
    long = await refused(mcp_app, token, id=issue, action="reason", reason="x" * 301)
    assert long == {"code": "invalid", "detail": actions.REASON_TOO_LONG}
    assert (await refused(mcp_app, token, id=issue, action="reason"))["code"] == "invalid"


async def test_no_such_issue(mcp_app: FastAPI, engine: AsyncEngine, clock: Clock) -> None:
    token = await owner_token(engine, clock)
    for action in ("resolve", "reopen", "unmute", "ignore"):
        assert (await refused(mcp_app, token, id=999, action=action))["code"] == "not_found"


async def test_each_call_is_recorded_against_the_issue(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await owner_token(engine, clock)
    issue = await an_issue(engine, clock)
    await acted(mcp_app, token, id=issue, action="resolve")
    a = schema.mcp_audit.c
    async with engine.connect() as conn:
        recorded = (await conn.execute(sa.select(a.tool, a.target))).all()
    assert ("act_on_issue", f"issue:{issue}") in [tuple(r) for r in recorded]
