"""The corpora as the pipeline sees them.

The unit tests feed the corpora to one stage at a time, as bare text. Here every line is written
by a container of the fake Docker Engine, as a logger writes it, behind a prefix, on stdout or
stderr, read back through Docker's framing, joined, redacted, sorted and stored by `run_once`,
and the assertions are on what the database holds.
"""

import itertools
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from corpus import secrets as secret_corpus
from corpus.fingerprints import GROUPS
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.config import Settings
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.docker import DockerSource
from panoptes.store.settings import set_setting

MIN = 60_000
H = 60 * MIN
T0 = 1_767_323_045_000
Line = tuple[int, bool, str]  # time in nanoseconds, whether on stderr, text
PREFIXES = ("ERROR ", "2026-11-10 10:00:00 ERROR [app] ", "web-1  | WARN  ")


@dataclass
class Host:
    engine: AsyncEngine
    data_dir: Path
    docker: FakeDocker
    source: DockerSource
    source_id: int

    def add(self, name: str, lines: Sequence[Line]) -> FakeContainer:
        number = len(self.docker.containers) + 1
        container = FakeContainer(id=f"{number:012x}" + "0" * 52, name=name)
        container.lines.extend((ts_ns, stderr, text.encode()) for ts_ns, stderr, text in lines)
        return self.docker.add(container)

    async def run(self, now_ms: int = T0) -> RunSummary:
        return await run_once(self.engine, {self.source_id: self.source}, now_ms=now_ms, box=BOX)

    async def setting(self, name: str, value: object) -> None:
        async with self.engine.begin() as conn:
            await set_setting(conn, f"pipeline.{name}", value)

    async def stored_text(self) -> dict[str, list[str]]:
        """Every title and sample stored, by the name of the container it came from."""
        issues, streams, samples = schema.issues, schema.streams, schema.issue_samples
        query = sa.select(streams.c.name, issues.c.title, samples.c.text).select_from(
            issues.join(streams, streams.c.id == issues.c.stream_id).join(
                samples, samples.c.issue_id == issues.c.id
            )
        )
        stored: dict[str, list[str]] = {}
        async with self.engine.connect() as conn:
            for name, title, text in await conn.execute(query):
                stored.setdefault(name, []).extend([title, text])
        return stored

    async def issue_keys(self) -> list[tuple[str, str]]:
        issues, streams = schema.issues, schema.streams
        query = sa.select(streams.c.name, issues.c.key).select_from(
            issues.join(streams, streams.c.id == issues.c.stream_id)
        )
        async with self.engine.connect() as conn:
            return [(name, key) for name, key in await conn.execute(query)]

    def database_bytes(self) -> bytes:
        return b"".join(p.read_bytes() for p in self.data_dir.glob("panoptes.db*"))


@pytest.fixture
async def host(settings: Settings, engine: AsyncEngine) -> AsyncIterator[Host]:
    docker = FakeDocker()
    source = DockerSource(client_for(docker))
    async with engine.begin() as conn:
        result = await conn.execute(
            sa.insert(schema.sources)
            .values(
                kind="docker_local",
                name="local",
                config={},
                created_ms=T0 - 10 * 24 * H,
                first_read_ms=T0 - 7 * 24 * H,
                first_look_ms=T0 - 7 * 24 * H,
            )
            .returning(schema.sources.c.id)
        )
        source_id = int(result.scalar_one())
    yield Host(engine, settings.data_dir, docker, source, source_id)
    await source.aclose()


def _secret_cases() -> list[tuple[str, list[str]]]:
    found: dict[str, list[str]] = {}
    for name in sorted(dir(secret_corpus)):
        cases = getattr(secret_corpus, name)
        if name.endswith("CASES") and isinstance(cases, list):
            found.update(cases)
    return list(found.items())


def _written(
    text: str, prefix: str, start_ns: int, *, stderr: bool, every_line: bool = False
) -> list[Line]:
    return [
        (start_ns + i * 1_000, stderr, f"{prefix}{line}" if i == 0 or every_line else line)
        for i, line in enumerate(text.split("\n"))
    ]


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_no_secret_of_the_corpus_is_stored_behind_a_log_prefix(
    host: Host, prefix: str
) -> None:
    cases = _secret_cases()
    start_ns = (T0 - 10 * MIN) * 1_000_000
    for number, (text, _) in enumerate(cases):
        # Half the cases on stderr, so that both of Docker's framed streams are read.
        lines = _written(text, prefix, start_ns, stderr=number % 2 == 1)
        host.add(f"case{number}", lines)
    s = await host.run()
    assert s.errors == () and s.candidates >= len(cases)
    stored = await host.stored_text()
    leaks = [
        (text, secret)
        for number, (text, secrets) in enumerate(cases)
        for secret in secrets
        if any(secret in kept for kept in stored.get(f"case{number}", []))
    ]
    assert leaks == []


async def test_a_private_key_whose_every_line_carries_a_level_is_not_stored(host: Host) -> None:
    blocks = [
        (text, secrets)
        for text, secrets in _secret_cases()
        if "PRIVATE KEY" in text and "\n" in text
    ]
    assert blocks
    start_ns = (T0 - 10 * MIN) * 1_000_000
    for number, (text, _) in enumerate(blocks):
        host.add(f"key{number}", _written(text, "ERROR ", start_ns, stderr=True, every_line=True))
    await host.run()
    stored = await host.stored_text()
    blob = host.database_bytes()
    for number, (_, secrets) in enumerate(blocks):
        for secret in secrets:
            assert not any(secret in kept for kept in stored.get(f"key{number}", []))
            assert secret.encode() not in blob


async def test_each_problem_of_the_fingerprint_corpus_is_one_issue(host: Host) -> None:
    start_ns = (T0 - 10 * MIN) * 1_000_000
    for number, group in enumerate(GROUPS):
        lines: list[Line] = []
        for event in group:
            first_ns = start_ns + len(lines) * 1_000_000
            lines += _written(event, "", first_ns, stderr=number % 2 == 0)
        host.add(f"group{number}", lines)
    await host.run()
    per_stream = sorted(
        (name, len(list(keys)))
        for name, keys in itertools.groupby(
            sorted(k for k in await host.issue_keys() if not k[1].startswith("obs:")),
            key=lambda k: k[0],
        )
    )
    assert [name for name, count in per_stream if count > 1] == []
    assert len(per_stream) > len(GROUPS) // 2


async def test_a_trace_on_stderr_is_one_issue_whatever_stdout_writes_meanwhile(host: Host) -> None:
    start_ns = (T0 - 10 * MIN) * 1_000_000
    trace = [
        "ERROR request failed",
        "Traceback (most recent call last):",
        '  File "app.py", line 3, in handle',
        "ValueError: bad value",
    ]
    lines: list[Line] = []
    for run in range(3):
        at = start_ns + run * 1_000_000_000
        lines += [(at + i * 2_000, True, text) for i, text in enumerate(trace)]
        # A request served on stdout between two lines of the trace, by time.
        lines.append((at + 3_000, False, f"INFO served /item/{run}"))
    host.add("app", sorted(lines))
    s = await host.run()
    logs = [k for k in await host.issue_keys() if not k[1].startswith("obs:")]
    assert (s.events_read, len(logs)) == (6, 1)


async def test_a_busy_container_read_for_the_first_time_is_not_flooding(host: Host) -> None:
    await host.setting("max_events_per_stream", 2_000)
    # A line every two seconds for the last ten hours: more than one read takes, written slowly.
    start_ns = (T0 - 10 * H) * 1_000_000
    host.add(
        "proxy",
        [(start_ns + i * 2_000_000_000, False, f"INFO request {i} served") for i in range(18_000)],
    )
    s = await host.run()
    assert s.truncated_streams == 1
    assert ("proxy", "obs:flood") not in await host.issue_keys()
