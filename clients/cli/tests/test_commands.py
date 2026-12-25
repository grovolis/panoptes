"""pan's commands: one for each of the hub's tools and resources, each printed as a table or as
the structured result, with an exit code a script can act on."""

import json

import pytest
import sqlalchemy as sa

from pan.commands import TABLE
from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.db.schema import mcp_audit
from panoptes.mcp import registry
from panoptes.store import watches

from .conftest import Hub, Pan

EVERY = (Scope.READ, Scope.LOGS, Scope.ACT)


async def last_call(hub: Hub) -> tuple[str, str | None]:
    async with hub.engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(mcp_audit.c.tool, mcp_audit.c.target).order_by(mcp_audit.c.id.desc())
            )
        ).first()
    assert row is not None
    return row.tool, row.target


def test_every_tool_and_resource_of_the_hub_has_its_command() -> None:
    targets = {target for command in TABLE for target in command.targets}
    tools = {spec.name for spec in registry.tools()}
    resources = {spec.uri or spec.template for spec in registry.resources()}
    assert tools | resources <= targets
    # And nothing else, but the listing and the call of any tool by name.
    assert targets - tools - resources == {"tools/list", "tools/call"}


def test_each_command_has_its_own_name() -> None:
    names = [command.name for command in TABLE]
    assert len(names) == len(set(names))
    assert set(names) == {
        "status",
        "issues",
        "show",
        "list",
        "stats",
        "logs",
        "doctor",
        "note",
        "ack",
        "run",
        "assess",
        "propose",
        "digest",
        "facts",
        "rules",
        "tools",
        "call",
    }


@pytest.mark.parametrize(
    ("argv", "tool", "target"),
    [
        (["status"], "overview", None),
        (["issues", "--severity", "alert"], "list_issues", None),
        (
            ["issues", "--min-severity", "digest", "--sort", "count", "--grep", "disk"],
            "list_issues",
            None,
        ),
        (["issues", "--story", "7", "--topic", "Disk"], "list_issues", "story:7"),
        (["list", "streams", "--host", "{host}"], "list", "streams+host:{host}"),
        (["list", "stories", "--limit", "5"], "list", "stories"),
        (["list", "events", "--issue", "{issue}"], "list", "events+issue:{issue}"),
        (["list", "events", "--at", "2h", "--host", "{host}"], "list", "events+host:{host}"),
        (["list", "watches"], "list", "watches"),
        (["stats", "--days", "3"], "stats", None),
        (["show", "issue", "{issue}"], "get", "issue:{issue}"),
        (["logs", "{stream}", "--since", "30m", "--grep", "boom"], "read_logs", "stream:{stream}"),
        (["doctor"], "doctor", None),
        (["note", "{issue}", "restarted it by hand"], "note_issue", "issue:{issue}"),
        (["ack", "{issue}"], "acknowledge_issue", "issue:{issue}"),
        (["run"], "run_pass", None),
        (["assess", "{issue}"], "assess_issue", "issue:{issue}"),
        (
            ["propose", "settle", "--issue", "{issue}", "--reason", "fixed upstream"],
            "propose",
            "issue:{issue}",
        ),
        (
            ["propose", "snooze", "--issue", "{issue}", "--minutes", "60", "--reason", "deploy"],
            "propose",
            "issue:{issue}",
        ),
        (["digest"], "resources/read", "digest:latest"),
        (["digest", "2027-01-14"], "resources/read", "digest:2027-01-14"),
        (["facts"], "resources/read", "facts"),
        (["rules"], "resources/read", "rules"),
        (["call", "list_issues", '{{"limit": 2}}'], "list_issues", None),
    ],
)
async def test_each_command_calls_its_tool(
    hub: Hub, pan: Pan, argv: list[str], tool: str, target: str | None
) -> None:
    nas = await hub.seed.source("nas")
    stream = await hub.seed.stream(nas, "web")
    issue = await hub.seed.issue(nas, stream, "disk full", status="open")
    await pan.signed_in(await hub.token(*EVERY))
    filled = [part.format(issue=issue, stream=stream, host=nas) for part in argv]
    ran = await pan(*filled)
    # This hub reads no source, runs no schedule, has no model and has sent no digest, so those
    # are refused; the call still reached its tool, which is what this holds.
    refused = tool in ("read_logs", "run_pass", "assess_issue") or argv[0] == "digest"
    assert ran.code == (1 if refused else 0), ran.err
    expected = None if target is None else target.format(issue=issue, stream=stream, host=nas)
    called, aimed = await last_call(hub)
    assert called == tool
    if expected is not None:
        assert aimed == expected


async def test_status_prints_a_table_and_exits_1_when_attention_is_needed(
    hub: Hub, pan: Pan
) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    quiet = await pan("status")
    assert quiet.code == 0, quiet.err
    nas = await hub.seed.source("nas")
    issue = await hub.seed.issue(nas, None, "disk full", status="new", severity="alert")
    ran = await pan("status")
    assert ran.code == 1
    assert "disk full" in ran.out
    assert str(issue) in ran.out
    assert "nas" in ran.out


async def test_json_prints_the_structured_result(hub: Hub, pan: Pan) -> None:
    nas = await hub.seed.source("nas")
    issue = await hub.seed.issue(nas, None, "disk full", status="open", severity="digest")
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("issues", "--json")
    assert ran.code == 0, ran.err
    structured = json.loads(ran.out)
    assert [line["id"] for line in structured["issues"]] == [issue]
    assert structured["issues"][0]["untrusted"]["title"] == "disk full"
    shown = await pan("show", "issue", str(issue), "--json")
    assert json.loads(shown.out)["kind"] == "issue"


async def test_issues_prints_a_row_for_each(hub: Hub, pan: Pan) -> None:
    nas = await hub.seed.source("nas")
    for n in range(3):
        await hub.seed.issue(nas, None, f"trouble {n}", status="open")
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("issues", "--limit", "2")
    assert ran.code == 0
    assert "trouble 2" in ran.out and "trouble 1" in ran.out and "trouble 0" not in ran.out
    # The hub's own words for what to do next, with the cursor to page on.
    assert "--cursor" in ran.out or "cursor" in ran.out


async def test_a_refusal_exits_1_with_the_hubs_sentence(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("show", "issue", "999")
    assert ran.code == 1
    assert "There is no issue" in ran.err


async def test_a_tool_outside_the_grant_exits_1(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("ack", "1")
    assert ran.code == 1
    assert "does not allow acknowledge_issue" in ran.err


async def test_arguments_the_hub_refuses_exit_2(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("call", "get", '{"kind": "bogus", "id": 1}')
    assert ran.code == 2
    assert "kind" in ran.err


async def test_arguments_pan_cannot_read_exit_2(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    assert (await pan("show", "issue")).code == 2
    assert (await pan("call", "get", "{not json")).code == 2
    assert (await pan("call", "get", "[1]")).code == 2
    assert (await pan("logs", "1", "--since", "soon")).code == 2
    assert (await pan("nonsense")).code == 2


async def test_an_unknown_tool_exits_2(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    assert (await pan("call", "no_such_tool")).code == 2


async def test_a_resource_the_hub_has_not_exits_1(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("digest")
    assert ran.code == 1
    assert "no such digest" in ran.err


async def test_a_strict_grant_is_not_shown_the_facts(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ, privacy="strict"))
    assert (await pan("facts")).code == 1


async def test_tools_lists_what_the_grant_may_call(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("tools")
    assert ran.code == 0
    # The first column is the tool's name; another's description may name read_logs.
    named = [line.split()[0] for line in ran.out.splitlines()[1:]]
    assert "overview" in named and "read_logs" not in named
    listed = json.loads((await pan("tools", "--json")).out)
    names = {tool["name"] for tool in listed}
    assert names == {"overview", "list_issues", "get", "doctor", "list", "stats"}


async def test_act_commands_print_the_hubs_summary(hub: Hub, pan: Pan) -> None:
    nas = await hub.seed.source("nas")
    issue = await hub.seed.issue(nas, None, "disk full", status="open")
    await pan.signed_in(await hub.token(Scope.READ, Scope.ACT))
    ran = await pan("note", str(issue), "-", stdin="restarted it\n")
    assert ran.code == 0, ran.err
    assert f"Noted on issue {issue}" in ran.out
    acked = await pan("ack", str(issue), "--json")
    assert json.loads(acked.out)["issue_id"] == issue


async def test_propose_a_fact_and_quiet_hours(hub: Hub, pan: Pan) -> None:
    nas = await hub.seed.source("nas")
    await pan.signed_in(await hub.token(Scope.READ, Scope.ACT))
    fact = await pan(
        "propose", "fact", "--text", "The backup runs at two.", "--host", str(nas), "--reason", "r"
    )
    assert fact.code == 0, fact.err
    hours = await pan(
        "propose",
        "quiet-hours",
        "--host",
        str(nas),
        "--days",
        "mon,tue",
        "--start",
        "02:00",
        "--minutes",
        "30",
        "--reason",
        "backups",
    )
    assert hours.code == 0, hours.err
    rule = await pan(
        "propose", "ignore-rule", "--rule", "regex", "--pattern", "^noise", "--reason", "r"
    )
    assert rule.code == 0, rule.err
    web = await hub.seed.stream(nas, "web")
    issue = await hub.seed.issue(nas, web, "disk full", topic="Disk")
    watch = await pan(
        "propose",
        "watch",
        "--issue",
        str(issue),
        "--scope",
        "topic-host",
        "--loud",
        "alert",
        "--reason",
        "r",
    )
    assert watch.code == 0, watch.err
    # Missing what its kind needs, the hub refuses it as invalid.
    assert (await pan("propose", "snooze", "--issue", "1", "--reason", "r")).code == 2


async def test_doctor_prints_each_check(hub: Hub, pan: Pan) -> None:
    await pan.signed_in(await hub.token(Scope.READ))
    ran = await pan("doctor")
    assert ran.code == 0, ran.err
    assert "ok" in ran.out or "warn" in ran.out or "fail" in ran.out


async def test_list_and_stats_print_a_row_for_each(hub: Hub, pan: Pan) -> None:
    nas = await hub.seed.source("nas")
    web = await hub.seed.stream(nas, "web")
    issue = await hub.seed.issue(nas, web, "disk full", status="open")
    await pan.signed_in(await hub.token(Scope.READ))
    streams = await pan("list", "streams")
    assert streams.code == 0, streams.err
    assert "web" in streams.out and str(web) in streams.out and "nas" in streams.out
    async with hub.engine.begin() as conn:
        for scope in ("stream", "issue"):
            await watches.make(
                conn, issue, scope, watches.Choice("alert", "escalate", 120), hub.seed.now_ms
            )
    watching = await pan("list", "watches")
    assert watching.code == 0, watching.err
    assert "escalate 120 min" in watching.out and "web" in watching.out
    assert "disk full" in watching.out
    # Its first hour, in which it began.
    await hub.seed.insert(
        schema.issue_events,
        issue_id=issue,
        at_ms=hub.seed.now_ms - 65 * 60_000,
        type="created",
        detail={},
    )
    events = await pan("list", "events", "--issue", str(issue), "--limit", "1")
    assert events.code == 0, events.err
    assert "issue new" in events.out and "disk full" in events.out
    stats = await pan("stats", "--days", "2")
    assert stats.code == 0, stats.err
    assert "web" in stats.out
    assert "new issue" in stats.out
    story = await pan("show", "story", "1", "--cursor", "25")
    assert story.code == 1
    assert "There is no story" in story.err
