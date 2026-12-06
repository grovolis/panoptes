"""`assess_issue`, under `act` and `logs`: the model's verdict on one issue, previewed and never
saved. It shares the web assessment's claim, gate, budget and privacy level, records its cost and
writes nothing else, and its answer is presented under the grant's own privacy level."""

import json
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from mcp.types import ToolAnnotations
from sqlalchemy.ext.asyncio import AsyncEngine
from test_note_ack import call, parts, refusal, token_for

from accounts import Clock
from fakes.anthropic import FakeAnthropic
from fakes.mcp_client import connect
from fakes.server import Status, Verdicts
from panoptes.auth.grants import Privacy, Scope
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.mcp.aliases import Aliases
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.store import facts as facts_store
from panoptes.store.model import LAST_ERROR, key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import set_setting
from panoptes.triage import assess, phase
from panoptes.triage.assess import ALREADY_ASSESSING, Assessed, assess_issue
from seed import DAY, MIN, Seed

KEY = "synthetic-provider-key-0123456789abcdef"
HOST = "nas.example.org"
# The spend ledger, which a preview writes as any call to the model does, and the record of the
# call itself, which every call through `/mcp` adds a row to and the tests read apart.
LEDGER = {"model_calls", "spend_events", "spend_months"}
RECORD = {"mcp_audit"}


def verdict(summary: str = "It broke.", severity: str = "alert") -> Verdicts:
    return Verdicts(
        [
            {
                "group": "g1",
                "severity": severity,
                "summary": summary,
                "cause": "A synthetic cause.",
                "next_step": "Restart it.",
                "action": "fix",
                "action_reason": "It will not recover by itself.",
                "topic": "A synthetic topic",
            }
        ]
    )


@pytest.fixture
def model(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(assess, "build_provider", provider)
    return fake_anthropic


async def configure(engine: AsyncEngine, box: SecretBox, **changes: Any) -> None:
    async with engine.begin() as conn:
        await set_model_settings(conn, {"triage": {"preset": "anthropic"}} | changes, box=box)
        await put_secret(conn, box, key_name("anthropic"), KEY, 0)


async def an_issue(engine: AsyncEngine, clock: Clock, **values: Any) -> int:
    seed = Seed(engine, clock.now_ms)
    source = await seed.source("nas")
    stream = await seed.stream(source, "app", image="example/app:1")
    issue = await seed.issue(source, stream, "ERROR db down", **({"status": "open"} | values))
    await seed.insert(
        schema.issue_samples,
        issue_id=issue,
        at_ms=clock.now_ms - MIN,
        slot="latest",
        text=f"ERROR db down at {HOST}",
    )
    return issue


async def assessor(engine: AsyncEngine, clock: Clock, privacy: Privacy = "standard") -> str:
    return await token_for(engine, clock, Scope.ACT, Scope.LOGS, privacy=privacy)


async def snapshot(engine: AsyncEngine) -> dict[str, list[Any]]:
    """Every row of every table but the ledger and the record."""
    skipped = LEDGER | RECORD
    tables = [table for table in schema.metadata.sorted_tables if table.name not in skipped]
    async with engine.connect() as conn:
        return {
            table.name: list(await conn.execute(sa.select(table).order_by(*table.c)))
            for table in tables
        }


async def rows(engine: AsyncEngine, table: sa.Table) -> list[Any]:
    async with engine.connect() as conn:
        return list(await conn.execute(sa.select(table).order_by(table.c.id)))


async def preview(app: FastAPI, token: str, issue_id: int) -> tuple[dict[str, Any], str]:
    result = await call(app, token, "assess_issue", id=issue_id)
    assert not result.is_error, result
    return parts(result)


async def refused(app: FastAPI, token: str, issue_id: int) -> tuple[str, str]:
    result = await call(app, token, "assess_issue", id=issue_id)
    assert result.is_error, result
    structured, _ = parts(result)
    return structured["code"], structured["detail"]


async def test_it_needs_act_and_logs_and_is_shown_only_with_both(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    issue = await an_issue(engine, clock)
    for scopes in ((Scope.ACT,), (Scope.LOGS,), ()):
        token = await token_for(engine, clock, *scopes)
        async with connect(mcp_app, token) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
        assert "assess_issue" not in names
        assert await refusal(mcp_app, token, "assess_issue", id=issue) == "scope"
    assert model.requests == []
    async with connect(mcp_app, await assessor(engine, clock)) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert listed["assess_issue"].annotations == ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    )


async def test_it_answers_the_model_s_verdict_as_a_preview(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    issue = await an_issue(engine, clock)
    model.script(verdict())
    structured, summary = await preview(mcp_app, await assessor(engine, clock), issue)
    assert structured == {
        "issue_id": issue,
        "severity": "alert",
        "model_severity": "alert",
        "action": "fix",
        "untrusted": {
            "origin": "model",
            "summary": "It broke.",
            "cause": "A synthetic cause.",
            "next_step": "Restart it.",
            "action_reason": "It will not recover by itself.",
            "topic": "A synthetic topic",
        },
    }
    assert "nothing was saved" in summary and "It broke" not in summary
    # The request is the web assessment's: that issue alone, with its stored sample.
    [group] = json.loads(model.data_of(model.requests[0].json))["groups"]
    assert group["title"] == "ERROR db down"
    assert HOST in json.dumps(group)


async def test_a_preview_writes_nothing_but_its_cost(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    # Everything a web assessment writes is set up to show: a request body kept, a fact carried,
    # an error of the provider's to clear, and Strict's numbers, all already given.
    await configure(engine, box, keep_request_bodies=True, privacy="strict")
    issue = await an_issue(engine, clock, status="untriaged")
    async with engine.begin() as conn:
        await facts_store.add(
            conn,
            text="The app is restarted at night.",
            source_id=None,
            stream_id=None,
            now_ms=clock.now_ms - DAY,
        )
    model.script(verdict(summary="From the owner."))
    state = mcp_app.state
    web = await assess_issue(
        engine, box, issue, clock.now_ms, redactor=state.redactor, assessing=state.assessing
    )
    assert web == Assessed(None)
    clock.advance(10 * MIN)
    async with engine.begin() as conn:
        await set_setting(conn, LAST_ERROR, {"kind": "timeout", "at_ms": clock.now_ms})
    token = await assessor(engine, clock)
    # A first call, so that the gate's own write of the grant's last use is behind us.
    await call(mcp_app, token, "overview")
    before = await snapshot(engine)
    calls = len(await rows(engine, schema.model_calls))
    audited = len(await rows(engine, schema.mcp_audit))

    model.script(verdict(summary="From the assistant.", severity="digest"))
    await preview(mcp_app, token, issue)
    model.script(Status(500))
    assert (await refused(mcp_app, token, issue))[0] == "busy"
    model.script(Verdicts([]), Verdicts([]))
    assert await refused(mcp_app, token, issue) == ("busy", assess.UNUSABLE)

    assert await snapshot(engine) == before
    spent = (await rows(engine, schema.model_calls))[calls:]
    assert len(spent) == 4
    assert all(row.job == "triage" and row.run_id is None for row in spent)
    assert all(row.request_body is None for row in spent)
    assert len(await rows(engine, schema.mcp_audit)) == audited + 3


async def test_a_strict_hub_sends_placeholders_and_the_preview_is_in_the_grant_s_aliases(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box, privacy="strict")
    issue = await an_issue(engine, clock)
    # The web assessment numbers the issue's values: the source's name is host-1, the sample's
    # host host-2.
    model.script(verdict())
    state = mcp_app.state
    await assess_issue(
        engine, box, issue, clock.now_ms, redactor=state.redactor, assessing=state.assessing
    )
    numbered = await snapshot(engine)
    model.script(verdict(summary="host-2 is down."))
    token = await assessor(engine, clock)
    structured, summary = await preview(mcp_app, token, issue)
    sent = json.dumps(model.requests[1].json)
    assert HOST not in sent and "host-2" in sent
    [grant] = await rows(engine, schema.grants)
    alias = Aliases(box, grant.id, grant.created_ms).alias("host", HOST)
    assert structured["untrusted"]["summary"] == f"{alias} is down."
    assert HOST not in json.dumps(structured) + summary
    assert (await snapshot(engine))["placeholders"] == numbered["placeholders"]


async def test_a_strict_grant_on_a_standard_hub_sends_names_and_reads_aliases(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    issue = await an_issue(engine, clock)
    model.script(verdict(summary=f"{HOST} is down."))
    structured, _ = await preview(mcp_app, await assessor(engine, clock, "strict"), issue)
    assert HOST in json.dumps(model.requests[0].json)
    assert HOST not in json.dumps(structured)
    assert structured["untrusted"]["summary"].startswith("host-")


async def test_a_value_strict_has_not_numbered_is_never_numbered_by_a_preview(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box, privacy="strict")
    issue = await an_issue(engine, clock)
    token = await assessor(engine, clock)
    await call(mcp_app, token, "overview")
    before = await snapshot(engine)
    assert await refused(mcp_app, token, issue) == ("not_found", assess.UNPREPARED)
    assert model.requests == []
    assert await snapshot(engine) == before
    assert await rows(engine, schema.model_calls) == []


async def test_it_counts_against_the_cap_and_is_refused_once_it_is_spent(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box, monthly_cap_usd=Decimal("1"))
    issue = await an_issue(engine, clock)
    token = await assessor(engine, clock)
    model.script(verdict())
    await preview(mcp_app, token, issue)
    [counted] = await rows(engine, schema.model_calls)
    assert counted.outcome == "ok" and counted.cost_micro > 0
    await Seed(engine, clock.now_ms).call(clock.now_ms, None, "reported", cost_micro=2_000_000)
    assert await refused(mcp_app, token, issue) == ("budget_spent", assess.REFUSED["capped"])
    assert len(model.requests) == 1


async def test_it_shares_the_claim_with_the_web_s_assessment(
    mcp_app: FastAPI,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    model: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await configure(engine, box)
    issue = await an_issue(engine, clock)
    token = await assessor(engine, clock)
    state = mcp_app.state
    assert state.assessing.claim(issue)
    assert await refused(mcp_app, token, issue) == ("busy", ALREADY_ASSESSING)
    assert model.requests == []
    state.assessing.release(issue)

    # The owner asks from the issue's page while the preview waits for the model.
    real, owner = phase._attempt, []

    async def owner_asks_meanwhile(sender: Any, request: Any) -> Any:
        owner.append(
            await assess_issue(
                engine, box, issue, clock.now_ms, redactor=state.redactor, assessing=state.assessing
            )
        )
        return await real(sender, request)

    monkeypatch.setattr(assess, "_attempt", owner_asks_meanwhile)
    model.script(verdict())
    await preview(mcp_app, token, issue)
    assert owner == [Assessed(ALREADY_ASSESSING)]
    assert state.assessing.claim(issue)


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({}, assess.REFUSED["no_provider"]),
        ({"dry_run": True}, assess.REFUSED["dry_run"]),
    ],
)
async def test_a_hub_that_cannot_assess_says_so_as_not_found(
    mcp_app: FastAPI,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    model: FakeAnthropic,
    changes: dict[str, Any],
    sentence: str,
) -> None:
    if changes:
        await configure(engine, box, **changes)
    issue = await an_issue(engine, clock)
    token = await assessor(engine, clock)
    assert await refused(mcp_app, token, issue) == ("not_found", sentence)
    assert await refused(mcp_app, token, issue + 1) == (
        "not_found",
        f"There is no issue {issue + 1}.",
    )
    assert model.requests == []


async def test_every_call_is_recorded(
    mcp_app: FastAPI, engine: AsyncEngine, box: SecretBox, clock: Clock, model: FakeAnthropic
) -> None:
    await configure(engine, box)
    issue = await an_issue(engine, clock)
    token = await assessor(engine, clock)
    model.script(verdict())
    await preview(mcp_app, token, issue)
    mcp_app.state.assessing.claim(issue)
    await refused(mcp_app, token, issue)
    mcp_app.state.assessing.release(issue)
    reading = await token_for(engine, clock, Scope.ACT)
    await refusal(mcp_app, reading, "assess_issue", id=issue)
    recorded = [
        (row.tool, row.target, row.outcome, row.error_code, row.result_bytes > 0)
        for row in await rows(engine, schema.mcp_audit)
    ]
    assert recorded == [
        ("assess_issue", f"issue:{issue}", "ok", None, True),
        ("assess_issue", f"issue:{issue}", "refused", "busy", True),
        # Refused before its arguments are read, so about nothing in particular.
        ("assess_issue", None, "refused", "scope", True),
    ]
