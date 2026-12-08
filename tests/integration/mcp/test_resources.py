"""The resources and the prompt, through the SDK's own client: what each grant is offered, what a
read gives within its budget, what Strict withholds even when asked directly, and what is
recorded."""

import json
import re
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import TextResourceContents
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock
from fakes.mcp_client import connect
from panoptes.api.app import create_app
from panoptes.auth.grants import Privacy, Scope
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.mcp import registry
from panoptes.mcp.models import Facts, IssueList, Prompt, Refusal, Result
from panoptes.mcp.present import ERROR_BYTES, PROMPT_BYTES, RESOURCE_BYTES
from panoptes.mcp.registry import PromptSpec, ResourceSpec, ToolCall
from panoptes.mcp.resources import PROMPT, what_needs_attention
from panoptes.mcp.server import INSTRUCTIONS
from panoptes.store.grants import create_token_grant
from panoptes.store.model import set_model_settings
from panoptes.store.secrets import put_secret
from seed import DAY, MIN, Seed

HOST = "zqhost"
STREAM = "zqstream"
ADDRESS = "192.0.2.77"
HELD = "zqheldsecret0123456789"
PROSE = "zqprose"
TEXT = f"{PROSE} on {HOST}/{STREAM} at {ADDRESS} said {HELD}"
NAMES = (HOST, STREAM, ADDRESS)
LEVELS = ["standard", "strict-grant", "strict-hub"]
URIS = ["panoptes://digest/latest", "panoptes://facts", "panoptes://rules"]


async def token_for(
    engine: AsyncEngine, clock: Clock, *scopes: Scope, privacy: Privacy = "standard"
) -> str:
    async with engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Laptop agent",
            scopes=frozenset({Scope.READ, *scopes}),
            privacy=privacy,
            audience="lan",
            expires_ms=clock.now_ms + 30 * DAY,
            now_ms=clock.now_ms,
        )
    return token


async def at_level(engine: AsyncEngine, clock: Clock, box: SecretBox, level: str) -> str:
    """A grant's token at `level`: a standard grant, a strict one, or a standard one on a strict
    hub."""
    if level == "strict-hub":
        async with engine.begin() as conn:
            await set_model_settings(conn, {"privacy": "strict"}, box=box)
    privacy: Privacy = "strict" if level == "strict-grant" else "standard"
    return await token_for(engine, clock, Scope.LOGS, Scope.ACT, privacy=privacy)


async def read(app: FastAPI, token: str, uri: str) -> dict[str, Any]:
    async with connect(app, token) as client:
        try:
            result = await client.read_resource(uri)
        except MCPError as error:
            refused = error
        else:
            (contents,) = result.contents
            assert isinstance(contents, TextResourceContents)
            assert contents.uri == uri and contents.mime_type == "application/json"
            assert len(contents.text.encode()) <= RESOURCE_BYTES
            body: dict[str, Any] = json.loads(contents.text)
            return body
    raise refused


async def refused(app: FastAPI, token: str, uri: str) -> MCPError:
    with pytest.raises(MCPError) as caught:
        await read(app, token, uri)
    assert len(caught.value.error.message.encode()) <= ERROR_BYTES
    return caught.value


async def prompt(app: FastAPI, token: str, name: str = "what-needs-attention") -> str:
    async with connect(app, token) as client:
        try:
            result = await client.get_prompt(name)
        except MCPError as error:
            failed = error
        else:
            (message,) = result.messages
            assert message.role == "user" and message.content.type == "text"
            return message.content.text
    raise failed


async def fact(seed: Seed, **values: Any) -> int:
    values.setdefault("origin", "owner")
    values.setdefault("counted_from_ms", values["created_ms"])
    return await seed.insert(schema.facts, **values)


async def records(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(schema.mcp_audit).order_by(schema.mcp_audit.c.id))
    return [(r.tool, r.target, r.outcome, r.error_code) for r in rows]


# --- what is offered ---------------------------------------------------------------------------


@pytest.mark.parametrize("level", LEVELS)
async def test_facts_and_rules_are_not_offered_and_not_given_under_strict(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, box: SecretBox, level: str
) -> None:
    token = await at_level(engine, clock, box, level)
    async with connect(mcp_app, token) as client:
        listed = sorted(str(resource.uri) for resource in (await client.list_resources()).resources)
        templates = [
            t.uri_template for t in (await client.list_resource_templates()).resource_templates
        ]
        prompts = [p.name for p in (await client.list_prompts()).prompts]
    assert templates == ["panoptes://digest/{date}"]
    assert prompts == ["what-needs-attention"]
    if level == "standard":
        assert listed == sorted(URIS)
        assert (await read(mcp_app, token, "panoptes://facts"))["facts"] == []
        assert (await read(mcp_app, token, "panoptes://rules"))["rules"] == []
        return
    assert listed == ["panoptes://digest/latest"]
    # Answered exactly as a resource that does not exist, so that Strict tells nothing of them.
    unknown = (await refused(mcp_app, token, "panoptes://nothing")).error
    for uri in ("panoptes://facts", "panoptes://rules"):
        assert (await refused(mcp_app, token, uri)).error == unknown
    assert unknown.data == {"code": "not_found"}
    assert await records(engine) == [
        ("resources/read", None, "refused", "not_found"),
        ("resources/read", "facts", "refused", "not_found"),
        ("resources/read", "rules", "refused", "not_found"),
    ]


async def test_an_unknown_resource_or_prompt_is_refused_and_recorded_without_its_name(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    token = await token_for(engine, clock)
    for uri in (f"panoptes://{HOST}", "panoptes://digest/someday", "panoptes://facts/"):
        error = await refused(mcp_app, token, uri)
        assert error.error.message.startswith("There is no such resource.")
    async with connect(mcp_app, token) as client:
        with pytest.raises(MCPError) as caught:
            await client.get_prompt(HOST)
        assert caught.value.error.message == "There is no such prompt."
        with pytest.raises(MCPError) as caught:
            await client.get_prompt("what-needs-attention", {"host": HOST})
        assert caught.value.error.message == "The prompt what-needs-attention takes no arguments."
    assert await records(engine) == [
        ("resources/read", None, "refused", "not_found"),
        ("resources/read", None, "refused", "not_found"),
        ("resources/read", None, "refused", "not_found"),
        ("prompts/get", None, "refused", "not_found"),
        ("prompts/get", "what-needs-attention", "invalid", "invalid"),
    ]


# --- what is given -----------------------------------------------------------------------------


async def test_a_digest_by_latest_and_by_its_date_within_the_budget(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    token = await token_for(engine, clock)
    await refused(mcp_app, token, "panoptes://digest/latest")
    items = [
        {
            "issue_id": n,
            "title": "lorem ipsum " * 200,
            "source": "nas",
            "category": "new",
            "count": 1,
        }
        for n in range(1, 60)
    ]
    digest = await seed.insert(
        schema.digests,
        period_start_ms=clock.now_ms - DAY,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="list",
        items=items,
        counts={},
    )
    latest = await read(mcp_app, token, "panoptes://digest/latest")
    assert latest["id"] == digest and latest["omitted"] > 0
    assert latest["omitted"] + len(latest["items"]) == 59
    # 2027-01-15 in UTC, the digest's default time zone.
    assert (await read(mcp_app, token, "panoptes://digest/2027-01-15"))["id"] == digest
    error = await refused(mcp_app, token, "panoptes://digest/2027-01-14")
    assert error.error.message == "There is no digest 2027-01-14."
    assert await records(engine) == [
        ("resources/read", "digest:latest", "refused", "not_found"),
        ("resources/read", "digest:latest", "ok", None),
        ("resources/read", "digest:2027-01-15", "ok", None),
        ("resources/read", "digest:2027-01-14", "refused", "not_found"),
    ]


async def test_facts_and_rules_as_the_owner_keeps_them_cut_within_the_budget(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    await fact(seed, text="Backups run at two.", created_ms=clock.now_ms, origin="owner")
    await fact(
        seed,
        source_id=nas,
        stream_id=app,
        text="It restarts nightly.",
        created_ms=clock.now_ms,
        origin="suggestion",
        last_used_ms=clock.now_ms - MIN,
    )
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=app,
        value="^GET /health",
        note="health checks",
        created_ms=clock.now_ms,
    )
    await seed.insert(schema.ignore_rules, kind="stream", stream_id=app, value="app", created_ms=0)
    token = await token_for(engine, clock)
    facts = await read(mcp_app, token, "panoptes://facts")
    hub, stream = facts["facts"][:2]
    assert hub == {
        "id": hub["id"],
        "scope": "hub",
        "origin": "owner",
        "created_ms": clock.now_ms,
        "untrusted": {"origin": "owner", "text": "Backups run at two."},
    }
    assert stream["scope"] == "stream" and stream["origin"] == "suggestion"
    assert stream["untrusted"] == {
        "origin": "model",
        "text": "It restarts nightly.",
        "host": "nas",
        "stream": "app",
    }
    assert stream["host_id"] == nas and stream["stream_id"] == app
    for n in range(98):
        await fact(seed, source_id=nas, text=f"{n} " + "x" * 290, created_ms=clock.now_ms)
    facts = await read(mcp_app, token, "panoptes://facts")
    assert facts["facts"][0]["untrusted"]["text"] == "Backups run at two."
    assert facts["omitted"] > 0 and len(facts["facts"]) + facts["omitted"] == 100
    rules = await read(mcp_app, token, "panoptes://rules")
    assert [(r["kind"], r["stream_id"], r["untrusted"]) for r in rules["rules"]] == [
        ("regex", app, {"value": "^GET /health", "note": "health checks", "stream": "app"}),
        ("stream", app, {"value": "app", "stream": "app"}),
    ]


async def test_the_prompt_is_short_and_starts_with_overview(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock
) -> None:
    text = await prompt(mcp_app, await token_for(engine, clock))
    assert text == PROMPT
    assert "overview" in text and len(text.encode()) <= PROMPT_BYTES
    assert await records(engine) == [("prompts/get", "what-needs-attention", "ok", None)]


# --- the same forcing as tools -----------------------------------------------------------------


async def _logs_only(_call: ToolCall) -> Result:
    return Facts(facts=[])


async def _wrong_model(_call: ToolCall) -> Result:
    return IssueList(issues=[])


async def _refusing(_call: ToolCall) -> Result:
    return Refusal(code="busy", detail="Not now.")


def stand_ins() -> tuple[tuple[ResourceSpec, ...], tuple[PromptSpec, ...]]:
    def spec(name: str, handler: Any, scope: frozenset[Scope]) -> ResourceSpec:
        return ResourceSpec(
            name=name,
            scope=scope,
            description="A stand-in.",
            pattern=re.compile(re.escape(f"test://{name}")),
            uri=f"test://{name}",
            results=(Facts,),
            budget=RESOURCE_BYTES,
            handler=handler,
            target=lambda _groups: name,
        )

    read_only = frozenset({Scope.READ})
    resources = (
        spec("logs-only", _logs_only, frozenset({Scope.READ, Scope.LOGS})),
        spec("wrong", _wrong_model, read_only),
        spec("refusing", _refusing, read_only),
    )
    prompts = (
        PromptSpec(
            name="logs-prompt",
            scope=frozenset({Scope.READ, Scope.LOGS}),
            description="A stand-in.",
            results=(Prompt,),
            budget=PROMPT_BYTES,
            handler=what_needs_attention,
        ),
    )
    return resources, prompts


async def test_a_resource_or_prompt_outside_the_grant_or_the_contract_is_refused(
    settings: Settings,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources, prompts = stand_ins()
    monkeypatch.setattr(registry, "RESOURCES", resources)
    monkeypatch.setattr(registry, "PROMPTS", prompts)
    app = create_app(settings, engine, box=box, clock=clock)
    token = await token_for(engine, clock)
    async with app.state.mcp.lifespan():
        async with connect(app, token) as client:
            listed = [str(r.uri) for r in (await client.list_resources()).resources]
            assert listed == ["test://wrong", "test://refusing"]
            assert (await client.list_prompts()).prompts == []
            with pytest.raises(MCPError) as caught:
                await client.get_prompt("logs-prompt")
            assert caught.value.error.message == (
                "This grant does not allow logs-prompt. The owner can make one that does."
            )
        error = await refused(app, token, "test://logs-only")
        assert error.error.message.startswith("This grant does not allow logs-only.")
        error = await refused(app, token, "test://wrong")
        assert error.error.message == "The hub could not answer. The owner can find why in its log."
        error = await refused(app, token, "test://refusing")
        assert error.error.message == "Not now."
    assert await records(engine) == [
        ("prompts/get", "logs-prompt", "refused", "scope"),
        ("resources/read", "logs-only", "refused", "scope"),
        ("resources/read", "wrong", "failed", None),
        ("resources/read", "refusing", "refused", "busy"),
    ]


def test_a_resource_or_prompt_must_answer_with_the_contract() -> None:
    with pytest.raises(ValueError, match="not a result of the contract"):
        ResourceSpec(
            name="bad",
            scope=frozenset({Scope.READ}),
            description="",
            pattern=re.compile("x"),
            uri="x",
            results=(Refusal,),
            budget=1,
            handler=_logs_only,
        )
    with pytest.raises(ValueError, match="does not match its own URI"):
        ResourceSpec(
            name="bad",
            scope=frozenset({Scope.READ}),
            description="",
            pattern=re.compile("y"),
            uri="x",
            results=(Facts,),
            budget=1,
            handler=_logs_only,
        )
    with pytest.raises(ValueError, match="a URI or a template"):
        ResourceSpec(
            name="bad",
            scope=frozenset({Scope.READ}),
            description="",
            pattern=re.compile("x"),
            uri="x",
            template="x",
            results=(Facts,),
            budget=1,
            handler=_logs_only,
        )
    with pytest.raises(ValueError, match="no budget"):
        PromptSpec(
            name="bad",
            scope=frozenset({Scope.READ}),
            description="",
            results=(Facts,),
            budget=0,
            handler=_logs_only,
        )


# --- what is hidden ----------------------------------------------------------------------------


async def seed_sentinels(engine: AsyncEngine, box: SecretBox, clock: Clock) -> None:
    seed = Seed(engine, clock.now_ms)
    async with engine.begin() as conn:
        await put_secret(conn, box, "channel:1", HELD, clock.now_ms)
    host = await seed.source(HOST, last_error=TEXT)
    stream = await seed.stream(host, STREAM, last_error=TEXT)
    issue = await seed.issue(host, stream, TEXT, topic=TEXT, status="new")
    await fact(seed, text=TEXT, created_ms=clock.now_ms)
    await fact(seed, source_id=host, text=TEXT, created_ms=clock.now_ms)
    await fact(seed, source_id=host, stream_id=stream, text=TEXT, created_ms=clock.now_ms)
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=stream,
        value=TEXT,
        note=TEXT,
        problem=TEXT,
        created_ms=clock.now_ms,
    )
    item = {
        "issue_id": issue,
        "title": TEXT,
        "source": HOST,
        "stream": STREAM,
        "category": "new",
        "count": 1,
        "summary": TEXT,
    }
    await seed.insert(
        schema.digests,
        period_start_ms=clock.now_ms - DAY,
        period_end_ms=clock.now_ms,
        created_ms=clock.now_ms,
        kind="summary",
        reason=TEXT,
        summary={"broke": TEXT, "still_broken": TEXT, "can_wait": TEXT},
        items=[item],
        counts={},
    )


def outside_untrusted(value: Any) -> str:
    def without(item: Any) -> Any:
        if isinstance(item, dict):
            return {k: without(v) for k, v in item.items() if k != "untrusted"}
        if isinstance(item, list):
            return [without(v) for v in item]
        return item

    return json.dumps(without(value))


@pytest.mark.parametrize(
    "uri", ["panoptes://digest/latest", "panoptes://digest/2027-01-15", *URIS[1:], "prompt"]
)
@pytest.mark.parametrize("level", LEVELS)
async def test_no_sentinel_leaves_untrusted_and_strict_hides_every_name(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, uri: str, level: str
) -> None:
    await seed_sentinels(engine, box, clock)
    token = await at_level(engine, clock, box, level)
    if uri == "prompt":
        text = await prompt(mcp_app, token)
        for sentinel in (*NAMES, PROSE, HELD):
            assert sentinel not in text
        return
    if level != "standard" and uri in URIS[1:]:
        await refused(mcp_app, token, uri)
        return
    body = await read(mcp_app, token, uri)
    whole = json.dumps(body)
    assert "untrusted" in whole
    assert HELD not in whole
    for sentinel in (*NAMES, PROSE):
        assert sentinel not in outside_untrusted(body)
    assert PROSE in whole
    if level != "standard":
        for name in NAMES:
            assert name not in whole


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_read_the_sdk_refuses_before_the_server_is_recorded(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, mode: str
) -> None:
    token = await token_for(engine, clock)
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if mode == "legacy":
        headers["mcp-protocol-version"] = "2025-11-25"
    calls = [("resources/read", {"uri": ["panoptes://facts"]}), ("prompts/get", {"name": 7})]
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as http:
        for method, params in calls:
            body = {"jsonrpc": "2.0", "id": 3, "method": method, "params": params}
            r = await http.post("/mcp", json=body, headers=headers)
            assert "error" in r.json()
    assert await records(engine) == [
        ("resources/read", None, "invalid", None),
        ("prompts/get", None, "invalid", None),
    ]


# --- what the server answers -------------------------------------------------------------------

EXPECTED_METHODS = {
    "ping",
    "server/discover",
    "tools/list",
    "tools/call",
    "resources/list",
    "resources/templates/list",
    "resources/read",
    "prompts/list",
    "prompts/get",
}


def test_the_server_answers_only_these_methods(mcp_app: FastAPI) -> None:
    assert set(mcp_app.state.mcp._server._request_handlers) == EXPECTED_METHODS


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_server_says_what_it_is_and_offers_nothing_more(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, mode: Any
) -> None:
    token = await token_for(engine, clock, Scope.LOGS, Scope.ACT)
    async with connect(mcp_app, token, mode=mode) as client:
        assert client.instructions == INSTRUCTIONS
        capabilities = client.server_capabilities
    assert len(INSTRUCTIONS) <= 400
    assert capabilities.completions is None and capabilities.logging is None
    assert capabilities.resources is not None and not capabilities.resources.subscribe
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if mode == "legacy":
        headers["mcp-protocol-version"] = "2025-11-25"
    unanswered = [
        ("resources/subscribe", {"uri": "panoptes://facts"}),
        ("resources/unsubscribe", {"uri": "panoptes://facts"}),
        ("subscriptions/listen", {}),
        (
            "completion/complete",
            {
                "ref": {"type": "ref/resource", "uri": "panoptes://digest/{date}"},
                "argument": {"name": "date", "value": "2"},
            },
        ),
        ("logging/setLevel", {"level": "debug"}),
    ]
    async with AsyncClient(transport=ASGITransport(app=mcp_app), base_url="http://test") as http:
        for method, params in unanswered:
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            r = await http.post("/mcp", json=body, headers=headers)
            assert r.json()["error"]["code"] == -32601, method


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_tool_list_on_the_wire_stays_under_six_kib(
    mcp_app: FastAPI, engine: AsyncEngine, clock: Clock, mode: Any
) -> None:
    token = await token_for(engine, clock, Scope.LOGS, Scope.ACT)
    seen: list[tuple[bytes, bytes]] = []

    async def hook(response: httpx2.Response) -> None:
        await response.aread()
        seen.append((response.request.content, response.content))

    transport = httpx2.ASGITransport(app=mcp_app)
    async with httpx2.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
        event_hooks={"response": [hook]},
    ) as http:
        stream = streamable_http_client("http://test/mcp", http_client=http)
        async with Client(stream, mode=mode, cache=None) as client:
            await client.list_tools()
    (listed,) = [got for sent, got in seen if json.loads(sent).get("method") == "tools/list"]
    result = json.loads(listed)["result"]
    # Every tool an assistant may hold; the owner's are listed only to the owner's own app.
    assert len(result["tools"]) == len([t for t in registry.tools() if Scope.OWNER not in t.scope])
    compact = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(compact) <= 6 * 1024


async def test_the_prompt_is_not_mangled_by_names_that_are_its_words(
    settings: Settings, engine: AsyncEngine, box: SecretBox, clock: Clock
) -> None:
    seed = Seed(engine, clock.now_ms)
    host = await seed.source("logs")
    await seed.stream(host, "overview")
    await seed.stream(host, "get")
    app = create_app(settings, engine, box=box, clock=clock)
    async with app.state.mcp.lifespan():
        text = await prompt(app, await token_for(engine, clock, privacy="strict"))
    assert text == PROMPT
    assert "propose" not in text


def test_a_prompt_answers_with_a_result_that_has_its_words() -> None:
    with pytest.raises(ValueError, match="no text"):
        PromptSpec(
            name="bad",
            scope=frozenset({Scope.READ}),
            description="",
            results=(Facts,),
            budget=PROMPT_BYTES,
            handler=_logs_only,
        )


def test_the_summaries_say_what_was_left_out_only_when_something_was() -> None:
    assert Facts(facts=[]).summary() == "The owner has written no facts."
    line = {"id": 1, "scope": "hub", "origin": "owner", "created_ms": 0}
    one = Facts.model_validate({"facts": [{**line, "untrusted": {"text": "x"}}]})
    assert one.summary() == "1 fact the owner keeps for the model."
    assert one.model_copy(update={"omitted": 2}).summary() == (
        "3 facts the owner keeps for the model; 2 left out."
    )
