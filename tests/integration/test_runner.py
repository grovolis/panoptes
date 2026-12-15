import asyncio
import itertools
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from corpus import secrets as secret_corpus
from fakes.docker import FakeContainer, FakeDocker, TransportFailure, client_for, docker_ts
from panoptes import process
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.db.engine import create_engine
from panoptes.learning.forgetting import FORGETTING
from panoptes.learning.producers import run_producers
from panoptes.notify.heartbeat import Heartbeat
from panoptes.pipeline import patterns
from panoptes.pipeline.fingerprint import fingerprint, template, title_of
from panoptes.pipeline.observations import Observation
from panoptes.pipeline.runner import (
    RunSummary,
    _flood,
    _silent,
    _too_many_problems,
    reclaim_predecessor_lease,
    run_once,
)
from panoptes.sources.agent_client import connect_agent
from panoptes.sources.base import ChecksUnreadable, LogBatch, LogRead, Source, StreamInfo
from panoptes.sources.docker import DockerSource
from panoptes.store import actions
from panoptes.store import pipeline as store
from panoptes.store import triage as verdicts
from panoptes.store.heartbeat import SECRET as HEARTBEAT_SECRET
from panoptes.store.housekeeping import housekeep
from panoptes.store.notify import set_notification_settings
from panoptes.store.secrets import put_secret
from panoptes.store.settings import PipelineSettings, set_setting
from panoptes.store.suggestions import Outcome, accept

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000


def err(text: str) -> str:
    return f"ERROR {text}"


def warn(text: str) -> str:
    return f"WARNING {text}"


def info(text: str) -> str:
    return f"INFO {text}"


class FakeHost:
    """The fake Docker Engine, with containers added by name and lines stamped for them."""

    def __init__(self) -> None:
        self.docker = FakeDocker()
        self._ids = itertools.count(1)
        # Each line a microsecond after the one before, so that every stamp is unique.
        self._clock_ns = (T0 - 10 * MIN) * 1_000_000

    def add(
        self, name: str, lines: Sequence[str] = (), image_id: str | None = None, **state: Any
    ) -> FakeContainer:
        container = FakeContainer(id=f"{next(self._ids):012x}" + "0" * 52, name=name, **state)
        if image_id is not None:
            container.image_id = image_id
        self.docker.add(container)
        self.log(container, lines)
        return container

    def log(self, container: FakeContainer, lines: Sequence[str], at_ms: int | None = None) -> None:
        if at_ms is not None:
            self._clock_ns = max(self._clock_ns, at_ms * 1_000_000)
        for text in lines:
            self._clock_ns += 1_000
            container.lines.append((self._clock_ns, False, text.encode()))

    def stamp(self, container: FakeContainer, at_ms: int, text: str) -> None:
        container.lines.append((at_ms * 1_000_000, False, text.encode()))

    def remove(self, container: FakeContainer) -> None:
        del self.docker.containers[container.id]

    def fail(self, failure: TransportFailure | None) -> None:
        self.docker.transport_failure = failure


@dataclass
class Env:
    engine: AsyncEngine
    data_dir: Path
    fake: FakeHost
    source_id: int
    sources: dict[int, Source] = field(default_factory=dict)

    async def rows(self, table: sa.Table, *where: Any) -> list[Any]:
        async with self.engine.connect() as conn:
            result = await conn.execute(sa.select(table).where(*where).order_by(table.c[0].name))
            return list(result)

    async def issues(self) -> list[Any]:
        return await self.rows(schema.issues)

    async def issue_keys(self) -> set[str]:
        return {i.key for i in await self.issues()}

    async def issue(self, key: str) -> Any:
        [found] = await self.rows(schema.issues, schema.issues.c.key == key)
        return found

    async def streams(self) -> list[Any]:
        return await self.rows(schema.streams)

    async def stream(self, key: str) -> Any:
        [found] = await self.rows(schema.streams, schema.streams.c.key == key)
        return found

    async def changes(self) -> list[Any]:
        return await self.rows(schema.stream_changes)

    async def events(self, issue_id: int) -> list[str]:
        rows = await self.rows(schema.issue_events, schema.issue_events.c.issue_id == issue_id)
        return [r.type for r in rows]

    async def samples(self, issue_id: int, slot: str) -> list[str]:
        table = schema.issue_samples
        rows = await self.rows(table, table.c.issue_id == issue_id, table.c.slot == slot)
        return [r.text for r in sorted(rows, key=lambda r: (r.at_ms, r.id))]

    async def insert(self, table: sa.Table, **values: Any) -> int:
        async with self.engine.begin() as conn:
            result = await conn.execute(sa.insert(table).values(**values).returning(table.c.id))
            return int(result.scalar_one())

    async def setting(self, key: str, value: object) -> None:
        async with self.engine.begin() as conn:
            await set_setting(conn, key, value)

    async def lease(self) -> object:
        rows = await self.rows(schema.settings, schema.settings.c.key == "lease.run")
        return rows[0].value if rows else None

    async def run(self, now_ms: int) -> RunSummary:
        return await run_once(self.engine, self.sources, now_ms=now_ms, box=BOX)


@pytest.fixture
async def env(settings: Settings, engine: AsyncEngine) -> AsyncIterator[Env]:
    fake = FakeHost()
    source = DockerSource(client_for(fake.docker))
    async with engine.begin() as conn:
        result = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind="docker_local",
                name="local",
                config={},
                created_ms=T0 - 10 * DAY,
                first_read_ms=T0 - 7 * DAY,
                first_look_ms=T0 - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        source_id = int(result.scalar_one())
    yield Env(engine, settings.data_dir, fake, source_id, {source_id: source})
    await source.aclose()


def counts(s: RunSummary) -> tuple[int, int, int, int, int]:
    return (s.events_read, s.candidates, s.patterns, s.known_or_ignored, s.new_issues)


HEARTBEAT_URL = "http://127.0.0.1:9/ping/test-heartbeat-not-real"


async def pings_after(env: Env, summary: RunSummary) -> list[str]:
    """What the hub's heartbeat sends after this pass, with a healthy notifier."""
    sent: list[str] = []

    async def send(url: str) -> str | None:
        sent.append(url)
        return None

    async with env.engine.begin() as conn:
        await put_secret(conn, BOX, HEARTBEAT_SECRET, HEARTBEAT_URL, T0)
    beat = Heartbeat(env.engine, BOX, clock=lambda: T0, healthy=lambda _now: True, send=send)
    await beat.after_pass(summary)
    return sent


async def test_first_run_creates_one_issue_per_problem(env: Env) -> None:
    env.fake.add(
        "app",
        lines=[
            err("upstream 10.0.0.5:80 timed out after 30s"),
            err("upstream 10.0.0.9:80 timed out after 12s"),
            info("request served"),
            warn("cache miss ratio 91%"),
        ],
    )
    s = await run_once(env.engine, env.sources, now_ms=T0, box=BOX)
    assert (s.events_read, s.candidates, s.patterns, s.new_issues) == (4, 3, 2, 2)
    issues = await env.issues()
    assert sorted(i.count for i in issues) == [1, 2]
    assert {i.status for i in issues} == {"untriaged"}
    assert {i.kind for i in issues} == {"log"}
    assert {i.title for i in issues} == {
        "ERROR upstream <ip> timed out after <n>",
        "WARNING cache miss ratio <n>",
    }
    assert not any(i.baseline or i.hard_rule for i in issues)
    for issue in issues:
        assert await env.events(issue.id) == ["created"]


async def test_log_issue_title_leaves_out_its_timestamp(env: Env) -> None:
    app = env.fake.add(
        "app", lines=["2026-01-02 03:04:05 ERROR disk full", "2026-01-02 03:09:41 ERROR disk full"]
    )
    await env.run(T0)
    [issue] = await env.issues()
    assert issue.title == "ERROR disk full"
    assert issue.count == 2
    # What the issue is told by is still the whole template.
    assert issue.key == fp_of("2026-01-02 03:04:05 ERROR disk full", env)
    env.fake.log(app, ["2026-02-03 04:05:06 ERROR disk full"])
    await env.run(T0 + 5 * MIN)
    [again] = await env.issues()
    assert (again.id, again.count, again.title) == (issue.id, 3, "ERROR disk full")


async def test_second_run_with_nothing_new_reads_nothing_and_creates_nothing(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed"), info("request served")])
    await env.run(T0)
    before = await env.issues()
    s = await env.run(T0 + 5 * MIN)
    assert counts(s) == (0, 0, 0, 0, 0)
    after = await env.issues()
    assert [(i.id, i.count, i.status, i.last_seen_ms) for i in after] == [
        (i.id, i.count, i.status, i.last_seen_ms) for i in before
    ]


async def test_repeats_add_to_the_count_not_to_the_issues(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.log(app, [err("job 5 failed"), err("job 6 failed"), err("job 7 failed")])
    s = await env.run(T0 + 5 * MIN)
    assert counts(s) == (3, 3, 1, 1, 0)
    [issue] = await env.issues()
    assert (issue.count, issue.status, issue.last_seen_ms) == (4, "untriaged", T0 + 5 * MIN)
    assert await env.events(issue.id) == ["created"]


def _secret_cases() -> list[tuple[str, list[str]]]:
    found: dict[str, list[str]] = {}
    for name in sorted(dir(secret_corpus)):
        cases = getattr(secret_corpus, name)
        if name.endswith("CASES") and isinstance(cases, list):
            found.update(cases)
    return list(found.items())


async def test_no_secret_reaches_the_database_file(env: Env) -> None:
    # Every case of the corpus, each from its own container and written a line at a time behind
    # a logger's prefix, read through Docker's framing, joined, redacted and stored.
    cases = _secret_cases()
    for number, (text, _) in enumerate(cases):
        first, *rest = text.split("\n")
        env.fake.add(f"case{number}", lines=[err(first), *rest])
    s = await run_once(env.engine, env.sources, now_ms=T0, box=BOX)
    assert s.errors == () and s.candidates >= len(cases)
    assert len(await env.issues()) > len(cases) // 2
    stored = await _stored_text_by_stream(env)
    leaks = [
        (text, secret)
        for number, (text, found) in enumerate(cases)
        for secret in found
        if any(secret in kept for kept in stored.get(f"case{number}", []))
    ]
    assert leaks == []
    # A secret of one case may be ordinary text in another (a user name, a word), so the file
    # is searched for the secrets that no case keeps as text.
    secrets = {secret for _, found in cases for secret in found}
    kept_elsewhere = {
        secret
        for secret in secrets
        for text, found in cases
        if secret not in found and secret in text
    }
    # Once while the write-ahead log still holds the run's pages, and once after it is folded in.
    for _ in range(2):
        blob = b"".join(p.read_bytes() for p in env.data_dir.glob("panoptes.db*"))
        assert sorted(s for s in secrets - kept_elsewhere if s.encode() in blob) == []
        await env.engine.dispose()


async def _stored_text_by_stream(env: Env) -> dict[str, list[str]]:
    issues, streams, samples = schema.issues, schema.streams, schema.issue_samples
    query = sa.select(streams.c.name, issues.c.title, samples.c.text).select_from(
        issues.join(streams, streams.c.id == issues.c.stream_id).join(
            samples, samples.c.issue_id == issues.c.id
        )
    )
    stored: dict[str, list[str]] = {}
    async with env.engine.connect() as conn:
        for name, title, text in await conn.execute(query):
            stored.setdefault(name, []).extend([title, text])
    return stored


async def test_samples_keep_the_first_three_and_the_latest_three(env: Env) -> None:
    app = env.fake.add("app", lines=[err(f"job {n} failed") for n in range(1, 6)])
    await env.run(T0)
    env.fake.log(app, [err(f"job {n} failed") for n in range(6, 10)])
    await env.run(T0 + 5 * MIN)
    [issue] = await env.issues()
    assert await env.samples(issue.id, "first") == [f"ERROR job {n} failed" for n in (1, 2, 3)]
    assert await env.samples(issue.id, "recent") == [f"ERROR job {n} failed" for n in (7, 8, 9)]


async def test_every_event_is_counted_in_the_pattern_index(env: Env) -> None:
    app = env.fake.add(
        "app", lines=[info("request served"), info("request served"), err("job 4 failed")]
    )
    s = await env.run(T0)
    assert (s.events_read, s.candidates, s.patterns) == (3, 1, 1)
    env.fake.log(app, [info("request served")], at_ms=T0 + MIN)
    await env.run(T0 + 5 * MIN)
    stream = await env.stream("app")
    patterns = await env.rows(schema.patterns)
    assert sorted((p.level, p.count) for p in patterns) == [(20, 3), (40, 1)]
    assert {p.stream_id for p in patterns} == {stream.id}
    served = next(p for p in patterns if p.level == 20)
    assert served.fingerprint == fingerprint(env.source_id, "app", "INFO request served")
    assert served.last_seen_ms > served.first_seen_ms
    # The index holds hashes and counts, and the template only of a pattern that is an issue's,
    # whose title holds it already: a line that is no candidate is never kept as text.
    assert {p.level: p.template for p in patterns} == {20: None, 40: "ERROR job <n> failed"}
    assert set(schema.patterns.c.keys()) == {
        "template",
        "stream_id",
        "fingerprint",
        "level",
        "count",
        "first_seen_ms",
        "last_seen_ms",
        "burst_start_ms",
        "burst_lines",
    }
    [issue] = await env.issues()
    assert issue.title == "ERROR job <n> failed"


async def test_ignore_rule_by_fingerprint_stream_and_regex(env: Env) -> None:
    app = env.fake.add("app")
    noisy = env.fake.add("noisy")
    await env.run(T0)
    app_id, noisy_id = (await env.stream("app")).id, (await env.stream("noisy")).id
    full = fingerprint(env.source_id, "app", template(err("disk almost full on /data")))
    await env.insert(
        schema.ignore_rules, kind="fingerprint", stream_id=app_id, value=full, created_ms=T0
    )
    await env.insert(
        schema.ignore_rules, kind="stream", stream_id=noisy_id, value="", created_ms=T0
    )
    await env.insert(schema.ignore_rules, kind="regex", value="(?i)deprecated", created_ms=T0)
    # A rule that cannot be used is passed over, not fatal.
    unusable = [
        await env.insert(schema.ignore_rules, kind="regex", value=value, created_ms=T0)
        for value in ("(unclosed", "x" * 301, ".*")
    ]
    env.fake.log(
        app,
        [
            err("disk almost full on /data"),
            warn("call to deprecated api v2"),
            warn("call to Deprecated api v3"),
            err("job 4 failed"),
        ],
    )
    env.fake.log(noisy, [err("everything is broken"), err("still broken 2")])
    s = await env.run(T0 + 5 * MIN)
    # Five groups: the full disk, two deprecation warnings and the noisy stream's two errors.
    assert (s.events_read, s.candidates, s.known_or_ignored, s.new_issues) == (6, 6, 5, 1)
    [issue] = await env.issues()
    assert (issue.title, issue.stream_id) == ("ERROR job <n> failed", app_id)
    marked = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id.in_(unusable))
    assert {r.problem for r in marked} == {"This pattern cannot be used and is passed over."}


async def test_a_pass_counts_the_rule_that_ignored_each_line(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    app_id = (await env.stream("app")).id
    full = fingerprint(env.source_id, "app", template(err("disk almost full on /data")))
    regex = await env.insert(schema.ignore_rules, kind="regex", value="deprecated", created_ms=T0)
    by_fingerprint = await env.insert(
        schema.ignore_rules, kind="fingerprint", stream_id=app_id, value=full, created_ms=T0
    )
    unrelated = await env.insert(schema.ignore_rules, kind="regex", value="nothing", created_ms=T0)
    env.fake.log(
        app,
        [
            err("call to deprecated api v1"),
            err("call to deprecated api v2"),
            err("call to deprecated api v3"),
            err("disk almost full on /data"),
            err("job 4 failed"),
        ],
    )
    now = T0 + 5 * MIN
    await env.run(now)
    rows = {r.id: r for r in await env.rows(schema.ignore_rules)}
    assert (rows[regex].matches, rows[regex].last_matched_ms) == (3, now)
    assert (rows[by_fingerprint].matches, rows[by_fingerprint].last_matched_ms) == (1, now)
    assert (rows[unrelated].matches, rows[unrelated].last_matched_ms) == (0, None)


async def test_a_pass_counts_whole_stream_and_title_rules(env: Env) -> None:
    app = env.fake.add("app")
    noisy = env.fake.add("noisy")
    await env.run(T0)
    app_id = (await env.stream("app")).id
    noisy_id = (await env.stream("noisy")).id
    whole = await env.insert(
        schema.ignore_rules, kind="stream", stream_id=noisy_id, value="", created_ms=T0
    )
    by_title = await env.insert(
        schema.ignore_rules,
        kind="title",
        stream_id=app_id,
        value=title_of(template(err("job 4 failed"))),
        created_ms=T0,
    )
    env.fake.log(noisy, [err("everything is broken"), err("still broken 2")])
    env.fake.log(app, [err("job 4 failed"), err("job 9 failed"), err("disk almost full")])
    now = T0 + 5 * MIN
    await env.run(now)
    rows = {r.id: r for r in await env.rows(schema.ignore_rules)}
    assert (rows[whole].matches, rows[whole].last_matched_ms) == (2, now)
    assert (rows[by_title].matches, rows[by_title].last_matched_ms) == (2, now)


async def test_title_rule_ignores_matching_events_on_its_stream_only(env: Env) -> None:
    app = env.fake.add("app")
    other = env.fake.add("other")
    await env.run(T0)
    app_id = (await env.stream("app")).id
    title = title_of(template(err("job 4 failed")))
    await env.insert(
        schema.ignore_rules, kind="title", stream_id=app_id, value=title, created_ms=T0
    )
    env.fake.log(app, [err("job 4 failed"), err("job 9 failed"), err("disk almost full")])
    env.fake.log(other, [err("job 4 failed")])
    s = await env.run(T0 + 5 * MIN)
    # The rule matches by the title, so the same shape with another number is ignored too.
    [full, job] = sorted(await env.issues(), key=lambda i: i.title)
    assert (full.title, full.stream_id) == ("ERROR disk almost full", app_id)
    assert (job.title, job.stream_id) == (title, (await env.stream("other")).id)
    assert s.known_or_ignored == 1


async def test_a_run_counts_the_lines_a_rule_took_and_the_lines_with_nothing_new(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    app_id = (await env.stream("app")).id
    title = title_of(template(err("job 4 failed")))
    await env.insert(
        schema.ignore_rules, kind="title", stream_id=app_id, value=title, created_ms=T0
    )
    env.fake.log(app, [err("job 4 failed"), err("job 9 failed"), err("disk almost full")])
    s = await env.run(T0 + 5 * MIN)
    # Lines, where `known_or_ignored` counts patterns: the rule took two of one pattern.
    assert (s.candidates, s.ignored_events, s.known_events, s.new_issues) == (3, 2, 0, 1)
    assert s.known_or_ignored == 1
    env.fake.log(app, [err("disk almost full"), err("disk almost full"), err("job 5 failed")])
    s = await env.run(T0 + 10 * MIN)
    # The same pattern again changes nothing about its issue.
    assert (s.candidates, s.ignored_events, s.known_events, s.new_issues) == (3, 1, 2, 0)
    runs = await env.rows(schema.runs)
    assert [(r.candidates, r.ignored_events, r.known_events) for r in runs] == [
        (0, 0, 0),
        (3, 2, 0),
        (3, 1, 2),
    ]


async def test_a_muted_issues_lines_count_as_known(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    [issue] = await env.issues()
    async with env.engine.begin() as conn:
        assert await actions.resolve(conn, issue.id, T0 + MIN)
        assert await actions.set_mute(conn, issue.id, T0 + DAY, now_ms=T0 + MIN)
    env.fake.log(app, [err("job 5 failed"), err("job 6 failed")], at_ms=T0 + 2 * MIN)
    s = await env.run(T0 + 5 * MIN)
    # It came back, which a mute keeps from being news.
    events = await env.rows(schema.issue_events, schema.issue_events.c.issue_id == issue.id)
    assert "returned" in [event.type for event in events]
    assert (s.candidates, s.ignored_events, s.known_events, s.new_issues) == (2, 0, 2, 0)


async def test_a_regex_rule_reads_only_the_redacted_text(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    await env.insert(schema.ignore_rules, kind="regex", value="hunter2", created_ms=T0)
    env.fake.log(app, [err('login failed password="hunter2"')])
    s = await env.run(T0 + 5 * MIN)
    assert (s.known_or_ignored, s.new_issues) == (0, 1)


async def test_a_secret_the_hub_holds_never_reaches_the_database(env: Env) -> None:
    # Shaped like nothing the rules know, as a token a webhook channel's address carries.
    held = "plainpath" + "segment" + "0042"
    async with env.engine.begin() as conn:
        await put_secret(conn, BOX, "channel_url.9", f"json://hooks.example.test/{held}", T0)
    app = env.fake.add("app")
    await env.run(T0)
    env.fake.log(app, [err(f"notify failed for {held} after retries")])
    await env.run(T0 + 5 * MIN)
    texts = [row.text for row in await env.rows(schema.issue_samples)]
    titles = [row.title for row in await env.issues()]
    assert texts and not any(held in text for text in texts + titles)


async def test_a_regex_rule_reads_only_the_start_of_a_long_event(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    await env.insert(schema.ignore_rules, kind="regex", value="needle", created_ms=T0)
    env.fake.log(app, [err("x" * 4100 + " needle"), err("needle early")])
    s = await env.run(T0 + 5 * MIN)
    assert (s.candidates, s.known_or_ignored, s.new_issues) == (2, 1, 1)


@pytest.mark.alone
async def test_catastrophic_rule_is_marked_and_the_run_finishes(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app = env.fake.add("app")
    other = env.fake.add("other")
    await env.run(T0)
    slow = await env.insert(schema.ignore_rules, kind="regex", value="(a+)+$", created_ms=T0)
    await env.insert(schema.ignore_rules, kind="regex", value="(?i)deprecated", created_ms=T0)
    calls: Counter[str] = Counter()
    real = patterns.search

    def counted(compiled: Any, text: str) -> bool:
        calls[compiled.pattern] += 1
        return real(compiled, text)

    monkeypatch.setattr(patterns, "search", counted)
    hostile = "a" * 3000 + "!"
    env.fake.log(app, [err(hostile), warn("call to deprecated api v2"), err("job 4 failed")])
    env.fake.log(other, [err(hostile), warn("call to Deprecated api v3")])
    started = time.monotonic()
    s = await env.run(T0 + 5 * MIN)
    assert time.monotonic() - started < 5
    assert s.errors == ()
    # The deprecation warnings are still ignored; the line that timed out is not.
    assert (s.candidates, s.known_or_ignored, s.new_issues) == (5, 2, 3)
    # Tried once, on the first line, and passed over for the rest of the run, other streams too.
    assert calls["(a+)+$"] == 1
    [rule] = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id == slow)
    assert rule.problem == "This pattern took too long on a log line and was passed over."
    said = [r.getMessage() for r in caplog.records if "too long" in r.getMessage()]
    assert len(said) == 1
    assert "(a+)" not in said[0] and "aaa" not in said[0]


# Each match of the slow rule below costs at least this, and a run allows it this much, so that
# when it is stopped depends on neither the machine nor how busy it is.
_RULE_COST_S = 0.004
_RULE_BUDGET_S = 0.2


def _slow_rule(monkeypatch: pytest.MonkeyPatch, pattern: str) -> Counter[str]:
    """Make every match of `pattern` cost `_RULE_COST_S`, well under the limit on one line, and
    count the matches of each pattern."""
    monkeypatch.setattr(patterns, "RULE_BUDGET_S", _RULE_BUDGET_S)
    calls: Counter[str] = Counter()
    real = patterns.search

    def counted(compiled: Any, text: str) -> bool:
        calls[compiled.pattern] += 1
        if compiled.pattern == pattern:
            time.sleep(_RULE_COST_S)
        return real(compiled, text)

    monkeypatch.setattr(patterns, "search", counted)
    return calls


# The budget is spent after this many matches at the latest.
_MOST_CALLS = int(_RULE_BUDGET_S / _RULE_COST_S) + 1


async def test_a_rule_slow_on_every_line_is_stopped_by_its_budget(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = env.fake.add("app")
    other = env.fake.add("other")
    await env.run(T0)
    pattern = "never in these lines"
    slow = await env.insert(schema.ignore_rules, kind="regex", value=pattern, created_ms=T0)
    await env.insert(schema.ignore_rules, kind="regex", value="(?i)deprecated", created_ms=T0)
    calls = _slow_rule(monkeypatch, pattern)
    lines = [err(f"job {n} " + "ab" * 300) for n in range(150)]
    env.fake.log(app, lines)
    env.fake.log(other, [*lines[:50], warn("call to deprecated api v2")])
    s = await env.run(T0 + 5 * MIN)
    assert s.errors == ()
    # Under the limit on every line, it is still stopped once the budget is spent, other
    # streams included, while the other rule goes on applying.
    assert 1 < calls[pattern] <= _MOST_CALLS
    assert s.known_or_ignored == 1
    [rule] = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id == slow)
    assert rule.problem == "This pattern took too long on a log line and was passed over."


async def test_a_rule_that_matches_slowly_is_stopped_by_its_budget(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = env.fake.add("app")
    other = env.fake.add("other")
    await env.run(T0)
    pattern = "done"
    slow = await env.insert(schema.ignore_rules, kind="regex", value=pattern, created_ms=T0)
    await env.insert(schema.ignore_rules, kind="regex", value="(?i)deprecated", created_ms=T0)
    calls = _slow_rule(monkeypatch, pattern)
    lines = [err(f"job {n} " + "ab" * 500 + " done") for n in range(150)]
    env.fake.log(app, lines)
    env.fake.log(other, [*lines[:50], warn("call to deprecated api v2")])
    s = await env.run(T0 + 5 * MIN)
    assert s.errors == ()
    # A match costs the run as much as a miss, so a rule that matches is stopped all the same.
    assert 1 < calls[pattern] <= _MOST_CALLS
    # The lines it matched before the budget ran out were ignored; the rest were not.
    assert s.new_issues == 2
    assert not any("deprecated" in i.title for i in await env.issues())
    [rule] = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id == slow)
    assert rule.problem == "This pattern took too long on a log line and was passed over."


async def test_first_pass_over_an_old_container_records_no_change(env: Env) -> None:
    env.fake.add("app", created=docker_ts((T0 - 30 * DAY) * 1_000_000), lines=[err("job 4 failed")])
    await env.run(T0)
    assert await env.changes() == []
    # The container is still watched: its stream and its problem are recorded.
    assert (await env.stream("app")).gone is False
    assert len(await env.issues()) == 1


async def test_first_pass_over_a_new_container_records_its_creation_time(env: Env) -> None:
    env.fake.add("app", created=docker_ts((T0 - MIN) * 1_000_000), lines=[err("job 4 failed")])
    await env.run(T0)
    [change] = await env.changes()
    assert (change.kind, change.at_ms) == ("created", T0 - MIN)


async def test_recreated_container_is_the_same_stream_and_records_a_change(env: Env) -> None:
    old = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.remove(old)
    new = env.fake.add(
        "app", image_id="sha256:" + "cd" * 32, created=docker_ts((T0 + 2 * MIN) * 1_000_000)
    )
    env.fake.log(new, [err("job 5 failed")], at_ms=T0 + 3 * MIN)
    s = await env.run(T0 + 5 * MIN)
    [stream] = await env.streams()
    assert len(await env.streams()) == 1
    # The first sighting's container says it was made after the pass, so the pass's time stands.
    assert [(c.kind, c.at_ms) for c in await env.changes()] == [
        ("created", T0),
        ("image_changed", T0 + 2 * MIN),
    ]
    assert (stream.container_id, stream.image_id, stream.gone) == (new.id, new.image_id, False)
    [issue] = await env.issues()
    assert (issue.count, s.new_issues) == (2, 0)
    await env.run(T0 + 10 * MIN)
    assert len(await env.changes()) == 2


async def test_a_removed_container_is_gone_and_its_issues_resolve_after_the_quiet_day(
    env: Env,
) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.remove(app)
    await env.run(T0 + 5 * MIN)
    assert (await env.stream("app")).gone
    assert (await env.issue(fp_of("ERROR job 4 failed", env))).status == "untriaged"
    await env.run(T0 + DAY)
    assert (await env.issue(fp_of("ERROR job 4 failed", env))).status == "resolved"


def fp_of(text: str, env: Env, stream: str = "app") -> str:
    return fingerprint(env.source_id, stream, template(text))


async def test_log_issue_resolves_after_24_quiet_hours_and_returns(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    key = fp_of("ERROR job 4 failed", env)
    await env.run(T0 + H)
    assert (await env.issue(key)).status == "untriaged"
    await env.run(T0 + DAY - MIN)
    assert (await env.issue(key)).status == "untriaged"
    await env.run(T0 + DAY)
    resolved = await env.issue(key)
    assert (resolved.status, resolved.resolved_ms) == ("resolved", T0 + DAY)
    env.fake.log(app, [err("job 9 failed")], at_ms=T0 + DAY + MIN)
    s = await env.run(T0 + DAY + 5 * MIN)
    returned = await env.issue(key)
    assert (returned.status, returned.count, s.new_issues) == ("untriaged", 2, 1)
    assert returned.episode_started_ms == T0 + DAY + 5 * MIN
    assert await env.events(returned.id) == ["created", "resolved", "returned"]


async def _hourly_issue(env: Env, severity: str) -> tuple[FakeContainer, str, int]:
    """An error logged once an hour for eight hours, set to `severity`, as of the last pass."""
    app = env.fake.add("app")
    key = fp_of("ERROR job 4 failed", env)
    last = T0
    for hour in range(8):
        last = T0 + hour * H
        env.fake.log(app, [err("job 4 failed")], at_ms=last - MIN)
        await env.run(last)
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.key == key)
            .values(status="open", severity=severity)
        )
    return app, key, last


async def test_a_frequent_digest_issue_resolves_after_three_quiet_hours(env: Env) -> None:
    _, key, last = await _hourly_issue(env, "digest")
    await env.run(last + 2 * H)
    assert (await env.issue(key)).status == "open"
    await env.run(last + 3 * H)
    resolved = await env.issue(key)
    assert (resolved.status, resolved.resolved_ms) == ("resolved", last + 3 * H)
    assert (await env.events(resolved.id))[-1] == "resolved"


async def test_an_alert_issue_still_waits_the_full_day(env: Env) -> None:
    _, key, last = await _hourly_issue(env, "alert")
    await env.run(last + 3 * H)
    assert (await env.issue(key)).status == "open"
    await env.run(last + DAY - H)
    assert (await env.issue(key)).status == "open"
    await env.run(last + DAY)
    assert (await env.issue(key)).status == "resolved"


async def test_a_day_and_night_digest_issue_stays_open_across_its_night(env: Env) -> None:
    base = (T0 // DAY + 1) * DAY
    app = env.fake.add("app")
    key = fp_of("ERROR job 4 failed", env)
    last = base
    for day in range(3):
        for hour in range(8, 21):
            last = base + day * DAY + hour * H
            env.fake.log(app, [err("job 4 failed")], at_ms=last - MIN)
            await env.run(last)
            if (day, hour) == (0, 8):
                async with env.engine.begin() as conn:
                    await conn.execute(
                        sa.update(schema.issues)
                        .where(schema.issues.c.key == key)
                        .values(status="open", severity="digest")
                    )
    await env.run(last + 12 * H)
    assert (await env.issue(key)).status == "open"
    await env.run(last + 13 * H)
    assert (await env.issue(key)).status == "resolved"


async def test_a_read_cut_short_does_not_resolve_an_issue_by_its_rhythm(env: Env) -> None:
    app, key, last = await _hourly_issue(env, "digest")
    await env.setting("pipeline.max_events_per_stream", 20)
    # The hub was down for four hours while the stream logged other lines; the read after it
    # stops at the cap, hours before now, and says nothing about the hourly error.
    for second in range(1, 101):
        env.fake.stamp(app, last + MIN + second * 1000, info("heartbeat"))
    s = await env.run(last + 4 * H)
    assert s.truncated_streams == 1
    assert (await env.issue(key)).status == "open"


async def test_a_gone_streams_digest_issue_uses_its_rhythm(env: Env) -> None:
    app, key, last = await _hourly_issue(env, "digest")
    env.fake.remove(app)
    await env.run(last + 2 * H)
    assert (await env.issue(key)).status == "open"
    await env.run(last + 3 * H)
    assert (await env.issue(key)).status == "resolved"


async def test_lines_written_before_the_owner_resolved_do_not_reopen_it(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    key = fp_of("ERROR job 4 failed", env)
    # Written before the owner marked it resolved, and read only by the next run.
    env.fake.stamp(app, T0 + MIN, err("job 5 failed"))
    async with env.engine.begin() as conn:
        assert await actions.resolve(conn, (await env.issue(key)).id, T0 + 2 * MIN)
    s = await env.run(T0 + 5 * MIN)
    resolved = await env.issue(key)
    assert (resolved.status, resolved.count, resolved.resolved_ms) == ("resolved", 1, T0 + 2 * MIN)
    assert (s.known_or_ignored, s.new_issues) == (1, 0)
    # Its one stale line raised nothing new.
    assert (s.candidates, s.ignored_events, s.known_events) == (1, 0, 1)
    env.fake.stamp(app, T0 + 6 * MIN, err("job 6 failed"))
    s = await env.run(T0 + 10 * MIN)
    returned = await env.issue(key)
    assert (returned.status, s.new_issues) == ("untriaged", 1)
    assert await env.events(returned.id) == ["created", "resolved", "returned"]


async def test_a_spike_against_the_baseline_escalates(env: Env) -> None:
    app = env.fake.add("app")
    # One a hour for six hours makes a baseline of one an hour.
    for hour in range(6, 0, -1):
        env.fake.stamp(app, T0 - hour * H, err("job 4 failed"))
    await env.run(T0 - 30 * MIN)
    key = fp_of("ERROR job 4 failed", env)
    # The five earlier hours already make a baseline of one an hour.
    assert (await env.issue(key)).baseline_per_hour == 1.0
    env.fake.log(app, [err(f"job {n} failed") for n in range(12)], at_ms=T0)
    await env.run(T0 + MIN)
    worse = await env.issue(key)
    assert (worse.status, worse.baseline_per_hour, worse.escalated_ms) == ("worse", 1.0, T0 + MIN)
    assert await env.events(worse.id) == ["created", "escalated"]
    hours = await env.rows(schema.issue_hours, schema.issue_hours.c.issue_id == worse.id)
    assert sum(h.count for h in hours) == 18 and len(hours) == 7


async def test_restart_loop_is_a_hard_rule_observation_and_clears_after_two_runs(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    app.restart_count = 3
    s = await env.run(T0 + 5 * MIN)
    loop = await env.issue("obs:restart_loop")
    assert (loop.kind, loop.hard_rule, loop.status, s.new_issues) == (
        "observation",
        True,
        # A hard rule alerts with its template's words when no model is set up.
        "open",
        1,
    )
    assert (loop.severity, loop.verdict["by"]) == ("alert", "template")
    assert loop.stream_id == (await env.stream("app")).id
    await env.run(T0 + 10 * MIN)
    assert (await env.issue("obs:restart_loop")).status == "open"
    await env.run(T0 + 15 * MIN)
    cleared = await env.issue("obs:restart_loop")
    assert cleared.status == "resolved"
    assert await env.events(cleared.id) == ["created", "verdict", "resolved"]


async def test_remote_host_observations(
    env: Env, agent_server: tuple[FakeDocker, str, int, str, str]
) -> None:
    fake, address, port, cert_pem, token = agent_server
    async with env.engine.begin() as conn:
        host_id, _ = await store.add_pending_host(conn, BOX, "media-box", port, T0 - 10 * DAY)
        await put_secret(conn, BOX, store.agent_token_name(host_id), token, T0 - 10 * DAY)
        await store.pin_host(conn, host_id, address, cert_pem, T0 - 10 * DAY)
    app = FakeContainer(id="ef" * 32, name="app")
    fake.add(app)
    source = connect_agent(address, port, cert_pem, token)
    try:
        await run_once(env.engine, {host_id: source}, now_ms=T0, box=BOX)
        app.restart_count = 3
        s = await run_once(env.engine, {host_id: source}, now_ms=T0 + 5 * MIN, box=BOX)
    finally:
        await source.aclose()
    assert s.errors == ()
    loop = await env.issue("obs:restart_loop")
    assert (loop.source_id, loop.hard_rule, loop.status, loop.severity) == (
        host_id,
        True,
        "open",
        "alert",
    )
    [stream] = await env.streams()
    assert (stream.source_id, stream.name, loop.stream_id) == (host_id, "app", stream.id)


async def test_unhealthy_only_after_five_minutes(env: Env) -> None:
    env.fake.add("app", health="unhealthy")
    for minutes in (0, 2, 4):
        await env.run(T0 + minutes * MIN)
        assert "obs:unhealthy" not in await env.issue_keys()
    await env.run(T0 + 5 * MIN)
    unhealthy = await env.issue("obs:unhealthy")
    assert (unhealthy.hard_rule, unhealthy.status) == (True, "open")


async def test_exit_code_and_oom_observations(env: Env) -> None:
    env.fake.add("worker", status="exited", exit_code=1, finished_at=docker_ts(T0 * 1_000_000))
    env.fake.add(
        "db",
        status="exited",
        exit_code=137,
        oom_killed=True,
        finished_at=docker_ts((T0 - MIN) * 1_000_000),
    )
    await env.run(T0)
    issues = await env.issues()
    streams = {s.id: s.key for s in await env.streams()}
    found = sorted((streams[i.stream_id], i.key, i.hard_rule) for i in issues)
    assert found == [
        ("db", "obs:exited", False),
        ("db", "obs:oom_killed", True),
        ("worker", "obs:exited", False),
    ]
    # The same stop is not a second kill: the observation clears while the exit stays.
    await env.run(T0 + 5 * MIN)
    await env.run(T0 + 10 * MIN)
    status = {(streams[i.stream_id], i.key): (i.status, i.count) for i in await env.issues()}
    assert status[("db", "obs:oom_killed")] == ("resolved", 1)
    # Seen on three passes, the exit is still one episode.
    assert status[("db", "obs:exited")] == ("untriaged", 1)


async def spells(env: Env, issue_id: int) -> list[tuple[int, int, bool]]:
    table = schema.observation_spells
    rows = await env.rows(table, table.c.issue_id == issue_id)
    return [(r.started_ms - T0, r.last_seen_ms - T0, r.open) for r in rows]


async def test_an_observation_counts_its_episodes_and_flaps_when_they_keep_coming(
    env: Env,
) -> None:
    worker = env.fake.add(
        "worker", status="exited", exit_code=1, finished_at=docker_ts(T0 * 1_000_000)
    )
    await env.run(T0)
    await env.run(T0 + 5 * MIN)
    exited = await env.issue("obs:exited")
    assert (exited.count, exited.flapping) == (1, False)
    assert await spells(env, exited.id) == [(0, 5 * MIN, True)]
    # Running again for one pass ends the episode, though not yet the issue.
    for minutes, status in ((10, "running"), (15, "exited"), (20, "running"), (25, "running")):
        worker.status = status
        await env.run(T0 + minutes * MIN)
    exited = await env.issue("obs:exited")
    assert (exited.count, exited.status) == (2, "resolved")
    for minutes, status in ((30, "exited"), (35, "running"), (40, "exited")):
        worker.status = status
        await env.run(T0 + minutes * MIN)
    exited = await env.issue("obs:exited")
    assert (exited.count, exited.flapping) == (4, True)
    assert await spells(env, exited.id) == [
        (0, 5 * MIN, False),
        (15 * MIN, 15 * MIN, False),
        (30 * MIN, 30 * MIN, False),
        (40 * MIN, 40 * MIN, True),
    ]
    assert (await env.events(exited.id)).count("flapping") == 1


async def test_a_kill_seen_again_is_one_more_event_with_no_length(env: Env) -> None:
    db = env.fake.add(
        "db",
        status="exited",
        exit_code=137,
        oom_killed=True,
        finished_at=docker_ts((T0 - MIN) * 1_000_000),
    )
    await env.run(T0)
    db.finished_at = docker_ts((T0 + 2 * MIN) * 1_000_000)
    await env.run(T0 + 5 * MIN)
    killed = await env.issue("obs:oom_killed")
    assert killed.count == 2
    assert await spells(env, killed.id) == [(0, 0, False), (5 * MIN, 5 * MIN, False)]


async def test_flood_is_truncated_bounded_and_observed(env: Env) -> None:
    env.fake.add("chatty", lines=[info(f"tick {i}") for i in range(120_000)])
    s = await run_once(env.engine, env.sources, now_ms=T0, box=BOX)
    assert s.truncated_streams == 1 and s.events_read == 50_000
    assert "obs:flood" in await env.issue_keys()
    s2 = await run_once(env.engine, env.sources, now_ms=T0 + 300_000, box=BOX)
    assert s2.events_read == 50_000
    [served] = await env.rows(schema.patterns)
    assert served.count == 100_000
    s3 = await env.run(T0 + 10 * MIN)
    assert (s3.events_read, s3.truncated_streams) == (20_000, 0)


@pytest.mark.alone
async def test_the_hub_answers_its_health_check_while_a_capped_batch_is_worked_on(
    env: Env, client: AsyncClient
) -> None:
    words = ("upstream", "cache", "retrying", "request", "session", "miss", "value", "served")
    env.fake.add(
        "chatty",
        lines=[
            info(" ".join(words[(i * k) % len(words)] for k in range(1, 16)) + f" id={i}")
            for i in range(50_000)
        ],
    )
    run = asyncio.create_task(env.run(T0))
    slowest, answers = 0.0, 0
    while not run.done():
        # Timed across the pause as well, so that a stall between two checks counts too.
        started = time.perf_counter()
        response = await client.get("/api/health")
        assert response.status_code == 200
        answers += 1
        await asyncio.sleep(0.05)
        slowest = max(slowest, time.perf_counter() - started - 0.05)
    assert (await run).events_read == 50_000
    # Docker's health check gives up after three seconds; a stall of that order failed it, while a
    # shared CI runner can take just over one second for a single answer.
    assert answers > 5 and slowest < 2.0


async def test_catching_up_on_a_long_stretch_of_log_is_not_a_flood(env: Env) -> None:
    await env.setting("pipeline.max_events_per_stream", 100)
    chatty = env.fake.add("chatty")
    # One line a minute for the last 16 hours: more than the cap, but spread over far longer
    # than one interval between runs.
    for minute in range(16 * 60, 0, -1):
        env.fake.stamp(chatty, T0 - minute * MIN, info(f"tick {minute}"))
    s = await env.run(T0)
    assert (s.truncated_streams, s.events_read) == (1, 100)
    assert "obs:flood" not in await env.issue_keys()


async def test_a_flood_within_one_interval_is_still_a_flood(env: Env) -> None:
    await env.setting("pipeline.max_events_per_stream", 100)
    chatty = env.fake.add("chatty")
    for second in range(200):
        env.fake.stamp(chatty, T0 - 4 * MIN + second * 1000, info(f"tick {second}"))
    s = await env.run(T0)
    assert s.truncated_streams == 1
    assert "obs:flood" in await env.issue_keys()


async def test_a_stream_still_catching_up_is_not_called_silent(env: Env) -> None:
    await env.setting("pipeline.first_read_hours", 100)
    steady = env.fake.add("steady")
    for hour in range(72, 0, -1):
        env.fake.stamp(steady, T0 - hour * H, info("heartbeat"))
    await env.run(T0)
    # The hub was down for four hours while the stream logged a line a second; the first read
    # after it reaches only the start of that stretch, hours before now.
    for second in range(1, 2001):
        env.fake.stamp(steady, T0 + MIN + second * 1000, info("heartbeat"))
    await env.setting("pipeline.max_events_per_stream", 1000)
    s = await env.run(T0 + 4 * H)
    assert s.truncated_streams == 1
    assert {"obs:silent", "obs:flood"}.isdisjoint(await env.issue_keys())


async def test_new_issues_beyond_the_cap_are_counted_not_created(env: Env) -> None:
    await env.setting("pipeline.max_new_issues_per_stream_run", 5)
    app = env.fake.add(
        "app", lines=[warn(f"could not match file {chr(97 + n) * 3}") for n in range(20)]
    )
    s = await env.run(T0)
    logs = [i for i in await env.issues() if i.kind == "log"]
    assert len(logs) == 5
    # A first read goes back over a day's log, so what it cannot record is counted, not raised.
    assert "obs:too_many_problems" not in await env.issue_keys()
    assert s.new_issues == 5 and s.candidates == 20 and s.problems_not_recorded == 15
    # Known issues are still counted on the next run, and new ones are again capped.
    env.fake.log(app, [warn("could not match file aaa"), warn("could not match file zzz")])
    s = await env.run(T0 + 5 * MIN)
    assert len([i for i in await env.issues() if i.kind == "log"]) == 6
    assert (await env.issue(fp_of("WARNING could not match file aaa", env))).count == 2


async def test_too_many_problems_still_says_container(env: Env) -> None:
    await env.setting("pipeline.max_new_issues_per_stream_run", 5)
    app = env.fake.add("app", lines=[info("started")])
    await env.run(T0)
    env.fake.log(app, [warn(f"could not match file {chr(97 + n) * 3}") for n in range(20)])
    await env.run(T0 + 5 * MIN)
    observation = await env.issue("obs:too_many_problems")
    assert observation.title == "The container logs too many distinct problems"
    assert observation.stream_id == (await env.stream("app")).id
    [detail] = await env.samples(observation.id, "first")
    assert detail == (
        "A run records at most 5 new issues for one container; 15 more distinct problems were "
        "counted in this run but not recorded."
    )
    one = _too_many_problems(PipelineSettings(max_new_issues_per_stream_run=5), 1, "log")
    assert one.detail == (
        "A run records at most 5 new issues for one log; 1 more distinct problem was counted in "
        "this run but not recorded."
    )


async def test_pattern_rows_beyond_the_cap_are_counted_in_one_overflow_row(env: Env) -> None:
    await env.setting("pipeline.max_patterns_per_stream", 100)
    app = env.fake.add(
        "app", lines=[info(f"served {chr(97 + n // 26)}{chr(97 + n % 26)}x") for n in range(300)]
    )
    s = await env.run(T0)
    assert s.events_read == 300
    rows = await env.rows(schema.patterns)
    overflow = [r for r in rows if r.fingerprint == "overflow"]
    assert len(rows) == 101 and len(overflow) == 1 and overflow[0].count == 200
    # A known pattern keeps counting; a new one past the cap goes to the overflow row.
    env.fake.log(app, [info("served aax"), info("served zzzz")])
    await env.run(T0 + 5 * MIN)
    counted = {r.fingerprint: r.count for r in await env.rows(schema.patterns)}
    assert len(counted) == 101 and counted["overflow"] == 201
    assert counted[fingerprint(env.source_id, "app", "INFO served aax")] == 2


async def test_an_issue_seen_once_stores_its_line_once(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    [issue] = await env.issues()
    assert await env.samples(issue.id, "first") == ["ERROR job 4 failed"]
    assert await env.samples(issue.id, "recent") == []


async def test_a_stored_sample_is_capped(env: Env) -> None:
    await env.setting("pipeline.max_line_bytes", 65_536)
    env.fake.add("app", lines=[err("dump " + "x" * 30_000)])
    await env.run(T0)
    [issue] = await env.issues()
    [sample] = await env.samples(issue.id, "first")
    assert len(sample.encode()) <= 8192 + len("…[truncated]".encode())
    assert sample.startswith("ERROR dump x") and sample.endswith("…[truncated]")


class FailsAfterListing:
    """Docker answers the listing, then refuses every connection after it."""

    def __init__(self, inner: DockerSource, fake: FakeHost, failure: TransportFailure) -> None:
        self.inner, self.fake, self.failure, self.fetched = inner, fake, failure, 0

    async def list_streams(self) -> list[StreamInfo]:
        listed = await self.inner.list_streams()
        self.fake.fail(self.failure)
        return listed

    async def health(self) -> list[Observation]:
        return []

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        self.fetched += 1
        return await self.inner.fetch_logs(stream, **kwargs)

    async def read_logs(self, container_id: str, **kwargs: Any) -> LogRead:
        raise AssertionError("a pass never reads logs on demand")

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.mark.parametrize("failure", ["refuse", "connect_timeout", "permission_denied"])
async def test_a_connection_lost_mid_pass_stops_the_source_and_marks_it_unreachable(
    env: Env, failure: TransportFailure
) -> None:
    for name in ("one", "two", "three"):
        env.fake.add(name, lines=[err("job 4 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    source = FailsAfterListing(inner, env.fake, failure)
    s = await run_once(env.engine, {env.source_id: source}, now_ms=T0, box=BOX)
    assert source.fetched == 1
    [error] = s.errors
    [row] = await env.rows(schema.sources)
    assert row.unreachable_since_ms == T0 and row.last_error and row.last_error in error


async def test_a_returning_stream_is_back_though_an_earlier_stream_loses_the_connection(
    env: Env,
) -> None:
    env.fake.add("one", lines=[err("job 4 failed")])
    env.fake.add("app", lines=[err("job 5 failed")])
    await env.run(T0)
    app = await env.stream("app")
    rule = await env.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=app.id,
        value="timeout",
        created_ms=T0 - 40 * DAY,
    )
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams)
            .where(schema.streams.c.id == app.id)
            .values(gone=True, last_listed_ms=T0 - 40 * DAY)
        )
    await run_producers(env.engine, T0, [FORGETTING])
    [offered] = await env.rows(schema.suggestions)
    assert offered.dedupe_key == f"stream:{app.id}"
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    source = FailsAfterListing(inner, env.fake, "refuse")
    later = T0 + 5 * MIN
    await run_once(env.engine, {env.source_id: source}, now_ms=later, box=BOX)
    assert source.fetched == 1
    back = await env.stream("app")
    assert (back.gone, back.last_listed_ms) == (False, later)
    [held] = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id == rule)
    assert held.counted_from_ms == later
    assert (await FORGETTING(env.engine, later)).proposed == []
    decided = await accept(env.engine, offered.id, offered.revision, later)
    assert decided.outcome is Outcome.NOT_APPLICABLE
    assert [r.id for r in await env.rows(schema.ignore_rules)] == [rule]


class OneStuckStream:
    """Docker answers, but reading one container's log fails on every pass, as a read that
    times out or a reply cut short does."""

    def __init__(self, inner: DockerSource, stuck: str, error: httpx.TransportError) -> None:
        self.inner, self.stuck, self.error = inner, stuck, error
        self.read: list[str] = []

    async def list_streams(self) -> list[StreamInfo]:
        return await self.inner.list_streams()

    async def health(self) -> list[Observation]:
        return []

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        self.read.append(stream.key)
        if stream.key == self.stuck:
            raise self.inner._unreachable(self.error)
        return await self.inner.fetch_logs(stream, **kwargs)

    async def read_logs(self, container_id: str, **kwargs: Any) -> LogRead:
        raise AssertionError("a pass never reads logs on demand")

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("timed out"),
        httpx.ReadError("connection reset"),
        httpx.RemoteProtocolError("peer closed the connection"),
    ],
    ids=["read time-out", "read error", "broken reply"],
)
async def test_one_stream_that_cannot_be_read_leaves_the_others_read_on_every_pass(
    env: Env, error: httpx.TransportError
) -> None:
    for name in ("slow", "web", "db"):
        env.fake.add(name, lines=[err(f"job failed on {name}")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    source = OneStuckStream(inner, "slow", error)
    for k in range(3):
        source.read.clear()
        if k:
            for name in ("web", "db"):
                container = next(c for c in env.fake.docker.containers.values() if c.name == name)
                env.fake.log(container, [err(f"job failed on {name}")], at_ms=T0 + k * 5 * MIN)
        s = await run_once(env.engine, {env.source_id: source}, now_ms=T0 + k * 5 * MIN, box=BOX)
        assert source.read == ["slow", "web", "db"]
        assert s.events_read == 2
        [stream_error] = s.errors
        assert stream_error.startswith("local, slow: ")
    slow = await env.stream("slow")
    assert slow.checkpoint is None and slow.last_error and slow.last_error in stream_error
    [row] = await env.rows(schema.sources)
    assert row.unreachable_since_ms is None
    logs = [i for i in await env.issues() if i.kind == "log"]
    assert sorted(i.count for i in logs) == [3, 3]


async def test_unreachable_source_is_recorded_then_observed_then_recovers_without_loss(
    env: Env,
) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.fail("refuse")
    s = await env.run(T0 + 5 * MIN)
    assert s.errors and "obs:unreachable" not in await env.issue_keys()
    [source] = await env.rows(schema.sources)
    assert source.unreachable_since_ms == T0 + 5 * MIN
    assert "Nothing accepted the connection" in source.last_error
    assert source.last_error in s.errors[0]
    env.fake.log(app, [err("disk almost full")], at_ms=T0 + 10 * MIN)
    await env.run(T0 + 16 * MIN)
    unreachable = await env.issue("obs:unreachable")
    assert (unreachable.stream_id, unreachable.hard_rule) == (None, True)
    assert unreachable.title == "The host cannot be reached"
    # No information is not quiet: a day without the source resolves none of its issues.
    await env.run(T0 + DAY + MIN)
    assert (await env.issue(fp_of("ERROR job 4 failed", env))).status == "untriaged"
    # A day out of reach is one episode of it, however many passes found it so.
    unreachable = await env.issue("obs:unreachable")
    assert unreachable.count == 1
    assert await spells(env, unreachable.id) == [(16 * MIN, DAY + MIN, True)]

    env.fake.fail(None)
    s = await env.run(T0 + DAY + 5 * MIN)
    assert (s.errors, s.events_read, s.new_issues) == ((), 1, 1)
    [source] = await env.rows(schema.sources)
    assert (source.unreachable_since_ms, source.last_error) == (None, None)
    assert source.last_ok_ms == T0 + DAY + 5 * MIN
    assert (await env.issue("obs:unreachable")).status == "open"
    s = await env.run(T0 + DAY + 10 * MIN)
    assert s.events_read == 0
    assert (await env.issue("obs:unreachable")).status == "resolved"
    assert (await env.issue(fp_of("ERROR disk almost full", env))).count == 1


async def test_each_period_out_of_reach_is_kept_from_its_first_failed_read_to_its_return(
    env: Env,
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    assert await env.rows(schema.outages) == []
    env.fake.fail("refuse")
    await env.run(T0 + 5 * MIN)
    await env.run(T0 + 10 * MIN)
    await env.run(T0 + 20 * MIN)
    periods = [(o.start_ms, o.end_ms) for o in await env.rows(schema.outages)]
    assert periods == [(T0 + 5 * MIN, None)]
    env.fake.fail(None)
    await env.run(T0 + 25 * MIN)
    await env.run(T0 + 30 * MIN)
    env.fake.fail("refuse")
    await env.run(T0 + 35 * MIN)
    periods = [(o.start_ms, o.end_ms) for o in await env.rows(schema.outages)]
    assert periods == [(T0 + 5 * MIN, T0 + 25 * MIN), (T0 + 35 * MIN, None)]


class BrokenStream:
    """A source that fails to read one stream's logs, with log text in the error it raises."""

    def __init__(self, inner: DockerSource, broken: str) -> None:
        self.inner = inner
        self.broken = broken

    async def list_streams(self) -> list[StreamInfo]:
        return await self.inner.list_streams()

    async def health(self) -> list[Observation]:
        return []

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        if stream.key == self.broken:
            raise RuntimeError('unparsable line: password="hunter2-very-secret"')
        return await self.inner.fetch_logs(stream, **kwargs)

    async def read_logs(self, container_id: str, **kwargs: Any) -> LogRead:
        raise AssertionError("a pass never reads logs on demand")

    async def aclose(self) -> None:
        await self.inner.aclose()


async def test_one_failing_stream_does_not_stop_the_others(env: Env) -> None:
    env.fake.add("bad", lines=[err("job 4 failed")])
    env.fake.add("good", lines=[err("job 5 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    sources: Mapping[int, Source] = {env.source_id: BrokenStream(inner, "bad")}
    s = await run_once(env.engine, sources, now_ms=T0, box=BOX)
    assert (s.events_read, s.new_issues) == (1, 1)
    [error] = s.errors
    assert "bad" in error and "hunter2" not in error
    bad, good = await env.stream("bad"), await env.stream("good")
    assert bad.last_error and "hunter2" not in bad.last_error and bad.last_error in error
    assert (bad.checkpoint, good.last_error) == (None, None)
    assert good.checkpoint is not None
    s = await env.run(T0 + 5 * MIN)
    assert (s.errors, s.events_read) == ((), 1)
    recovered = await env.stream("bad")
    assert recovered.last_error is None and recovered.checkpoint is not None
    # A stream already known keeps its place when it fails again, and reads nothing twice.
    s = await run_once(env.engine, sources, now_ms=T0 + 10 * MIN, box=BOX)
    failed = await env.stream("bad")
    assert (failed.checkpoint, len(s.errors)) == (recovered.checkpoint, 1)
    assert failed.last_error == bad.last_error


async def test_a_gone_stream_listed_again_is_back_though_its_read_fails(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    app = await env.stream("app")
    rule = await env.insert(
        schema.ignore_rules,
        kind="regex",
        stream_id=app.id,
        value="timeout",
        created_ms=T0 - 40 * DAY,
    )
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams)
            .where(schema.streams.c.id == app.id)
            .values(gone=True, last_listed_ms=T0 - 40 * DAY)
        )
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    later = T0 + 5 * MIN
    s = await run_once(
        env.engine, {env.source_id: BrokenStream(inner, "app")}, now_ms=later, box=BOX
    )
    assert len(s.errors) == 1
    back = await env.stream("app")
    assert (back.gone, back.last_listed_ms) == (False, later)
    [held] = await env.rows(schema.ignore_rules, schema.ignore_rules.c.id == rule)
    assert held.counted_from_ms == later
    assert (await FORGETTING(env.engine, later)).proposed == []


async def unread(env: Env) -> None:
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.sources).values(
                first_read_ms=None,
                first_look_ms=None,
                first_reached_ms=None,
                first_checked_ms=None,
            )
        )


async def test_a_first_read_lasts_two_passes_and_what_it_finds_is_baseline(env: Env) -> None:
    await unread(env)
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    [source] = await env.rows(schema.sources)
    # Reached, and still being read for the first time.
    assert (source.first_reached_ms, source.first_read_ms) == (T0, None)
    env.fake.log(app, [err("cache cold")], at_ms=T0 + MIN)
    await env.run(T0 + 5 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms == T0 + 5 * MIN
    env.fake.log(app, [err("job 5 failed"), err("disk almost full")], at_ms=T0 + 15 * MIN)
    await env.run(T0 + 20 * MIN)
    marked = {i.title: i.baseline for i in await env.issues()}
    assert marked == {
        "ERROR job <n> failed": True,
        "ERROR cache cold": True,
        "ERROR disk almost full": False,
    }


async def test_a_first_read_waits_for_checks_that_can_be_read(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await unread(env)
    env.fake.add("app")
    await env.run(T0)

    async def unreadable(self: Any) -> list[Any]:
        raise ChecksUnreadable("The checks could not be read.")

    with monkeypatch.context() as patched:
        patched.setattr(DockerSource, "health", unreadable)
        await env.run(T0 + 5 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms is None
    await env.run(T0 + 10 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms == T0 + 10 * MIN


async def test_a_first_read_needs_two_passes_that_read_the_checks(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As Home Assistant's checks are while it starts: an offline device found on the first pass
    that reads them is confirmed on the next, so both are part of the first read."""
    await unread(env)
    env.fake.add("app")

    async def unreadable(self: Any) -> list[Any]:
        raise ChecksUnreadable("The checks could not be read.")

    with monkeypatch.context() as patched:
        patched.setattr(DockerSource, "health", unreadable)
        await env.run(T0)
    await env.run(T0 + 5 * MIN)
    [source] = await env.rows(schema.sources)
    assert (source.first_checked_ms, source.first_read_ms) == (T0 + 5 * MIN, None)
    await env.run(T0 + 10 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms == T0 + 10 * MIN


async def test_a_first_read_ends_an_hour_on_even_while_the_source_is_lost(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await unread(env)
    env.fake.add("app")
    await env.run(T0)

    async def lost(self: Any) -> list[Any]:
        raise RuntimeError("connection refused")

    monkeypatch.setattr(DockerSource, "list_streams", lost)
    await env.run(T0 + 30 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms is None
    await env.run(T0 + 65 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms == T0 + 65 * MIN


async def test_an_agent_s_hello_does_not_begin_the_first_read(env: Env) -> None:
    await unread(env)
    async with env.engine.begin() as conn:
        await store.mark_reachable(conn, env.source_id, T0)
    [source] = await env.rows(schema.sources)
    assert (source.last_ok_ms, source.first_reached_ms, source.first_checked_ms) == (
        T0,
        None,
        None,
    )


async def test_a_first_read_ends_an_hour_after_the_source_was_first_reached(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await unread(env)
    env.fake.add("app")
    await env.run(T0)

    async def unreadable(self: Any) -> list[Any]:
        raise ChecksUnreadable("The checks could not be read.")

    monkeypatch.setattr(DockerSource, "health", unreadable)
    await env.run(T0 + 30 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms is None
    await env.run(T0 + 60 * MIN)
    [source] = await env.rows(schema.sources)
    assert source.first_read_ms == T0 + 60 * MIN


async def test_steady_stream_gone_quiet_is_observed_silent(env: Env) -> None:
    await env.setting("pipeline.first_read_hours", 100)
    steady = env.fake.add("steady")
    sporadic = env.fake.add("sporadic")
    for hour in range(72, 0, -1):
        env.fake.stamp(steady, T0 - hour * H, info("heartbeat"))
    for hour in range(10, 0, -1):
        env.fake.stamp(sporadic, T0 - hour * H, info("heartbeat"))
    await env.run(T0)
    await env.run(T0 + 1 * H)
    assert "obs:silent" not in await env.issue_keys()
    await env.run(T0 + 2 * H)
    silent = await env.issue("obs:silent")
    assert (silent.stream_id, silent.hard_rule) == ((await env.stream("steady")).id, False)
    hours = await env.rows(schema.stream_hours)
    assert sum(h.events for h in hours) == 82 and {h.candidates for h in hours} == {0}
    assert (await env.stream("steady")).last_event_ms == T0 - H
    env.fake.stamp(steady, T0 + 2 * H + MIN, info("heartbeat"))
    await env.run(T0 + 2 * H + 5 * MIN)
    await env.run(T0 + 2 * H + 10 * MIN)
    assert (await env.issue("obs:silent")).status == "resolved"


async def read_hours(env: Env, name: str) -> list[int]:
    stream = await env.stream(name)
    rows = await env.rows(
        schema.stream_read_hours, schema.stream_read_hours.c.stream_id == stream.id
    )
    return [r.hour_ms for r in rows]


async def test_a_whole_read_marks_the_hour_of_the_pass_once(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    hour = T0 - T0 % H
    assert await read_hours(env, "app") == [hour]
    await env.run(T0 + 5 * MIN)
    assert await read_hours(env, "app") == [hour]
    await env.run(T0 + H)
    assert await read_hours(env, "app") == [hour, hour + H]


async def test_a_whole_read_of_a_stream_with_no_new_lines_is_marked(env: Env) -> None:
    env.fake.add("quiet")
    s = await env.run(T0)
    assert s.events_read == 0
    assert await read_hours(env, "quiet") == [T0 - T0 % H]


async def test_a_read_cut_short_marks_no_hour(env: Env) -> None:
    await env.setting("pipeline.max_events_per_stream", 100)
    env.fake.add("chatty", lines=[info(f"tick {i}") for i in range(250)])
    s = await env.run(T0)
    assert s.truncated_streams == 1
    assert await read_hours(env, "chatty") == []
    await env.run(T0 + 5 * MIN)
    assert await read_hours(env, "chatty") == []
    s = await env.run(T0 + 10 * MIN)
    assert s.truncated_streams == 0
    assert await read_hours(env, "chatty") == [(T0 + 10 * MIN) - (T0 + 10 * MIN) % H]


async def test_a_failed_read_marks_no_hour(env: Env) -> None:
    env.fake.add("bad", lines=[err("job 4 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    sources: Mapping[int, Source] = {env.source_id: BrokenStream(inner, "bad")}
    s = await run_once(env.engine, sources, now_ms=T0, box=BOX)
    assert len(s.errors) == 1
    assert await read_hours(env, "bad") == []


async def test_a_stream_that_is_not_read_marks_no_hour(env: Env) -> None:
    env.fake.add("ignored", lines=[err("job 4 failed")], labels={"panoptes.ignore": "true"})
    await env.run(T0)
    assert await read_hours(env, "ignored") == []


async def test_a_silence_longer_than_the_runs_period_stays_observed(env: Env) -> None:
    await env.setting("pipeline.first_read_hours", 100)
    await env.setting("pipeline.keep_runs_days", 7)
    steady = env.fake.add("steady")
    for hour in range(72, 0, -1):
        env.fake.stamp(steady, T0 - hour * H, info("heartbeat"))
    await env.run(T0)
    await env.run(T0 + 2 * H)
    assert (await env.issue("obs:silent")).status != "resolved"
    later = T0 + 10 * 24 * H
    await housekeep(env.engine, later)
    # The hours before the silence are all older than the period, and all kept.
    assert sum(h.events for h in await env.rows(schema.stream_hours)) == 72
    await env.run(later)
    assert (await env.issue("obs:silent")).status != "resolved"


async def test_run_row_matches_the_summary(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed"), info("request served")])
    env.fake.add("chatty", lines=[info(f"tick {i}") for i in range(30)])
    await env.setting("pipeline.max_events_per_stream", 20)
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    s = await run_once(env.engine, {env.source_id: BrokenStream(inner, "app")}, now_ms=T0, box=BOX)
    [run] = await env.rows(schema.runs)
    assert (run.id, run.started_ms, run.finished_ms) == (s.run_id, s.started_ms, s.finished_ms)
    assert s.started_ms == T0 and s.finished_ms >= T0
    assert (
        run.events_read,
        run.candidates,
        run.patterns,
        run.known_or_ignored,
        run.new_issues,
        run.truncated_streams,
    ) == (
        s.events_read,
        s.candidates,
        s.patterns,
        s.known_or_ignored,
        s.new_issues,
        s.truncated_streams,
    )
    assert (s.events_read, s.truncated_streams, len(s.errors)) == (20, 1, 1)
    assert run.error == s.errors[0]
    s2 = await env.run(T0 + 5 * MIN)
    [_, second] = await env.rows(schema.runs)
    assert s.run_id is not None
    assert (second.id, second.error, s2.run_id) == (s.run_id + 1, None, s.run_id + 1)


async def test_a_disabled_or_unknown_source_is_not_read(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.sources).values(enabled=False))
    inner = env.sources[env.source_id]
    s = await run_once(
        env.engine, {env.source_id: inner, env.source_id + 1: inner}, now_ms=T0, box=BOX
    )
    assert counts(s) == (0, 0, 0, 0, 0) and s.errors == ()
    assert await env.streams() == []


async def test_an_ignored_container_is_listed_but_neither_read_nor_observed(env: Env) -> None:
    env.fake.add(
        "quiet",
        lines=[err("job 4 failed")],
        labels={"panoptes.ignore": "true"},
        status="exited",
        exit_code=1,
    )
    env.fake.add("nologs", lines=[err("job 5 failed")], log_driver="syslog")
    s = await env.run(T0)
    assert (s.events_read, await env.issues()) == (0, [])
    assert {(st.key, st.ignored, st.logs_available) for st in await env.streams()} == {
        ("quiet", True, True),
        ("nologs", False, False),
    }


async def test_recent_samples_are_kept_across_runs(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 1 failed")])
    await env.run(T0)
    for n in range(2, 6):
        env.fake.log(app, [err(f"job {n} failed")], at_ms=T0 + n * MIN)
        await env.run(T0 + n * 5 * MIN)
    [issue] = await env.issues()
    assert await env.samples(issue.id, "first") == [f"ERROR job {n} failed" for n in (1, 2, 3)]
    # A line kept as one of the first is not stored again as a recent one.
    assert await env.samples(issue.id, "recent") == [f"ERROR job {n} failed" for n in (4, 5)]


async def test_an_observation_keeps_its_latest_samples(env: Env) -> None:
    env.fake.add("app", health="unhealthy")
    for minutes in range(0, 12):
        await env.run(T0 + minutes * MIN)
    unhealthy = await env.issue("obs:unhealthy")
    assert len(await env.samples(unhealthy.id, "recent")) == 3
    assert len(await env.samples(unhealthy.id, "first")) == 3


async def test_a_clock_gone_back_skips_the_issues_it_would_corrupt(env: Env) -> None:
    gone = env.fake.add("gone", lines=[err("job 4 failed")])
    live = env.fake.add("live", lines=[err("disk almost full")])
    await env.run(T0)
    env.fake.remove(gone)
    env.fake.log(live, [err("disk almost full")])
    env.fake.add("later", lines=[err("cache cold")])
    s = await env.run(T0 - 10 * MIN)
    [error] = s.errors
    assert error == (
        "On this run the clock was behind the time 2 issues were last seen, so they were left as "
        "they were; check the system clock."
    )
    assert (await env.stream("later")).checkpoint is not None
    assert {i.title: i.count for i in await env.issues()} == {
        "ERROR job <n> failed": 1,
        "ERROR disk almost full": 1,
        "ERROR cache cold": 1,
    }
    [_, run] = await env.rows(schema.runs)
    assert run.error == error
    s = await env.run(T0 + 5 * MIN)
    assert s.errors == ()


async def test_a_failure_in_one_source_leaves_the_next_one_read(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = FakeHost()
    other_id = await env.insert(
        schema.sources,
        kind="docker_local",
        name="other",
        config={},
        created_ms=T0 - 10 * DAY,
        first_read_ms=T0 - 7 * DAY,
        first_look_ms=T0 - 7 * DAY,
    )
    env.sources[other_id] = DockerSource(client_for(other.docker))
    env.fake.add("app", lines=[err("job 4 failed")])
    other.add("db", lines=[err("disk almost full")])
    real = store.mark_reachable

    async def broken(conn: Any, source_id: int, now_ms: int) -> None:
        if source_id == env.source_id:
            raise RuntimeError('cannot store password="hunter2-very-secret"')
        await real(conn, source_id, now_ms)

    monkeypatch.setattr(store, "mark_reachable", broken)
    try:
        s = await env.run(T0)
    finally:
        await env.sources[other_id].aclose()
    assert any(e.startswith("local: ") for e in s.errors)
    assert not any("hunter2" in e for e in s.errors)
    assert {st.key for st in await env.streams()} == {"app", "db"}
    assert s.new_issues == 2 and len(await env.rows(schema.runs)) == 1


async def test_a_stream_whose_failure_cannot_be_recorded_still_lets_the_run_finish(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    env.fake.add("db", lines=[err("disk almost full")])

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(store, "claim_checkpoint", broken)
    monkeypatch.setattr(store, "save_stream", broken)
    s = await env.run(T0)
    assert len(s.errors) == 2 and s.events_read == 0
    [run] = await env.rows(schema.runs)
    assert run.id == s.run_id


async def test_a_run_whose_row_cannot_be_written_still_returns(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])

    async def broken(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(store, "insert_run", broken)
    s = await env.run(T0)
    assert s.run_id is None and s.new_issues == 1
    assert "could not be recorded" in s.errors[-1]


async def test_a_database_that_cannot_be_opened_does_not_raise(
    env: Env, break_database: Callable[[], None]
) -> None:
    break_database()
    s = await env.run(T0)
    assert s.run_id is None and s.errors


async def test_an_unexpected_error_is_logged_by_type_and_place_only(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    env.fake.add("bad", lines=[err("job 4 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    await run_once(env.engine, {env.source_id: BrokenStream(inner, "bad")}, now_ms=T0, box=BOX)
    [record] = [r for r in caplog.records if r.name == "panoptes.pipeline.runner"]
    message = record.getMessage()
    assert "RuntimeError" in message and "test_runner.py:" in message
    assert "hunter2" not in message and record.exc_info is None


def lines_of(n: int) -> list[str]:
    return [err(f"job {i} failed") if i % 11 == 0 else info(f"tick {i}") for i in range(n)]


async def assert_counted_once(env: Env, summaries: Sequence[RunSummary], error: str) -> None:
    [pattern_total] = [sum(p.count for p in await env.rows(schema.patterns))]
    assert pattern_total == 220
    [issue] = await env.issues()
    assert issue.count == 20
    assert sum(s.events_read for s in summaries) == 220
    errors = [e for s in summaries for e in s.errors]
    assert len(errors) == 1 and error in errors[0]


async def test_overlapping_runs_count_each_line_once(env: Env) -> None:
    env.fake.add("app", lines=lines_of(220))
    env.fake.docker.slow = 0.002
    summaries = await asyncio.gather(env.run(T0), env.run(T0))
    await assert_counted_once(env, summaries, "Another run is in progress.")


async def until_leased(env: Env) -> None:
    async with asyncio.timeout(10):
        while await env.lease() is None:  # noqa: ASYNC110  (the lease is a row, not an event)
            await asyncio.sleep(0.001)


async def test_a_run_that_finds_another_in_progress_touches_nothing(env: Env) -> None:
    env.fake.add("app", lines=lines_of(220), restart_count=5)
    env.fake.docker.slow = 0.002
    second_engine = create_engine(env.data_dir / "panoptes.db")
    second_source = DockerSource(client_for(env.fake.docker))
    try:
        first = asyncio.create_task(env.run(T0))
        await until_leased(env)
        second = await run_once(second_engine, {env.source_id: second_source}, now_ms=T0, box=BOX)
        summaries = [await first, second]
    finally:
        await second_source.aclose()
        await second_engine.dispose()
    assert second.run_id is None and second.errors == ("Another run is in progress.",)
    assert counts(second) == (0, 0, 0, 0, 0)
    await assert_counted_once(env, summaries, "Another run is in progress.")
    assert len(await env.rows(schema.runs)) == 1
    assert await env.lease() is None


async def test_an_expired_lease_is_taken_over(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.setting("lease.run", {"holder": "gone", "expires_ms": T0 - 1})
    s = await env.run(T0)
    assert (s.errors, s.new_issues) == ((), 1) and await env.lease() is None


async def test_a_live_lease_held_by_another_run_is_respected(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    await env.setting("lease.run", {"holder": "other", "expires_ms": T0 + 15 * MIN})
    s = await env.run(T0)
    assert s.errors == ("Another run is in progress.",) and await env.issues() == []
    assert await env.lease() == {"holder": "other", "expires_ms": T0 + 15 * MIN}


@pytest.mark.parametrize(
    "value",
    ["not a lease", {"holder": "other"}, {"holder": "other", "expires_ms": T0 + 20 * DAY}],
)
async def test_a_lease_that_makes_no_sense_is_taken_over(env: Env, value: object) -> None:
    await env.setting("lease.run", value)
    s = await env.run(T0)
    assert s.errors == () and s.run_id is not None and await env.lease() is None


async def test_the_lease_is_renewed_after_each_stream(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    env.fake.add("db", lines=[err("disk almost full")])
    seen: list[object] = []
    record = store.record_change

    async def watch(*args: Any, **kwargs: Any) -> None:
        seen.append(await env.lease())
        await record(*args, **kwargs)

    monkeypatch.setattr(store, "record_change", watch)
    await env.run(T0)
    [first, second] = seen
    assert isinstance(first, dict) and isinstance(second, dict)
    assert first["holder"] == second["holder"]
    assert T0 + 15 * MIN <= first["expires_ms"] <= second["expires_ms"] <= T0 + 16 * MIN


async def test_a_run_that_loses_its_lease_stops(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    env.fake.add("db", lines=[err("disk almost full")])
    get_stream = store.get_stream

    async def steal(*args: Any, **kwargs: Any) -> Any:
        async with env.engine.begin() as conn:
            await set_setting(conn, "lease.run", {"holder": "thief", "expires_ms": T0 + MIN})
        return await get_stream(*args, **kwargs)

    monkeypatch.setattr(store, "get_stream", steal)
    s = await env.run(T0)
    assert [st.key for st in await env.streams()] == ["app"]
    assert s.errors == ("Another run took over, so this run stopped early.",)
    assert await env.lease() == {"holder": "thief", "expires_ms": T0 + MIN}
    assert s.run_id is not None and not s.completed
    assert await pings_after(env, s) == []


async def test_overlapping_runs_without_the_lease_still_count_each_line_once(
    env: Env, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def always(*args: Any, **kwargs: Any) -> bool:
        return True

    # The checkpoint's compare-and-set is the second guard, for a lease that expired mid-run.
    monkeypatch.setattr(store, "take_lease", always)
    monkeypatch.setattr(store, "renew_lease", always)
    env.fake.add("app", lines=lines_of(220))
    # Slow enough that each run reads the stream before the other has stored it.
    env.fake.docker.slow = 0.002
    second_engine = create_engine(settings.database_path)
    second_source = DockerSource(client_for(env.fake.docker))
    try:
        summaries = await asyncio.gather(
            env.run(T0), run_once(second_engine, {env.source_id: second_source}, now_ms=T0, box=BOX)
        )
    finally:
        await second_source.aclose()
        await second_engine.dispose()
    await assert_counted_once(env, summaries, "Another run already read this stream")


async def test_a_checkpoint_the_source_cannot_read_starts_again_and_is_recorded(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.streams).values(checkpoint="not a checkpoint"))
    env.fake.log(app, [err("job 5 failed")])
    s = await env.run(T0 + 5 * MIN)
    assert (s.errors, s.events_read) == ((), 2)
    assert [c.kind for c in await env.changes()] == ["created", "checkpoint_reset"]
    assert (await env.stream("app")).checkpoint != "not a checkpoint"


async def test_a_checkpoint_reset_restarts_at_the_last_event_not_the_first_read(env: Env) -> None:
    app = env.fake.add("app")
    for minutes in (30, 20, 10):
        env.fake.stamp(app, T0 - minutes * MIN, err(f"job {minutes} failed"))
    s = await env.run(T0)
    assert s.events_read == 3
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.streams).values(checkpoint="not a checkpoint"))
    env.fake.stamp(app, T0 + MIN, err("job 0 failed"))
    s = await env.run(T0 + 5 * MIN)
    # Only what came after the last event already counted is read again.
    assert (s.errors, s.events_read) == ((), 1)


async def test_a_checkpoint_far_ahead_of_now_starts_again(env: Env) -> None:
    app = env.fake.add("app")
    env.fake.stamp(app, T0 - MIN, err("job 4 failed"))
    await env.run(T0)
    far = time.time_ns() + 3 * DAY * 1_000_000
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams).values(checkpoint=f'{{"out":{far},"err":{far}}}')
        )
    env.fake.log(app, [err("job 5 failed")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    assert (s.errors, s.events_read) == ((), 1)
    assert [c.kind for c in await env.changes()] == ["created", "checkpoint_reset"]


async def test_lines_stamped_ahead_of_the_clock_never_hold_the_stream_or_count_twice(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    # The Docker host's clock was three days ahead for a while, then put right.
    now = time.time_ns() // 1_000_000
    app = env.fake.add("app")
    for i in range(3):
        env.fake.stamp(app, now + 3 * DAY + i, err("job 4 failed"))
    counted = []
    for k in range(5):
        env.fake.stamp(app, now + k * 5 * MIN - 1000, err(f"backup {k} failed"))
        counted.append((await env.run(now + k * 5 * MIN)).events_read)
    # Each line stamped right is read once; the lines stamped ahead wait for the clock.
    assert counted == [1, 1, 1, 1, 1]
    # The fake's container was created long before this clock's now, so it was not new.
    assert [c.kind for c in await env.changes()] == []
    titles = {i.title: i.count for i in await env.issues() if i.kind == "log"}
    assert titles == {"ERROR backup <n> failed": 5}
    assert caplog.text.count("ahead of this clock") == 1


async def test_a_stream_left_ahead_of_the_clock_resets_once_and_then_reads_on(env: Env) -> None:
    now = time.time_ns() // 1_000_000
    app = env.fake.add("app")
    env.fake.stamp(app, now - 2 * H, err("disk full on volume"))
    await env.run(now - H)
    # As lines stamped ahead, counted before the source passed them over, would leave it.
    ahead = (now + 3 * DAY) * 1_000_000
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.streams).values(
                checkpoint=f'{{"out":{ahead},"err":{ahead}}}', last_event_ms=now + 3 * DAY
            )
        )
    counted = []
    for k in range(1, 5):
        env.fake.stamp(app, now + k * 5 * MIN - 1000, err(f"backup {k} failed"))
        counted.append((await env.run(now + k * 5 * MIN)).events_read)
    # One reset, which reads the first-read window again once; then each new line once.
    assert counted == [2, 1, 1, 1]
    assert [c.kind for c in await env.changes()] == ["checkpoint_reset"]


async def test_hitting_the_open_issue_cap_is_logged_once(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(store, "MAX_OPEN_ISSUES", 2)
    monkeypatch.setattr(store, "_cap_reported", False)
    env.fake.add("app", lines=[err("job 4 failed"), err("disk full"), err("cache cold")])
    await env.run(T0)
    await env.run(T0 + 5 * MIN)
    await env.run(T0 + 10 * MIN)
    capped = [r for r in caplog.records if "open issues" in r.getMessage()]
    assert len(capped) == 1 and capped[0].levelname == "WARNING"


async def test_a_long_title_is_cut(env: Env) -> None:
    env.fake.add("app", lines=[err("failed " + "word " * 200)])
    await env.run(T0)
    [issue] = await env.issues()
    assert len(issue.title) <= 300


class FlakyFetch:
    """A source whose first read from a checkpoint fails with a ValueError of its own."""

    def __init__(self, inner: DockerSource) -> None:
        self.inner = inner
        self.failed = False

    async def list_streams(self) -> list[StreamInfo]:
        return await self.inner.list_streams()

    async def health(self) -> list[Observation]:
        return []

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        if kwargs["checkpoint"] is not None and not self.failed:
            self.failed = True
            raise ValueError("a parse problem inside the source")
        return await self.inner.fetch_logs(stream, **kwargs)

    async def read_logs(self, container_id: str, **kwargs: Any) -> LogRead:
        raise AssertionError("a pass never reads logs on demand")

    async def aclose(self) -> None:
        await self.inner.aclose()


async def test_a_value_error_from_the_source_keeps_the_checkpoint(env: Env) -> None:
    app = env.fake.add("app", lines=[err(f"job {n} failed") for n in range(20)])
    await env.run(T0)
    before = (await env.stream("app")).checkpoint
    env.fake.log(app, [err("job 99 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    s = await run_once(env.engine, {env.source_id: FlakyFetch(inner)}, now_ms=T0 + 5 * MIN, box=BOX)
    assert (s.events_read, len(s.errors)) == (0, 1)
    assert (await env.stream("app")).checkpoint == before
    assert [c.kind for c in await env.changes()] == ["created"]
    s = await env.run(T0 + 10 * MIN)
    [issue] = await env.issues()
    assert (s.events_read, issue.count) == (1, 21)


async def test_one_issue_behind_the_clock_is_one_issue(env: Env) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.log(app, [err("job 5 failed")])
    s = await env.run(T0 - 10 * MIN)
    [error] = s.errors
    assert "1 issue was last seen" in error


@pytest.mark.parametrize(
    ("owner", "reclaimed"),
    [
        ({"host": "this-host", "boot": "b1", "pid_ns": 7, "pid": "dead"}, True),
        ({"host": "this-host", "boot": "b1", "pid_ns": 7, "pid": "alive"}, False),
        ({"host": "other-host", "boot": "b1", "pid_ns": 7, "pid": "dead"}, False),
        # Another container given the same hostname and sharing the volume: in its own pid
        # namespace the holder's pid looks free, or taken by another process.
        ({"host": "this-host", "boot": "b1", "pid_ns": 8, "pid": "dead"}, False),
        ({"host": "this-host", "boot": "b2", "pid_ns": 7, "pid": "dead"}, False),
        ({"host": "this-host", "pid": "dead"}, False),
        ({"pid": "dead"}, False),
    ],
)
async def test_only_a_lease_whose_holder_on_this_host_has_ended_is_reclaimed(
    env: Env, monkeypatch: pytest.MonkeyPatch, owner: dict[str, object], reclaimed: bool
) -> None:
    me = {"host": "this-host", "boot": "b1", "pid_ns": 7, "pid": 1}
    monkeypatch.setattr(process, "identity", lambda: me)
    monkeypatch.setattr(process, "has_gone", lambda value: value.get("pid") == "dead")
    lease = {**owner, "holder": "old", "expires_ms": T0 + 15 * MIN}
    await env.setting("lease.run", lease)
    assert await reclaim_predecessor_lease(env.engine) is reclaimed
    assert await env.lease() == (None if reclaimed else lease)


@pytest.mark.parametrize("value", ["not a lease", ["host"], None])
async def test_a_lease_that_makes_no_sense_is_not_reclaimed(env: Env, value: object) -> None:
    await env.setting("lease.run", value)
    assert not await reclaim_predecessor_lease(env.engine)


async def test_reclaiming_with_no_lease_does_nothing(env: Env) -> None:
    assert not await reclaim_predecessor_lease(env.engine)


async def test_the_lease_says_which_process_holds_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    seen: list[object] = []
    record = store.record_change

    async def watch(*args: Any, **kwargs: Any) -> None:
        seen.append(await env.lease())
        await record(*args, **kwargs)

    monkeypatch.setattr(store, "record_change", watch)
    await env.run(T0)
    [lease] = seen
    assert isinstance(lease, dict)
    mine = process.identity()
    assert set(mine) == {"host", "pid", "started", "boot", "pid_ns"}
    assert {k: lease[k] for k in mine} == mine


async def test_a_pass_settles_new_issues_to_untriaged_at_its_end(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    env.fake.add("db", lines=[err("disk almost full")])
    seen: list[list[str]] = []
    settle = verdicts.settle_untriaged

    async def watch(*args: Any, **kwargs: Any) -> int:
        seen.append([i.status for i in await env.issues()])
        return await settle(*args, **kwargs)

    monkeypatch.setattr(verdicts, "settle_untriaged", watch)
    s = await env.run(T0)
    # Every stream was read, and recorded its issues as new, before any was settled.
    assert seen == [["new", "new"]]
    assert (s.errors, s.new_issues) == ((), 2)
    assert [i.status for i in await env.issues()] == ["untriaged", "untriaged"]


async def test_a_crash_between_recording_and_settling_leaves_issues_new_for_the_next_pass(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    settle = verdicts.settle_untriaged

    async def crash(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("settling failed")

    monkeypatch.setattr(verdicts, "settle_untriaged", crash)
    s = await env.run(T0)
    [issue] = await env.issues()
    assert issue.status == "new"
    [error] = s.errors
    assert error.startswith("The issues found could not be settled.")
    assert "settling failed" not in error
    [recorded] = await env.rows(schema.runs)
    assert recorded.error == error
    monkeypatch.setattr(verdicts, "settle_untriaged", settle)
    env.fake.log(app, [err("job 5 failed")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    [issue] = await env.issues()
    assert (issue.status, issue.count, s.errors) == ("untriaged", 2, ())
    assert await env.events(issue.id) == ["created"]


async def test_a_pass_taken_over_does_not_settle(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    renew = store.renew_lease

    async def lost(*args: Any, **kwargs: Any) -> bool:
        await renew(*args, **kwargs)
        return False

    monkeypatch.setattr(store, "renew_lease", lost)
    s = await env.run(T0)
    assert "Another run took over, so this run stopped early." in s.errors
    assert [i.status for i in await env.issues()] == ["new"]
    assert s.run_id is not None and not s.completed
    assert await pings_after(env, s) == []


async def test_a_run_row_starts_with_nothing_triaged(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    s = await env.run(T0)
    [recorded] = await env.rows(schema.runs, schema.runs.c.id == s.run_id)
    assert (
        recorded.triaged,
        recorded.model_cost_micro,
        recorded.digest_items,
        recorded.alerts,
    ) == (0, 0, 0, 0)


async def test_a_pass_that_stops_early_leaves_its_issues_new_for_the_next_pass(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = env.fake.add("app", lines=[err("job 4 failed")])
    renew = store.renew_lease

    async def broken(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("the renewal broke")

    monkeypatch.setattr(store, "renew_lease", broken)
    s = await env.run(T0)
    [error] = s.errors
    assert error.startswith("The run stopped early.")
    assert [i.status for i in await env.issues()] == ["new"]
    assert s.run_id is not None and not s.completed
    assert await pings_after(env, s) == []
    monkeypatch.setattr(store, "renew_lease", renew)
    env.fake.log(app, [err("job 5 failed")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    [issue] = await env.issues()
    assert (issue.status, issue.count, s.errors) == ("untriaged", 2, ())
    assert s.completed
    assert await pings_after(env, s) == [HEARTBEAT_URL]


# --- volume: first sightings and context lines --------------------------------------------------

DASHES = "-" * 5  # split, so that the source holds no key block for secret scanners
KEY_LINE = secret_corpus.KEY_BODY[0]


async def contexts(env: Env, issue_id: int) -> list[list[str] | None]:
    table = schema.issue_samples
    rows = await env.rows(table, table.c.issue_id == issue_id)
    return [r.context for r in sorted(rows, key=lambda r: (r.at_ms, r.id))]


async def test_first_sightings_make_issues_of_new_patterns_on_a_known_stream(env: Env) -> None:
    await env.setting("pipeline.triage_first_sightings", True)
    app = env.fake.add("app", lines=[info("request served")])
    s = await env.run(T0)
    assert (s.candidates, s.new_issues) == (0, 0)
    env.fake.log(app, [info("request served"), info("cache warmed in 3s")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    assert (s.events_read, s.candidates, s.new_issues) == (2, 1, 1)
    [issue] = await env.issues()
    assert (issue.title, issue.level) == ("INFO cache warmed in <n>", 20)
    # No model is set up, so it is put in the digest as an issue below the level is.
    assert (issue.status, issue.severity, issue.verdict["by"]) == ("open", "digest", "rule")
    env.fake.log(app, [info("cache warmed in 5s")], at_ms=T0 + 6 * MIN)
    s = await env.run(T0 + 10 * MIN)
    assert (s.candidates, s.new_issues) == (0, 0)
    assert (await env.issue(issue.key)).count == 1


async def test_first_sightings_are_off_by_default(env: Env) -> None:
    app = env.fake.add("app", lines=[info("request served")])
    await env.run(T0)
    env.fake.log(app, [info("cache warmed in 3s")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    assert s.candidates == 0 and await env.issues() == []


async def test_first_sightings_skip_a_brand_new_stream(env: Env) -> None:
    await env.setting("pipeline.triage_first_sightings", True)
    app = env.fake.add("app", lines=[info("request served")])
    await env.run(T0)
    env.fake.add("web", lines=[info("page rendered")])
    env.fake.log(app, [info("cache warmed in 3s")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    assert s.new_issues == 1
    [issue] = await env.issues()
    assert issue.stream_id == (await env.stream("app")).id


async def test_first_sightings_skip_a_source_whose_first_read_has_not_ended(env: Env) -> None:
    await env.setting("pipeline.triage_first_sightings", True)
    app = env.fake.add("app", lines=[info("request served")])
    await env.run(T0)
    # As when the source was lost part of the way through its first read.
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.update(schema.sources)
            .where(schema.sources.c.id == env.source_id)
            .values(first_read_ms=None)
        )
    env.fake.log(app, [info("cache warmed in 3s")], at_ms=T0 + MIN)
    assert (await env.run(T0 + 5 * MIN)).new_issues == 0


async def test_a_first_sighting_needs_a_level(env: Env) -> None:
    # A line with no level word is most often a piece of something longer, such as a key block
    # written a line at a time, which redaction can only recognise whole.
    await env.setting("pipeline.triage_first_sightings", True)
    app = env.fake.add("app", lines=[info("request served")])
    await env.run(T0)
    env.fake.log(app, [KEY_LINE, "plain words of output"], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    assert (s.events_read, s.candidates) == (2, 0)


async def test_first_sightings_stop_once_the_pattern_index_is_full(env: Env) -> None:
    await env.setting("pipeline.triage_first_sightings", True)
    await env.setting("pipeline.max_patterns_per_stream", 100)
    words = [a + b for a in "ghjkmpqrstvwxyz" for b in "ghjkmpqrstvwxyz"][:101]
    app = env.fake.add("app", lines=[info(f"step {w} done") for w in words])
    await env.run(T0)
    async with env.engine.connect() as conn:
        known = await store.known_fingerprints(conn, (await env.stream("app")).id)
    assert store.OVERFLOW in known and len(known) == 101
    env.fake.log(app, [info("cache warmed in 3s")], at_ms=T0 + MIN)
    assert (await env.run(T0 + 5 * MIN)).new_issues == 0


async def test_known_fingerprints_are_the_streams_own(env: Env) -> None:
    env.fake.add("app", lines=[info("request served"), err("job 4 failed")])
    env.fake.add("web", lines=[info("page rendered")])
    await env.run(T0)
    stream_id = (await env.stream("app")).id
    rows = await env.rows(schema.patterns, schema.patterns.c.stream_id == stream_id)
    async with env.engine.connect() as conn:
        assert await store.known_fingerprints(conn, stream_id) == {r.fingerprint for r in rows}
        assert await store.known_fingerprints(conn, 999) == frozenset()


async def test_context_lines_are_kept_redacted_around_each_sample(env: Env) -> None:
    await env.setting("pipeline.triage_context_lines", 2)
    env.fake.add(
        "app",
        lines=[
            info("far before"),
            info("near before"),
            f"{DASHES}BEGIN PRIVATE KEY{DASHES}",
            KEY_LINE,
            f"{DASHES}END PRIVATE KEY{DASHES}",
            err("job 4 failed"),
            info("login with password=hunter2value"),
            info("x" * 5_000),
            info("far after"),
        ],
    )
    await env.run(T0)
    [issue] = await env.issues()
    [context] = await contexts(env, issue.id)
    assert context is not None and len(context) == 4
    joined = "\n".join(context)
    assert KEY_LINE not in joined and "hunter2value" not in joined
    assert "far before" not in joined and "far after" not in joined
    assert context[0] == "INFO near before" and "[redacted]" in context[1]
    assert context[2] == "INFO login with password=[redacted]"
    assert context[3].startswith("INFO xxx") and context[3].endswith("…[truncated]")
    assert all(len(line.encode()) <= 1_024 for line in context)


async def test_context_lines_are_cut_at_the_edges_of_the_batch(env: Env) -> None:
    await env.setting("pipeline.triage_context_lines", 2)
    env.fake.add("app", lines=[err("job 4 failed"), info("after one")])
    await env.run(T0)
    [issue] = await env.issues()
    assert await contexts(env, issue.id) == [["INFO after one"]]


async def test_without_context_lines_none_are_stored(env: Env) -> None:
    env.fake.add("app", lines=[info("before"), err("job 4 failed"), info("after")])
    await env.run(T0)
    [issue] = await env.issues()
    assert await contexts(env, issue.id) == [None]
    async with env.engine.connect() as conn:
        kinds = await conn.execute(sa.text("SELECT typeof(context) FROM issue_samples"))
        assert list(kinds.scalars()) == ["null"]


async def test_every_kept_sample_has_its_own_context(env: Env) -> None:
    await env.setting("pipeline.triage_context_lines", 1)
    await env.setting("pipeline.samples_first", 1)
    await env.setting("pipeline.samples_recent", 1)
    env.fake.add(
        "app",
        lines=[
            info("a"),
            err("job 1 failed"),
            info("b"),
            err("job 2 failed"),
            info("c"),
            err("job 3 failed"),
            info("d"),
        ],
    )
    await env.run(T0)
    [issue] = await env.issues()
    assert await env.samples(issue.id, "first") == ["ERROR job 1 failed"]
    assert await env.samples(issue.id, "recent") == ["ERROR job 3 failed"]
    assert await contexts(env, issue.id) == [["INFO a", "INFO b"], ["INFO c", "INFO d"]]


def long_key_block(lines: int = 300) -> tuple[list[str], list[str]]:
    """A key block logged a line at a time, longer than a block is joined into one event, and
    its body lines."""
    body = [(f"FakeKeyLine{n:03d}Q" + secret_corpus.KEY_BODY[0])[:64] for n in range(lines)]
    begin, end = f"{DASHES}BEGIN RSA PRIVATE KEY{DASHES}", f"{DASHES}END RSA PRIVATE KEY{DASHES}"
    return [begin, *body, end], body


async def stored_context(env: Env) -> str:
    rows = await env.rows(schema.issue_samples)
    return "\n".join(line for row in rows for line in row.context or [])


async def test_a_long_key_block_after_a_sample_never_reaches_its_context(env: Env) -> None:
    await env.setting("pipeline.triage_context_lines", 2)
    block, body = long_key_block()
    block[0] = err(f"loading key {block[0]}")
    env.fake.add("app", lines=[info("starting"), *block, info("started")])
    await env.run(T0)
    assert await env.issues() != []
    kept = await stored_context(env)
    assert not any(line in kept for line in body)


async def test_a_long_key_block_before_a_sample_never_reaches_its_context(env: Env) -> None:
    await env.setting("pipeline.triage_context_lines", 2)
    block, body = long_key_block()
    env.fake.add("app", lines=[info("starting"), *block, err("job 4 failed"), info("done")])
    await env.run(T0)
    assert len(await env.issues()) == 1
    kept = await stored_context(env)
    assert not any(line in kept for line in body)
    assert kept.endswith("INFO done")


async def test_context_is_left_out_when_what_comes_before_cannot_be_placed(env: Env) -> None:
    # The batch starts inside lines with no level, which may be the end of a block whose start
    # was read in an earlier pass.
    await env.setting("pipeline.triage_context_lines", 2)
    _, body = long_key_block(80)
    env.fake.add("app", lines=[*body, err("job 4 failed"), info("done")])
    await env.run(T0)
    [issue] = await env.issues()
    assert await contexts(env, issue.id) == [None]


@pytest.mark.parametrize(
    ("kind", "flood", "silent"),
    [
        ("container", "The container is flooding its log", "The container has gone quiet"),
        ("core", "The log is flooding", "The log has gone quiet"),
        ("addon", "The log is flooding", "The log has gone quiet"),
    ],
)
def test_the_runner_s_observations_name_what_the_stream_is(
    kind: str, flood: str, silent: str
) -> None:
    settings = PipelineSettings()
    assert _flood(settings, kind).title == flood
    assert _silent(settings, kind).title == silent


# --- stories -----------------------------------------------------------------------------------


async def test_issues_begin_at_their_first_line_and_a_pass_tells_them_as_a_story(env: Env) -> None:
    app = env.fake.add("app")
    worker = env.fake.add("worker")
    # Read an hour late, as a host back from being out of reach is.
    env.fake.stamp(app, T0 - 62 * MIN, err("could not connect to the database"))
    env.fake.stamp(worker, T0 - 60 * MIN, err("pausing all queues"))
    # Twenty minutes on, when neither of the two had logged for 15, so it is no late member.
    env.fake.stamp(app, T0 - 40 * MIN, err("an unrelated failure much later"))
    summary = await env.run(T0)
    assert not summary.errors
    issues = {i.title: i for i in await env.issues()}
    refused = issues["ERROR could not connect to the database"]
    paused = issues["ERROR pausing all queues"]
    later = issues["ERROR an unrelated failure much later"]
    assert (refused.onset_ms, paused.onset_ms, later.onset_ms) == (
        T0 - 62 * MIN,
        T0 - 60 * MIN,
        T0 - 40 * MIN,
    )
    members = await env.rows(schema.story_members)
    assert {(m.issue_id, m.joined_by) for m in members} == {
        (refused.id, "together"),
        (paused.id, "together"),
    }
    [story] = await env.rows(schema.stories)
    assert (story.began_ms, story.created_ms, story.resolved_ms) == (T0 - 62 * MIN, T0, None)


async def test_a_failure_to_tell_stories_costs_the_pass_nothing_else(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from panoptes.store import stories

    async def broken(*_: object, **__: object) -> int:
        raise RuntimeError("made up")

    monkeypatch.setattr(stories, "judge_began", broken)
    env.fake.add("app", lines=[err("one"), err("two")])
    summary = await env.run(T0)
    assert summary.new_issues == 2
    assert any(e.startswith("Stories were not told.") for e in summary.errors)


async def test_bursts_are_written_only_once_a_gap_closes_them(env: Env) -> None:
    backup = env.fake.add("backup")
    # A backlog read in one batch: one run, and the start of the next.
    for at, text in (
        (T0 - 90 * MIN, "backup started"),
        (T0 - 88 * MIN, "backup done"),
        (T0 - 40 * MIN, "backup started"),
        (T0 - 38 * MIN, "backup done"),
    ):
        env.fake.stamp(backup, at, info(text))
    await env.run(T0)
    stream = await env.stream("backup")
    started = fingerprint(env.source_id, "backup", "INFO backup started")
    done = fingerprint(env.source_id, "backup", "INFO backup done")
    bursts = {(b.fingerprint, b.start_ms, b.end_ms, b.lines) for b in await env.rows(schema.bursts)}
    # Only the stream's: nothing reads a pattern's bursts until pattern routines are built.
    assert bursts == {("", T0 - 90 * MIN, T0 - 88 * MIN, 2)}
    assert (stream.burst_start_ms, stream.burst_lines) == (T0 - 40 * MIN, 2)
    for fp in (started, done):
        [pattern] = await env.rows(schema.patterns, schema.patterns.c.fingerprint == fp)
        assert (pattern.burst_start_ms, pattern.burst_lines) == (None, None)
    # Within the gap the burst goes on and nothing is written.
    env.fake.stamp(backup, T0 - 30 * MIN, info("backup done"))
    await env.run(T0 + 5 * MIN)
    assert len(await env.rows(schema.bursts)) == 1
    stream = await env.stream("backup")
    assert (stream.burst_start_ms, stream.burst_lines) == (T0 - 40 * MIN, 3)
    env.fake.stamp(backup, T0 + 6 * MIN, info("backup started"))
    await env.run(T0 + 10 * MIN)
    whole = await env.rows(schema.bursts, schema.bursts.c.fingerprint == "")
    assert [(b.start_ms, b.end_ms, b.lines) for b in whole] == [
        (T0 - 90 * MIN, T0 - 88 * MIN, 2),
        (T0 - 40 * MIN, T0 - 30 * MIN, 3),
    ]


# --- routines ---------------------------------------------------------------------------------


async def routine_on(env: Env, name: str, slot_ms: int, **values: Any) -> int:
    """A routine of the stream, accepted at T0, expected every day at the minute of `slot_ms`."""
    async with env.engine.begin() as conn:
        await set_notification_settings(conn, {"digest_timezone": "UTC"})
    stream = await env.stream(name)
    row: dict[str, Any] = {
        "source_id": env.source_id,
        "stream_id": stream.id,
        "fingerprint": "",
        "members": [],
        "name": "Nightly",
        "period_minutes": 1440,
        "weekdays": 127,
        "phase_minute": slot_ms % DAY // MIN,
        "tolerance_minutes": 5,
        "usual_minutes": 10,
        "long_minutes": 12,
        "on_miss": "digest",
        "origin": "owner",
        "created_ms": T0,
        "judged_ms": T0,
    }
    return await env.insert(schema.routines, **(row | values))


async def runs_of(env: Env, routine: int) -> list[tuple[int, str]]:
    rows = await env.rows(schema.routine_runs, schema.routine_runs.c.routine_id == routine)
    return [(r.slot_ms, r.state) for r in rows]


async def hourly(env: Env, start: int, end: int) -> None:
    for at in range(start, end + 1, H):
        await env.run(at)


async def test_a_missed_run_goes_to_the_digest_and_resolves_when_a_run_begins(
    env: Env,
) -> None:
    job = env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + 2 * H - T0 % MIN
    routine = await routine_on(env, "job", slot)
    await hourly(env, T0 + H, T0 + 5 * H)
    assert await runs_of(env, routine) == [(slot, "missed")]
    issue = await env.issue(f"obs:routine_missed:{routine}")
    assert issue.title == "Job was missed"
    assert issue.severity == "digest"
    [sample] = await env.samples(issue.id, "first")
    assert sample.startswith("No run began by ")
    # The owner's name for the routine is never in what the hub raises.
    assert "Nightly" not in issue.title + sample
    env.fake.stamp(job, T0 + 5 * H + 30 * MIN, info("job started"))
    await env.run(T0 + 5 * H + 35 * MIN)
    await env.run(T0 + 6 * H)
    assert (await env.issue(f"obs:routine_missed:{routine}")).status == "resolved"


async def test_a_miss_alerts_when_the_owner_chose_to_be_told_at_once(env: Env) -> None:
    env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + 2 * H - T0 % MIN
    routine = await routine_on(env, "job", slot, on_miss="alert")
    await hourly(env, T0 + H, T0 + 5 * H)
    assert (await env.issue(f"obs:routine_missed:{routine}")).severity == "alert"


async def test_a_slot_over_an_outage_is_unknown_and_never_missed(env: Env) -> None:
    env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + 2 * H - T0 % MIN
    routine = await routine_on(env, "job", slot)
    await env.insert(
        schema.outages, source_id=env.source_id, start_ms=slot - 30 * MIN, end_ms=slot + H
    )
    await hourly(env, T0 + H, T0 + 5 * H)
    assert await runs_of(env, routine) == [(slot, "unknown")]
    assert f"obs:routine_missed:{routine}" not in await env.issue_keys()


async def test_an_open_silence_stands_for_the_misses_of_its_stream(env: Env) -> None:
    env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    hour = T0 - T0 % H
    routine = await routine_on(
        env, "job", hour, period_minutes=60, phase_minute=0, tolerance_minutes=2
    )
    stream = await env.stream("job")
    # Steady for days before it went quiet, so that the silence check finds it silent.
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_hours),
            [
                {"stream_id": stream.id, "hour_ms": hour - h * H, "events": 5, "candidates": 0}
                for h in range(2, 80)
            ],
        )
    await hourly(env, T0 + H, T0 + 9 * H)
    # The first slot touches an hour before the stream was first read, which tells nothing.
    assert [state for _, state in await runs_of(env, routine)][1:] == ["missed"] * 8
    assert (await env.issue("obs:silent")).status != "resolved"
    missed = [i for i in await env.issues() if i.key == f"obs:routine_missed:{routine}"]
    assert all(i.status == "resolved" for i in missed)


async def test_a_run_far_longer_than_usual_is_raised_and_resolves_when_it_ends(
    env: Env,
) -> None:
    job = env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + H - T0 % MIN
    routine = await routine_on(env, "job", slot)
    for minutes in range(0, 50, 5):
        env.fake.stamp(job, slot + minutes * MIN, info(f"copied part {minutes}"))
    await env.run(slot + 46 * MIN)
    assert await runs_of(env, routine) == [(slot, "running")]
    issue = await env.issue(f"obs:routine_overran:{routine}")
    assert issue.title == "Job running far longer than usual"
    assert await env.samples(issue.id, "first") == ["Running for 46 minutes; it usually takes 10."]
    # It began with the run, so that it joins what began then.
    assert issue.onset_ms == slot
    for minutes in (70, 75, 80, 85):
        await env.run(slot + minutes * MIN)
    assert await runs_of(env, routine) == [(slot, "late")]
    assert (await env.issue(f"obs:routine_overran:{routine}")).status == "resolved"


async def test_a_routine_is_not_judged_on_a_read_cut_short(env: Env) -> None:
    job = env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + H - T0 % MIN
    routine = await routine_on(env, "job", slot)
    for minutes in range(0, 50, 5):
        env.fake.stamp(job, slot + minutes * MIN, info(f"copied part {minutes}"))
    await env.run(slot + 46 * MIN)
    await env.setting("pipeline.max_events_per_stream", 1)
    for minutes in range(50, 60):
        env.fake.stamp(job, slot + minutes * MIN, info(f"copied part {minutes}"))
    await env.run(slot + 61 * MIN)
    # Held while the read catches up, not resolved for want of being raised.
    assert (await env.issue(f"obs:routine_overran:{routine}")).status != "resolved"


async def test_a_routine_that_runs_less_often_than_silence_keeps_the_silence_check_off(
    env: Env,
) -> None:
    env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    await routine_on(env, "job", T0 + 2 * H)
    stream = await env.stream("job")
    async with env.engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.stream_hours),
            [
                {"stream_id": stream.id, "hour_ms": T0 - h * H, "events": 5, "candidates": 0}
                for h in range(1, 80)
            ],
        )
    await env.run(T0 + 30 * H)
    assert "obs:silent" not in await env.issue_keys()


async def test_a_miss_inside_a_window_of_maintenance_is_held_like_any_issue(env: Env) -> None:
    env.fake.add("job", lines=[info("job ready")])
    await env.run(T0)
    slot = T0 + 2 * H - T0 % MIN
    routine = await routine_on(env, "job", slot)
    window = await env.insert(
        schema.maintenance_windows, start_ms=T0 + H, end_ms=T0 + 10 * H, limit_ms=T0 + 11 * H
    )
    await env.insert(
        schema.maintenance_events,
        window_id=window,
        source_id=env.source_id,
        kind="docker_restarted",
        at_ms=T0 + H,
        detected_ms=T0 + H,
    )
    await hourly(env, T0 + H, T0 + 5 * H)
    assert (await env.issue(f"obs:routine_missed:{routine}")).maintenance_id == window


async def test_lines_that_differ_only_in_what_they_name_are_one_issue(env: Env) -> None:
    # The second stage of telling lines apart: an entity is a value of the stream's own template.
    def unit(entity: str) -> str:
        return err(f"The unit of {entity} (m) cannot be converted to the unit of statistics")

    app = env.fake.add("app", lines=[unit("sensor.hall_temperature")])
    await env.run(T0)
    env.fake.log(
        app, [unit("sensor.kitchen_humidity"), unit("sensor.loft_pressure")], at_ms=T0 + MIN
    )
    s = await env.run(T0 + 5 * MIN)
    assert s.new_issues == 0
    issues = [i for i in await env.issues() if i.kind == "log"]
    assert len(issues) == 1 and issues[0].count == 3
    # The issue is named by what its lines share, not by the first entity it saw.
    assert (
        issues[0].title == "ERROR The unit of <*> (m) cannot be converted to the unit of statistics"
    )
    stream_id = (await env.stream("app")).id
    rows = await env.rows(schema.patterns, schema.patterns.c.stream_id == stream_id)
    assert [r.template for r in rows] == [
        "ERROR The unit of <*> (m) cannot be converted to the unit of statistics"
    ]


async def test_a_word_that_differs_is_another_issue(env: Env) -> None:
    app = env.fake.add("app", lines=[err("bridge connection lost to the camera hub")])
    await env.run(T0)
    env.fake.log(app, [err("bridge connection restored to the camera hub")], at_ms=T0 + MIN)
    assert (await env.run(T0 + 5 * MIN)).new_issues == 1
