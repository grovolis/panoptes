"""What an MCP session with the hub costs on the wire, measured over the made-up hub.

Starts the hub of `tests/scene.py` with its MCP server and nothing else (no web app, no watcher,
nothing read but the made-up hosts' logs), and runs a fixed session through the official SDK's
client over the app itself: the two handshakes, the tool list for each set of scopes, and then
overview, list_issues, a get of an issue, a story and a digest, read_logs, the streams listed,
the figures of the last week, the resources and the prompt. It reports the bytes of every
JSON-RPC body each way, per message and for the session.
The hub's clock is fixed, so every run gives the same figures.

Headers are left out: they depend on the client and the proxy, not on Panoptes. A model's tokens
are not counted, since no tokeniser is installed here; `docs/mcp.md` estimates them.

A tool's result is also given as its budget counts it (`present.size_of`: the structured result
and the summary, both as compact JSON). A resource or the prompt is given as sent: the server
counts a summary of its own against their budget, which it does not send, so that is a little
larger.

`--self-test` runs the session on two fresh hubs and checks that the figures agree, that the
session is the fixed one, that each result is within its budget and that the tool list is within
6 KiB for every set of scopes.
"""

import argparse
import asyncio
import json
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.client import Client
from mcp.client.client import ConnectMode
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextResourceContents

from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.digest.content import digest_input
from panoptes.mcp import registry
from panoptes.mcp.present import PROMPT_BYTES, RESOURCE_BYTES, size_of
from panoptes.store.digests import insert_digest
from panoptes.store.grants import create_token_grant
from scene_hub import NOW, NOW_MS, hub

BASE = "http://hub.example.test"
DAY_MS = 24 * 3600 * 1000
# 08:00 that morning in London, which keeps UTC in December, when the scene's hub made its digest.
DIGEST_MS = int(NOW.replace(hour=8, minute=0, second=0, microsecond=0).timestamp() * 1000)
TOOL_LIST_BYTES = 6 * 1024
RESOURCES = ("panoptes://digest/latest", "panoptes://facts", "panoptes://rules")
PROMPT = "what-needs-attention"
# The session, as `--self-test` holds it: a change to it is a change to the figures documented.
SESSION = (
    "server/discover",
    "tools/list",
    "tools/call overview",
    "tools/call list_issues",
    "tools/call get issue",
    "tools/call get story",
    "tools/call get digest",
    "tools/call read_logs",
    "tools/call list streams",
    "tools/call stats",
    "resources/list",
    "resources/templates/list",
    *(f"resources/read {uri}" for uri in RESOURCES),
    "prompts/list",
    f"prompts/get {PROMPT}",
)
SCOPE_SETS: tuple[tuple[Scope, ...], ...] = (
    (Scope.READ,),
    (Scope.READ, Scope.LOGS),
    (Scope.READ, Scope.ACT),
    (Scope.READ, Scope.LOGS, Scope.ACT),
)


@dataclass(frozen=True)
class Message:
    """One request and its answer, in bytes of JSON-RPC body: a notification is answered with
    none."""

    label: str
    sent: int
    received: int


@dataclass
class Measured:
    handshakes: dict[str, list[Message]] = field(default_factory=dict)
    tool_lists: dict[str, Message] = field(default_factory=dict)
    session: list[Message] = field(default_factory=list)
    # The tool list and each tool's result as its budget counts it, against that budget.
    budgets: list[tuple[str, int, int]] = field(default_factory=list)
    # Each resource's text and the prompt's message as sent, against their budget.
    sent_as: list[tuple[str, int, int]] = field(default_factory=list)
    # Of each tool's result, the text summary alone: all that a client forwarding only the text
    # content would give its model.
    summaries: list[tuple[str, int]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        def rows(messages: Sequence[Message]) -> list[dict[str, Any]]:
            return [vars(m) for m in messages]

        return {
            "handshakes": {name: rows(m) for name, m in self.handshakes.items()},
            "tool_lists": {name: vars(m) for name, m in self.tool_lists.items()},
            "session": rows(self.session),
            "session_total": total(self.session),
            "budgets": [list(b) for b in self.budgets],
            "sent_as": [list(s) for s in self.sent_as],
            "summaries": [list(s) for s in self.summaries],
        }


def total(messages: Sequence[Message]) -> dict[str, int]:
    sent = sum(m.sent for m in messages)
    received = sum(m.received for m in messages)
    return {"sent": sent, "received": received, "both": sent + received}


class Recording(httpx2.ASGITransport):
    """The app's transport, noting every body that passes, labelled by what it asked."""

    def __init__(self, app: FastAPI) -> None:
        super().__init__(app=app)
        self.messages: list[Message] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        sent = await request.aread()
        # Noted in the order sent, which a notification's answer may overtake.
        at = len(self.messages)
        self.messages.append(Message(label(sent), len(sent), 0))
        response = await super().handle_async_request(request)
        received = await response.aread()
        self.messages[at] = Message(self.messages[at].label, len(sent), len(received))
        return httpx2.Response(
            response.status_code, headers=response.headers, content=received, request=request
        )


def label(body: bytes) -> str:
    message = json.loads(body)
    method = str(message.get("method", "?"))
    params = message.get("params") or {}
    if method == "tools/call":
        return f"tools/call {label_of(str(params.get('name')), params.get('arguments') or {})}"
    if method == "resources/read":
        return f"resources/read {params.get('uri')}"
    if method == "prompts/get":
        return f"prompts/get {params.get('name')}"
    return method


def label_of(tool: str, arguments: dict[str, Any]) -> str:
    """A tool's name, and for `get` and `list` what it got, which is what sets the size."""
    return f"{tool} {arguments['kind']}" if "kind" in arguments else tool


@asynccontextmanager
async def connected(
    app: FastAPI, token: str, mode: ConnectMode = "auto"
) -> AsyncIterator[tuple[Client, Recording]]:
    transport = Recording(app)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(transport=transport, base_url=BASE, headers=headers) as http:
        stream = streamable_http_client(f"{BASE}/mcp", http_client=http)
        async with Client(stream, mode=mode, cache=None) as client:
            yield client, transport


async def token_for(app: FastAPI, scopes: Sequence[Scope]) -> str:
    async with app.state.engine.begin() as conn:
        _, token = await create_token_grant(
            conn,
            name="Cost measurement",
            scopes=frozenset(scopes),
            privacy="standard",
            audience="lan",
            expires_ms=NOW_MS + 30 * DAY_MS,
            now_ms=NOW_MS,
        )
    return token


def compact(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def summary_of(result: CallToolResult) -> str:
    return "".join(c.text for c in result.content if c.type == "text")


def counted(result: CallToolResult) -> int:
    """A result as its budget counts it, as the server and its record count it."""
    return size_of(result.structured_content or {}, summary_of(result))


async def first_story(app: FastAPI) -> int:
    async with app.state.engine.connect() as conn:
        story = await conn.scalar(sa.select(sa.func.min(schema.stories.c.id)))
    if story is None:
        raise SystemExit("The made-up hub has no story to get.")
    return int(story)


async def morning_digest(app: FastAPI) -> None:
    """The digest the scene's hub made at 08:00, as a list: the scene has none, and a summary
    would need the model."""
    async with app.state.engine.begin() as conn:
        content = await digest_input(conn, DIGEST_MS - DAY_MS, DIGEST_MS)
        await insert_digest(
            conn,
            period=(content.start_ms, content.end_ms),
            created_ms=DIGEST_MS,
            kind="list",
            reason=None,
            summary=None,
            items=[item.to_json() for item in content.items],
            counts=content.counts,
            muted=content.muted,
            ignored=content.ignored,
        )


async def measure(data: Path) -> Measured:
    app, _ = await hub(data, scene=True, web=False)
    try:
        await morning_digest(app)
        async with app.state.mcp.lifespan():
            return await converse(app)
    finally:
        await app.state.engine.dispose()


async def converse(app: FastAPI) -> Measured:
    measured = Measured()
    every = await token_for(app, SCOPE_SETS[-1])
    for mode in ("auto", "legacy"):
        async with connected(app, every, mode) as (client, seen):
            # A call after it, so that the handshake's last notification has gone too.
            await client.list_tools()
            measured.handshakes[mode] = [m for m in seen.messages if m.label != "tools/list"]
    for scopes in SCOPE_SETS:
        async with connected(app, await token_for(app, scopes)) as (client, seen):
            listed = await client.list_tools()
            (message,) = (m for m in seen.messages if m.label == "tools/list")
            name = "+".join(scopes)
            measured.tool_lists[name] = message
            tools = [
                t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in listed.tools
            ]
            measured.budgets.append((f"tool list for {name}", compact(tools), TOOL_LIST_BYTES))

    # One conversation as an assistant might hold it: what is wrong, then the detail.
    budgets = {spec.name: spec.budget for spec in registry.tools()}
    missing = {"overview", "list_issues", "get", "read_logs", "list", "stats"} - budgets.keys()
    if missing:
        raise SystemExit(f"The hub has no tool {', '.join(sorted(missing))}.")
    async with connected(app, every) as (client, seen):

        async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            result = await client.call_tool(name, arguments)
            if result.is_error or result.structured_content is None:
                raise SystemExit(f"{name} was refused: {result.content}")
            said = label_of(name, arguments)
            measured.budgets.append((said, counted(result), budgets[name]))
            measured.summaries.append((said, len(summary_of(result).encode())))
            structured: dict[str, Any] = result.structured_content
            return structured

        await client.list_tools()
        overview = await call("overview", {})
        await call("list_issues", {})
        # The first thing the overview says needs the owner, and the stream it is on.
        need = next((line for line in overview["top"] if "issue_id" in line), None)
        if need is None:
            raise SystemExit("The made-up hub's overview names no issue to get.")
        await call("get", {"kind": "issue", "id": need["issue_id"]})
        await call("get", {"kind": "story", "id": await first_story(app)})
        await call("get", {"kind": "digest", "id": "latest"})
        await call("read_logs", {"stream": need["stream_id"]})
        await call("list", {"kind": "streams"})
        await call("stats", {})
        await client.list_resources()
        await client.list_resource_templates()
        for uri in RESOURCES:
            read = await client.read_resource(uri)
            text = "".join(c.text for c in read.contents if isinstance(c, TextResourceContents))
            measured.sent_as.append((uri, len(text.encode()), RESOURCE_BYTES))
        await client.list_prompts()
        prompt = await client.get_prompt(PROMPT)
        said = "".join(m.content.text for m in prompt.messages if m.content.type == "text")
        measured.sent_as.append((PROMPT, len(said.encode()), PROMPT_BYTES))
        measured.session = list(seen.messages)
    return measured


def report(measured: Measured) -> str:
    lines = ["| Message | Sent | Received |", "| --- | ---: | ---: |"]

    def row(name: str, message: Message) -> None:
        lines.append(f"| {name} | {message.sent:,} | {message.received:,} |")

    for mode, messages in measured.handshakes.items():
        for message in messages:
            row(f"handshake ({mode}): {message.label}", message)
    for scopes, message in measured.tool_lists.items():
        row(f"tools/list for {scopes}", message)
    lines += ["", "| Session message | Sent | Received |", "| --- | ---: | ---: |"]
    for message in measured.session:
        row(message.label, message)
    sums = total(measured.session)
    lines.append(f"| **Session** | **{sums['sent']:,}** | **{sums['received']:,}** |")
    lines += ["", "| Result, as its budget counts it | Bytes | Budget |", "| --- | ---: | ---: |"]
    lines += [f"| {name} | {size:,} | {budget:,} |" for name, size, budget in measured.budgets]
    lines += ["", "| Resource or prompt, as sent | Bytes | Budget |", "| --- | ---: | ---: |"]
    lines += [f"| {name} | {size:,} | {budget:,} |" for name, size, budget in measured.sent_as]
    lines += ["", "| Tool result's summary alone | Bytes |", "| --- | ---: |"]
    lines += [f"| {name} | {size:,} |" for name, size in measured.summaries]
    return "\n".join(lines)


async def run(*, as_json: bool) -> None:
    with tempfile.TemporaryDirectory() as data:
        measured = await measure(Path(data))
    print(json.dumps(measured.as_json(), indent=2) if as_json else report(measured))


async def self_test() -> None:
    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
        first, second = await measure(Path(one)), await measure(Path(two))
    problems = []
    if first.as_json() != second.as_json():
        problems.append("two runs gave different figures")
    labels = tuple(message.label for message in first.session)
    if labels != SESSION:
        problems.append(f"the session asked {labels}, not the fixed session")
    for name, size, budget in [*first.budgets, *first.sent_as]:
        if size > budget:
            problems.append(f"{name} came to {size} bytes, over its {budget}")
    if problems:
        raise SystemExit("Self-test failed: " + "; ".join(problems) + ".")
    print(f"Self-test passed: {len(first.session)} messages, the same twice, within budget.")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--json", action="store_true", help="print the figures as JSON")
    parser.add_argument("--self-test", action="store_true", help="check the measurement")
    args = parser.parse_args(argv)
    asyncio.run(self_test() if args.self_test else run(as_json=args.json))


if __name__ == "__main__":
    main()
