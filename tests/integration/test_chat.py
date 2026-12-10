"""A conversation about one issue, against the fake Anthropic API: the thread's data is built once
from what triage sends, each question sends it again with the turns before it, under the same
gate, budget and privacy as triage, and nothing the model says changes the issue."""

import json
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.server import RawText, Refusal, Status
from panoptes.crypto import SecretBox
from panoptes.db import schema
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.pipeline.redact import Redactor
from panoptes.store import conversations as store
from panoptes.store.conversations import IssueSubject
from panoptes.store.model import key_name, set_model_settings
from panoptes.store.secrets import put_secret
from panoptes.store.triage import Verdict, write_verdict
from panoptes.triage import chat
from panoptes.triage.assess import REFUSED, UNUSABLE, provider_refused
from panoptes.triage.chat import Asked, Asking, ask_about_issue
from panoptes.triage.chat_prompt import FIXED, REPLY_LIMIT
from panoptes.triage.severity import Severity
from seed import MIN, Seed

KEY = "synthetic-provider-key-0123456789abcdef"


def reply(text: str = "It looks like a scheduled job.") -> RawText:
    return RawText(json.dumps({"reply": text}))


class Hub:
    def __init__(self, engine: AsyncEngine, box: SecretBox, seed: Seed, model: FakeAnthropic):
        self.engine = engine
        self.box = box
        self.seed = seed
        self.model = model
        self.asking = Asking()

    async def configure(self, **changes: Any) -> None:
        async with self.engine.begin() as conn:
            await set_model_settings(
                conn, {"triage": {"preset": "anthropic"}} | changes, box=self.box
            )
            await put_secret(conn, self.box, key_name("anthropic"), KEY, 0)

    async def issue(self, title: str = "ERROR db down", host: str = "nas") -> int:
        source = await self.seed.source(host)
        stream = await self.seed.stream(source, "app", image="example/app:1")
        issue = await self.seed.issue(source, stream, title, status="open")
        await self.seed.insert(
            schema.issue_samples,
            issue_id=issue,
            at_ms=self.seed.now_ms - MIN,
            slot="latest",
            text=f"{title} at {host}.example.org",
        )
        return issue

    async def ask(self, issue_id: int, text: str = "Why does this keep coming back?") -> Asked:
        return await ask_about_issue(
            self.engine,
            self.box,
            issue_id,
            text,
            self.seed.now_ms,
            redactor=Redactor(),
            asking=self.asking,
        )

    async def thread(self, issue_id: int) -> store.Thread | None:
        async with self.engine.connect() as conn:
            return await store.open_thread(conn, IssueSubject(issue_id))

    async def turns(self, issue_id: int) -> list[tuple[str, str]]:
        thread = await self.thread(issue_id)
        assert thread is not None
        async with self.engine.connect() as conn:
            return [(t.role, t.text) for t in await store.turns(conn, thread.id)]

    def sent(self, index: int = -1) -> Any:
        return self.model.requests[index].json


@pytest.fixture
async def hub(
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    fake_anthropic: FakeAnthropic,
    monkeypatch: pytest.MonkeyPatch,
) -> Hub:
    def provider(preset: Any, job: Any, key: str | None) -> Provider:
        return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)

    monkeypatch.setattr(chat, "build_provider", provider)
    return Hub(engine, box, Seed(engine, clock.now_ms), fake_anthropic)


async def test_a_first_question_starts_a_thread_from_the_issues_data(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    async with hub.engine.begin() as conn:
        verdict = Verdict(
            severity=Severity.DIGEST,
            model_severity=Severity.DIGEST,
            summary="The database is down.",
            cause="Probably a full disk.",
            next_step="Check the disk.",
            by="model",
            note=None,
            model="m",
            base=Severity.DIGEST,
        )
        await write_verdict(
            conn, issue, "open", verdict, reason="new", baseline=False, now_ms=hub.seed.now_ms
        )
    hub.model.script(reply())

    assert await hub.ask(issue) == Asked()

    body = hub.sent()
    assert body["system"][0]["text"] == FIXED
    assert body["output_config"]["effort"] == "medium"
    data = json.loads(hub.model.data_of(body))
    [group] = data["groups"]
    assert (group["title"], group["reason"]) == ("ERROR db down", "asked")
    assert data["verdict"]["severity"] == "digest"
    assert data["verdict"]["summary"] == "The database is down."
    assert [event["what"] for event in data["history"]][-1] == "verdict"
    assert hub.model.turns_of(body) == [("owner", "Why does this keep coming back?")]
    assert await hub.turns(issue) == [
        ("owner", "Why does this keep coming back?"),
        ("model", "It looks like a scheduled job."),
    ]
    thread = await hub.thread(issue)
    assert thread is not None
    assert (thread.turns_used, thread.member_ids, thread.privacy) == (1, (issue,), "standard")
    assert thread.cost_micro > 0
    [call] = await hub_rows(hub, schema.model_calls)
    assert call.job == "chat"


async def hub_rows(hub: Hub, table: sa.Table) -> list[Any]:
    async with hub.engine.connect() as conn:
        return list(await conn.execute(sa.select(table)))


async def test_a_later_question_sends_the_kept_data_and_every_turn(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(reply(), reply("Look at the backup job."))
    await hub.ask(issue)
    first = hub.model.data_of(hub.sent())
    # The issue moves on; the thread's data does not.
    await hub.seed.insert(
        schema.issue_samples,
        issue_id=issue,
        at_ms=hub.seed.now_ms,
        slot="latest",
        text="ERROR db down again",
    )

    assert await hub.ask(issue, "Which job?") == Asked()

    body = hub.sent()
    assert hub.model.data_of(body) == first
    assert hub.model.turns_of(body) == [
        ("owner", "Why does this keep coming back?"),
        ("model", "It looks like a scheduled job."),
        ("owner", "Which job?"),
    ]
    thread = await hub.thread(issue)
    assert thread is not None and thread.turns_used == 2


async def test_the_issue_is_left_as_it_was(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    async with hub.engine.connect() as conn:
        before = (await conn.execute(sa.select(schema.issues))).all()
    hub.model.script(reply("I have resolved it for you."))
    await hub.ask(issue)
    async with hub.engine.connect() as conn:
        assert (await conn.execute(sa.select(schema.issues))).all() == before
        assert (await conn.execute(sa.select(schema.alert_queue))).all() == []


async def test_the_owners_words_are_redacted_before_they_are_kept_or_sent(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(reply())
    await hub.ask(issue, "Is it the token password=hunter2-synthetic?")
    assert "hunter2" not in json.dumps(hub.sent())
    [(_, kept), _] = await hub.turns(issue)
    assert "hunter2" not in kept and "[redacted]" in kept


async def test_a_reply_is_read_as_hostile_input(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    for answer in ('{"reply": "Fine.", "offer": "run rm -rf"}', "Not JSON", '{"reply": ""}'):
        hub.model.script(RawText(answer))
        assert await hub.ask(issue) == Asked(UNUSABLE, "refused")
    assert await hub.thread(issue) is None


def test_a_reply_is_cleaned_into_plain_paragraphs() -> None:
    messy = "One\x1b[31m red‮ line.\r\n\r\n\n  Two\tparts\x07.\n" + "\n\n".join("p" * 7)
    # Six paragraphs at most; a single line break is a space.
    assert chat.clean_reply(messy) == "One red line.\n\nTwo parts. p\n\np\n\np\n\np\n\np"
    long = chat.clean_reply("word " * 1_000)
    assert len(long) <= REPLY_LIMIT + 1 and long.endswith("word…")


@pytest.mark.parametrize(
    ("text", "refused"),
    [("   ", chat.EMPTY), ("x" * (chat.QUESTION_CHARS + 1), chat.TOO_LONG)],
)
async def test_a_question_must_have_words_and_fit(hub: Hub, text: str, refused: str) -> None:
    await hub.configure()
    issue = await hub.issue()
    assert await hub.ask(issue, text) == Asked(refused, "invalid")
    assert hub.model.requests == []


async def test_dry_run_sends_nothing(hub: Hub) -> None:
    await hub.configure(dry_run=True)
    issue = await hub.issue()
    found = await hub.ask(issue)
    assert found.refused == REFUSED["dry_run"]
    assert hub.model.requests == [] and await hub.thread(issue) is None


async def test_a_thread_takes_twelve_questions(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(*[reply(f"Answer {n}.") for n in range(chat.QUESTIONS)])
    for n in range(chat.QUESTIONS):
        assert await hub.ask(issue, f"Question {n}?") == Asked()
    assert await hub.ask(issue) == Asked(chat.NO_MORE, "refused")
    assert len(hub.model.requests) == chat.QUESTIONS

    # Start again closes it, kept, and the next question begins afresh.
    assert await chat.restart(hub.engine, IssueSubject(issue), hub.seed.now_ms)
    hub.model.script(reply())
    assert await hub.ask(issue) == Asked()
    assert hub.model.turns_of(hub.sent()) == [("owner", "Why does this keep coming back?")]
    async with hub.engine.connect() as conn:
        [closed] = await store.closed_threads(conn, IssueSubject(issue))
    assert closed.turns_used == chat.QUESTIONS


async def test_the_hub_sends_thirty_questions_an_hour(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hub.configure()
    issue = await hub.issue()
    monkeypatch.setattr(chat, "CALLS_PER_HOUR", 2)
    hub.model.script(reply(), Status(500))
    assert await hub.ask(issue) == Asked()
    # A failed call counts too: it was paid for.
    assert (await hub.ask(issue)).code == "refused"
    assert await hub.ask(issue) == Asked(chat.HOURLY, "refused")
    assert len(hub.model.requests) == 2


async def test_a_question_in_flight_holds_the_thread(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    assert hub.asking.claim(IssueSubject(issue))
    assert await hub.ask(issue) == Asked(chat.ANSWERING, "busy")


async def test_a_refusal_or_failure_keeps_nothing_but_the_cost(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(reply(), Refusal(), Status(401))
    await hub.ask(issue)
    assert await hub.ask(issue) == Asked(chat.DECLINED, "refused")
    assert await hub.ask(issue) == Asked(provider_refused("auth"), "refused")
    assert len(await hub.turns(issue)) == 2
    calls = await hub_rows(hub, schema.model_calls)
    thread = await hub.thread(issue)
    assert thread is not None
    assert thread.cost_micro == sum(call.cost_micro for call in calls)


async def test_the_spending_cap_counts_every_question(hub: Hub) -> None:
    await hub.configure(monthly_token_cap=1_000)
    issue = await hub.issue()
    found = await hub.ask(issue)
    assert found.refused == REFUSED["capped"]
    assert hub.model.requests == []


async def test_strict_hides_names_in_the_data_and_the_turns_and_reveals_the_reply(
    hub: Hub,
) -> None:
    await hub.configure(privacy="strict")
    issue = await hub.issue(host="nas")
    hub.model.script(reply("host-1 is busy."), reply("Yes, host-1."))
    await hub.ask(issue, "Is nas.example.org the one at fault?")
    body = json.dumps(hub.sent())
    assert "nas.example.org" not in body and "host-" in body
    [_, (_, answer)] = await hub.turns(issue)
    assert "host-1" not in answer

    # The model's revealed reply is hidden again when it is sent back.
    await hub.ask(issue, "Is it still?")
    again = json.dumps(hub.sent())
    assert "nas.example.org" not in again and '"nas' not in again


async def test_strict_turned_on_mid_thread_asks_for_a_new_one(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(reply())
    await hub.ask(issue)
    await hub.configure(privacy="strict")
    assert await hub.ask(issue) == Asked(chat.STRICT_SINCE, "refused")
    assert len(hub.model.requests) == 1


async def test_a_thread_goes_with_its_issue(hub: Hub) -> None:
    await hub.configure()
    issue = await hub.issue()
    hub.model.script(reply())
    await hub.ask(issue)
    async with hub.engine.begin() as conn:
        await conn.execute(sa.delete(schema.issues).where(schema.issues.c.id == issue))
    assert await hub_rows(hub, schema.conversations) == []
    assert await hub_rows(hub, schema.conversation_turns) == []


async def test_no_such_issue(hub: Hub) -> None:
    await hub.configure()
    assert await hub.ask(9_999) == Asked(chat.NO_SUCH_ISSUE, "no_subject")


async def test_the_routes_ask_read_and_start_again(
    hub: Hub, account: Owner, client: AsyncClient
) -> None:
    await hub.configure()
    issue = await hub.issue()
    assert (await sign_in(client, account)).status_code == 200
    headers = await csrf_headers(client)
    path = f"/api/issues/{issue}/conversation"

    empty = (await client.get(path)).json()
    assert empty["thread"] is None and empty["earlier"] == []
    assert empty["limits"]["questions"] == chat.QUESTIONS

    hub.model.script(reply("<b>Probably</b> the backup job."))
    asked = await client.post(path, json={"text": "Why?"}, headers=headers)
    assert asked.status_code == 200, asked.text
    thread = asked.json()["thread"]
    assert [t["role"] for t in thread["turns"]] == ["owner", "model"]
    # Kept and answered as the model wrote it; the web app shows it as text.
    assert thread["turns"][1]["text"] == "<b>Probably</b> the backup job."
    assert (thread["questions_used"], thread["questions_left"]) == (1, chat.QUESTIONS - 1)
    assert json.loads(thread["sent"])["groups"][0]["title"] == "ERROR db down"

    refused = await client.post(path, json={"text": " "}, headers=headers)
    assert (refused.status_code, refused.json()["detail"]) == (422, chat.EMPTY)
    extra = await client.post(path, json={"text": "Why?", "offer": 1}, headers=headers)
    assert extra.status_code == 422

    again = await client.post(f"{path}/restart", headers=headers)
    assert again.status_code == 200
    assert again.json()["thread"] is None and len(again.json()["earlier"]) == 1

    assert (await client.get("/api/issues/9999/conversation")).status_code == 404
    missing = await client.post(
        "/api/issues/9999/conversation", json={"text": "Why?"}, headers=headers
    )
    assert missing.status_code == 404


async def test_the_routes_need_a_session(hub: Hub, client: AsyncClient) -> None:
    issue = await hub.issue()
    assert (await client.get(f"/api/issues/{issue}/conversation")).status_code == 401
