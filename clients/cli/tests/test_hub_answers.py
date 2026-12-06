"""What pan does with what a hub answers: another version, a field it does not know, text it must
not pass to a terminal. A stand-in server plays the hub, since the real one never sends these."""

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp.server import Server, ServerRequestContext
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
)
from starlette.applications import Starlette
from starlette.routing import Route

from pan import hub as pan_hub
from pan.hub import parsed
from pan.models import IssueList
from pan.profiles import FileVault
from panoptes.mcp.server import McpMount

from .conftest import URL, Pan

HOSTILE = (
    "\x1b[2J\x1b]8;;http://198.51.100.1/\x07click\x1b]8;;\x07\u202eevil\u202c\x9b31m\r\x07done"
)


def issue_list(**extra: Any) -> dict[str, Any]:
    line = {
        "id": 7,
        "host_id": 1,
        "kind": "log",
        "status": "open",
        "first_seen_ms": 1_800_000_000_000,
        "last_seen_ms": 1_800_000_000_000,
        "count": 2,
        "untrusted": {"title": HOSTILE, "host": "nas" + HOSTILE},
    }
    return {"issues": [line | extra], "omitted": 0} | extra


class StandIn:
    def __init__(self, version: str, structured: Mapping[str, Any], name: str = "panoptes"):
        self.calls: list[str] = []
        self.version = version
        self.structured = structured
        self.name = name

    async def list_tools(
        self, _ctx: ServerRequestContext[Any, Any], _params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=[])

    async def call_tool(
        self, _ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams
    ) -> CallToolResult:
        self.calls.append(params.name)
        return CallToolResult(
            content=[TextContent(type="text", text="1 issue listed" + HOSTILE)],
            structured_content=dict(self.structured),
        )


@asynccontextmanager
async def standing_in(stand_in: StandIn) -> AsyncIterator[httpx2.ASGITransport]:
    server: Server[Any] = Server(
        stand_in.name,
        version=stand_in.version,
        on_list_tools=stand_in.list_tools,
        on_call_tool=stand_in.call_tool,
    )
    mount = McpMount(server)
    app = Starlette(routes=[Route("/mcp", mount.asgi, methods=["POST"])])
    async with mount.lifespan():
        yield httpx2.ASGITransport(app=app)


def pan_for(tmp_path: Path, transport: httpx2.AsyncBaseTransport) -> Pan:
    config = tmp_path / "pan"
    signed = Pan(config, transport, FileVault(config / "credentials"))
    signed.env.update({"PAN_TOKEN": "pno_" + "a" * 43, "PAN_URL": URL})
    return signed


@pytest.mark.parametrize(
    ("hub", "mine", "upgrade"),
    [("0.2.0", "0.1.0", "pan"), ("0.1.4", "0.2.0", "the hub"), ("1.1.0", "0.1.0", "pan")],
)
async def test_another_minor_version_is_refused_before_any_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: str, mine: str, upgrade: str
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: mine)
    stand_in = StandIn(hub, issue_list())
    async with standing_in(stand_in) as transport:
        ran = await pan_for(tmp_path, transport)("issues")
    assert ran.code == 1
    assert f"upgrade {upgrade}" in ran.err.lower()
    assert hub in ran.err and mine in ran.err
    assert stand_in.calls == []


async def test_a_patch_release_on_one_side_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    async with standing_in(StandIn("0.1.7", issue_list())) as transport:
        ran = await pan_for(tmp_path, transport)("issues")
    assert ran.code == 0, ran.err


async def test_a_server_that_is_not_a_panoptes_hub_is_refused(tmp_path: Path) -> None:
    stand_in = StandIn("0.1.0", issue_list(), name="someone-else")
    async with standing_in(stand_in) as transport:
        ran = await pan_for(tmp_path, transport)("issues")
    assert ran.code == 1
    assert "not a Panoptes hub" in ran.err
    assert stand_in.calls == []


async def test_a_field_a_newer_patch_release_adds_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    async with standing_in(StandIn("0.1.9", issue_list(added_later=True))) as transport:
        ran = await pan_for(tmp_path, transport)("issues")
    assert ran.code == 0, ran.err


def test_pan_reads_its_copy_of_the_contract_tolerantly_and_the_hub_does_not() -> None:
    from panoptes.mcp.models import IssueList as HubIssueList

    given = issue_list(added_later=True)
    assert parsed(IssueList, given).issues[0].id == 7
    with pytest.raises(ValueError, match="added_later"):
        HubIssueList.model_validate(given)


async def test_no_control_character_from_a_hub_reaches_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    async with standing_in(StandIn("0.1.0", issue_list())) as transport:
        table = await pan_for(tmp_path, transport)("issues")
        as_json = await pan_for(tmp_path, transport)("issues", "--json")
        called = await pan_for(tmp_path, transport)("call", "list_issues")
    for ran in (table, as_json, called):
        assert ran.code == 0, ran.err
        printed = ran.out + ran.err
        assert not [c for c in printed if c != "\n" and (ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0)]
        assert "\u202e" not in printed and "\u202c" not in printed
        assert "click" in printed and "done" in printed
    assert json.loads(as_json.out)["issues"][0]["untrusted"]["host"].startswith("nas")


async def test_an_answer_that_does_not_fit_the_contract_says_to_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    async with standing_in(StandIn("0.1.0", {"issues": "not a list"})) as transport:
        ran = await pan_for(tmp_path, transport)("issues")
    assert ran.code == 1
    assert "upgrade" in ran.err.lower()


async def test_an_unreachable_hub_exits_4(tmp_path: Path) -> None:
    class Unreachable(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("refused")

    ran = await pan_for(tmp_path, Unreachable())("status")
    assert ran.code == 4
    assert "reach" in ran.err


async def test_a_hub_that_fails_exits_4(tmp_path: Path) -> None:
    class Failing(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(502, text="bad gateway")

    assert (await pan_for(tmp_path, Failing())("status")).code == 4


async def test_a_hub_that_refuses_the_request_exits_1(tmp_path: Path) -> None:
    class Missing(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(403, json={"detail": "Cross-site request refused."})

    ran = await pan_for(tmp_path, Missing())("status")
    assert ran.code == 1
    assert "HTTP 403" in ran.err


def test_a_version_pan_cannot_read_is_refused() -> None:
    said = pan_hub.compatible("dev", "0.1.0")
    assert said is not None and "cannot tell" in said
    assert pan_hub.compatible("0.1.0rc2", "0.1.3") is None


async def test_assess_shows_the_previews_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    preview = {
        "issue_id": 9,
        "severity": "alert",
        "untrusted": {"origin": "model", "summary": "The disk is full.", "cause": "No rotation."},
    }
    async with standing_in(StandIn("0.1.0", preview)) as transport:
        ran = await pan_for(tmp_path, transport)("assess", "9")
    assert ran.code == 0, ran.err
    assert "The disk is full." in ran.out and "No rotation." in ran.out


async def test_a_long_log_line_is_shown_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    text = "2027-01-15T10:00:00Z ERROR " + "connection reset by peer; " * 30
    logs = {
        "stream_id": 1,
        "host_id": 1,
        "from_ms": 1_800_000_000_000,
        "to_ms": 1_800_000_000_000,
        "matched": 1,
        "lines": [
            {
                "pattern": "pattern-0000abcd",
                "count": 1,
                "first_ms": 1_800_000_000_000,
                "last_ms": 1_800_000_000_000,
                "became": "new",
                "untrusted": {"text": text},
            }
        ],
    }
    async with standing_in(StandIn("0.1.0", logs)) as transport:
        ran = await pan_for(tmp_path, transport)("logs", "1")
    assert ran.code == 0, ran.err
    assert text.strip() in ran.out


async def test_doctor_exits_1_when_a_check_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pan_hub, "pan_version", lambda: "0.1.0")
    doctor = {
        "ok": False,
        "failed": 1,
        "warned": 0,
        "checked_ms": 1_800_000_000_000,
        "checks": [{"status": "fail", "untrusted": {"name": "Docker", "summary": "Unreachable."}}],
    }
    async with standing_in(StandIn("0.1.0", doctor)) as transport:
        ran = await pan_for(tmp_path, transport)("doctor")
    assert ran.code == 1
    assert "Docker" in ran.out and "Unreachable." in ran.out
