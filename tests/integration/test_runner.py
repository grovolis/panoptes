import itertools
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from fakes.docker import FakeContainer, FakeDocker, TransportFailure, client_for, docker_ts
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.pipeline.fingerprint import fingerprint, template
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.base import LogBatch, Source, StreamInfo
from panoptes.sources.docker import DockerSource
from panoptes.store.settings import set_setting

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

    async def run(self, now_ms: int) -> RunSummary:
        return await run_once(self.engine, self.sources, now_ms=now_ms)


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
                learning_until_ms=T0 - 7 * DAY,
            )
            .returning(schema.sources.c.id)
        )
        source_id = int(result.scalar_one())
    yield Env(engine, settings.data_dir, fake, source_id, {source_id: source})
    await source.aclose()


def counts(s: RunSummary) -> tuple[int, int, int, int, int]:
    return (s.events_read, s.candidates, s.patterns, s.known_or_ignored, s.new_issues)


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
    s = await run_once(env.engine, env.sources, now_ms=T0)
    assert (s.events_read, s.candidates, s.patterns, s.new_issues) == (4, 3, 2, 2)
    issues = await env.issues()
    assert sorted(i.count for i in issues) == [1, 2]
    assert {i.status for i in issues} == {"untriaged"}
    assert {i.kind for i in issues} == {"log"}
    assert {i.title for i in issues} == {
        "ERROR upstream <ip> timed out after <n>",
        "WARNING cache miss ratio <n>",
    }
    assert not any(i.during_learning or i.hard_rule for i in issues)
    for issue in issues:
        assert await env.events(issue.id) == ["created"]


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


async def test_no_secret_reaches_the_database_file(env: Env) -> None:
    env.fake.add(
        "app", lines=[err('login failed password="hunter2-very-secret" token=ghp_' + "a" * 36)]
    )
    await run_once(env.engine, env.sources, now_ms=T0)
    [issue] = await env.issues()
    assert "[redacted]" in (await env.samples(issue.id, "first"))[0]
    # Once while the write-ahead log still holds the run's pages, and once after it is folded in.
    for _ in range(2):
        blob = b"".join(p.read_bytes() for p in env.data_dir.glob("panoptes.db*"))
        assert b"hunter2-very-secret" not in blob and b"ghp_aaaa" not in blob
        await env.engine.dispose()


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
    # The index holds hashes and counts only: there is no column a line could be kept in.
    assert set(schema.patterns.c.keys()) == {
        "stream_id",
        "fingerprint",
        "level",
        "count",
        "first_seen_ms",
        "last_seen_ms",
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
    # A rule that does not compile is passed over, not fatal.
    await env.insert(schema.ignore_rules, kind="regex", value="(unclosed", created_ms=T0)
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


async def test_a_regex_rule_reads_only_the_redacted_text(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    await env.insert(schema.ignore_rules, kind="regex", value="hunter2", created_ms=T0)
    env.fake.log(app, [err('login failed password="hunter2"')])
    s = await env.run(T0 + 5 * MIN)
    assert (s.known_or_ignored, s.new_issues) == (0, 1)


async def test_a_regex_rule_reads_only_the_start_of_a_long_event(env: Env) -> None:
    app = env.fake.add("app")
    await env.run(T0)
    await env.insert(schema.ignore_rules, kind="regex", value="needle", created_ms=T0)
    env.fake.log(app, [err("x" * 4100 + " needle"), err("needle early")])
    s = await env.run(T0 + 5 * MIN)
    assert (s.candidates, s.known_or_ignored, s.new_issues) == (2, 1, 1)


async def test_recreated_container_is_the_same_stream_and_records_a_change(env: Env) -> None:
    old = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    env.fake.remove(old)
    new = env.fake.add("app", image_id="sha256:" + "cd" * 32)
    env.fake.log(new, [err("job 5 failed")], at_ms=T0 + MIN)
    s = await env.run(T0 + 5 * MIN)
    [stream] = await env.streams()
    assert len(await env.streams()) == 1
    assert [c.kind for c in await env.changes()] == ["created", "image_changed"]
    assert (stream.container_id, stream.image_id, stream.gone) == (new.id, new.image_id, False)
    [issue] = await env.issues()
    assert (issue.count, s.new_issues) == (2, 0)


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
        "untriaged",
        1,
    )
    assert loop.stream_id == (await env.stream("app")).id
    await env.run(T0 + 10 * MIN)
    assert (await env.issue("obs:restart_loop")).status == "untriaged"
    await env.run(T0 + 15 * MIN)
    cleared = await env.issue("obs:restart_loop")
    assert cleared.status == "resolved"
    assert await env.events(cleared.id) == ["created", "resolved"]


async def test_unhealthy_only_after_five_minutes(env: Env) -> None:
    env.fake.add("app", health="unhealthy")
    for minutes in (0, 2, 4):
        await env.run(T0 + minutes * MIN)
        assert "obs:unhealthy" not in await env.issue_keys()
    await env.run(T0 + 5 * MIN)
    unhealthy = await env.issue("obs:unhealthy")
    assert (unhealthy.hard_rule, unhealthy.status) == (True, "untriaged")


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
    assert status[("db", "obs:exited")] == ("untriaged", 3)


async def test_flood_is_truncated_bounded_and_observed(env: Env) -> None:
    env.fake.add("chatty", lines=[info(f"tick {i}") for i in range(120_000)])
    s = await run_once(env.engine, env.sources, now_ms=T0)
    assert s.truncated_streams == 1 and s.events_read == 50_000
    assert "obs:flood" in await env.issue_keys()
    s2 = await run_once(env.engine, env.sources, now_ms=T0 + 300_000)
    assert s2.events_read == 50_000
    [served] = await env.rows(schema.patterns)
    assert served.count == 100_000
    s3 = await env.run(T0 + 10 * MIN)
    assert (s3.events_read, s3.truncated_streams) == (20_000, 0)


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
    # No information is not quiet: a day without the source resolves none of its issues.
    await env.run(T0 + DAY + MIN)
    assert (await env.issue(fp_of("ERROR job 4 failed", env))).status == "untriaged"
    assert (await env.issue("obs:unreachable")).count == 2

    env.fake.fail(None)
    s = await env.run(T0 + DAY + 5 * MIN)
    assert (s.errors, s.events_read, s.new_issues) == ((), 1, 1)
    [source] = await env.rows(schema.sources)
    assert (source.unreachable_since_ms, source.last_error) == (None, None)
    assert source.last_ok_ms == T0 + DAY + 5 * MIN
    assert (await env.issue("obs:unreachable")).status == "untriaged"
    s = await env.run(T0 + DAY + 10 * MIN)
    assert s.events_read == 0
    assert (await env.issue("obs:unreachable")).status == "resolved"
    assert (await env.issue(fp_of("ERROR disk almost full", env))).count == 1


class BrokenStream:
    """A source that fails to read one stream's logs, with log text in the error it raises."""

    def __init__(self, inner: DockerSource, broken: str) -> None:
        self.inner = inner
        self.broken = broken

    async def list_streams(self) -> list[StreamInfo]:
        return await self.inner.list_streams()

    async def fetch_logs(self, stream: StreamInfo, **kwargs: Any) -> LogBatch:
        if stream.key == self.broken:
            raise RuntimeError('unparsable line: password="hunter2-very-secret"')
        return await self.inner.fetch_logs(stream, **kwargs)

    async def aclose(self) -> None:
        await self.inner.aclose()


async def test_one_failing_stream_does_not_stop_the_others(env: Env) -> None:
    env.fake.add("bad", lines=[err("job 4 failed")])
    env.fake.add("good", lines=[err("job 5 failed")])
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    sources: Mapping[int, Source] = {env.source_id: BrokenStream(inner, "bad")}
    s = await run_once(env.engine, sources, now_ms=T0)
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
    s = await run_once(env.engine, sources, now_ms=T0 + 10 * MIN)
    failed = await env.stream("bad")
    assert (failed.checkpoint, len(s.errors)) == (recovered.checkpoint, 1)
    assert failed.last_error == bad.last_error


async def test_issues_first_seen_during_learning_are_marked(env: Env) -> None:
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.sources).values(learning_until_ms=T0 + 3 * DAY))
    app = env.fake.add("app", lines=[err("job 4 failed")])
    await env.run(T0)
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.sources).values(learning_until_ms=T0 + 10 * MIN))
    env.fake.log(app, [err("job 5 failed"), err("disk almost full")], at_ms=T0 + 15 * MIN)
    await env.run(T0 + 20 * MIN)
    marked = {i.title: i.during_learning for i in await env.issues()}
    assert marked == {"ERROR job <n> failed": True, "ERROR disk almost full": False}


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


async def test_run_row_matches_the_summary(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed"), info("request served")])
    env.fake.add("chatty", lines=[info(f"tick {i}") for i in range(30)])
    await env.setting("pipeline.max_events_per_stream", 20)
    inner = env.sources[env.source_id]
    assert isinstance(inner, DockerSource)
    s = await run_once(env.engine, {env.source_id: BrokenStream(inner, "app")}, now_ms=T0)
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
    assert (second.id, second.error, s2.run_id) == (s.run_id + 1, None, s.run_id + 1)


async def test_a_disabled_or_unknown_source_is_not_read(env: Env) -> None:
    env.fake.add("app", lines=[err("job 4 failed")])
    async with env.engine.begin() as conn:
        await conn.execute(sa.update(schema.sources).values(enabled=False))
    inner = env.sources[env.source_id]
    s = await run_once(env.engine, {env.source_id: inner, env.source_id + 1: inner}, now_ms=T0)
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
