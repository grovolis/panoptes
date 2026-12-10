"""The window of lines a pass keeps around the first line of an issue that begins."""

import itertools
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.pipeline.windows import AFTER, KEEP, OPEN_MS, Cut, Tails
from panoptes.sources import local
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource
from panoptes.store import windows

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000


class Host:
    def __init__(self) -> None:
        self.docker = FakeDocker()
        self._ids = itertools.count(1)

    def add(self, name: str) -> FakeContainer:
        container = FakeContainer(id=f"{next(self._ids):012x}" + "0" * 52, name=name)
        self.docker.add(container)
        return container

    def log(self, container: FakeContainer, at_ms: int, lines: Sequence[str]) -> None:
        # A millisecond apart, so that each line has a time of its own in the window.
        for n, text in enumerate(lines):
            container.lines.append(((at_ms + n) * 1_000_000, False, text.encode()))


@dataclass
class World:
    engine: AsyncEngine
    host: Host
    sources: dict[int, Source]
    tails: Tails = field(default_factory=Tails)

    async def run(self, now_ms: int) -> RunSummary:
        return await run_once(self.engine, self.sources, now_ms=now_ms, box=BOX, tails=self.tails)

    async def issue(self, title: str) -> Any:
        async with self.engine.connect() as conn:
            found = await conn.execute(
                sa.select(schema.issues).where(schema.issues.c.title == title)
            )
            return found.one()

    async def windows(self, title: str) -> list[windows.Window]:
        issue = await self.issue(title)
        async with self.engine.connect() as conn:
            return await windows.for_issue(conn, issue.id)

    async def rows(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(await conn.execute(sa.select(schema.issue_windows)))


@pytest.fixture
async def world(engine: AsyncEngine) -> AsyncIterator[World]:
    host = Host()
    source = DockerSource(client_for(host.docker))
    async with engine.begin() as conn:
        found = await conn.execute(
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
        source_id = int(found.scalar_one())
    yield World(engine, host, {source_id: source})
    await source.aclose()


def texts(window: windows.Window) -> list[str]:
    return [text for _, text in window.lines]


async def test_a_new_issue_keeps_the_lines_around_its_first(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - 2 * MIN, ["INFO starting", "INFO connected", "ERROR disk full"])
    world.host.log(app, T0 - MIN, ["INFO retrying", "INFO gave up"])

    await world.run(T0)

    [window] = await world.windows("ERROR disk full")
    assert texts(window) == [
        "INFO starting",
        "INFO connected",
        "ERROR disk full",
        "INFO retrying",
        "INFO gave up",
    ]
    assert window.trigger == 2
    assert window.onset_ms == T0 - 2 * MIN + 2


async def test_an_issue_that_goes_on_keeps_no_more_windows(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["ERROR disk full"])
    await world.run(T0)
    world.host.log(app, T0 + MIN, ["INFO later", "ERROR disk full"])

    await world.run(T0 + 5 * MIN)

    assert len(await world.windows("ERROR disk full")) == 1


async def test_lines_before_come_from_the_pass_before(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["INFO one", "INFO two"])
    await world.run(T0)
    world.host.log(app, T0 + MIN, ["ERROR disk full"])

    await world.run(T0 + 5 * MIN)

    [window] = await world.windows("ERROR disk full")
    assert texts(window) == ["INFO one", "INFO two", "ERROR disk full"]


async def test_a_pass_without_the_tails_keeps_only_its_own_lines(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["INFO one"])
    await world.run(T0)
    world.host.log(app, T0 + MIN, ["ERROR disk full"])

    await run_once(world.engine, world.sources, now_ms=T0 + 5 * MIN, box=BOX)

    [window] = await world.windows("ERROR disk full")
    assert texts(window) == ["ERROR disk full"]


async def test_lines_after_come_from_the_next_pass_until_it_is_full(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["ERROR disk full", "INFO a"])
    await world.run(T0)
    world.host.log(app, T0 + MIN, [f"INFO more {n}" for n in range(AFTER + 5)])

    await world.run(T0 + 5 * MIN)

    [window] = await world.windows("ERROR disk full")
    assert texts(window)[:3] == ["ERROR disk full", "INFO a", "INFO more 0"]
    assert len(window.lines) == 1 + AFTER
    [row] = await world.rows()
    assert row.open_until_ms is None


async def test_a_window_closes_once_its_time_has_passed(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["ERROR disk full"])
    await world.run(T0)
    [row] = await world.rows()
    assert row.open_until_ms == T0 - MIN + OPEN_MS
    world.host.log(app, T0 - MIN + OPEN_MS + MIN, ["INFO too late"])

    await world.run(T0 + OPEN_MS + 5 * MIN)

    [window] = await world.windows("ERROR disk full")
    assert texts(window) == ["ERROR disk full"]
    [row] = await world.rows()
    assert row.open_until_ms is None


async def test_a_return_keeps_a_window_of_its_own(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["INFO before 0", "ERROR disk full"])
    await world.run(T0)
    # Quiet for a day resolves it, and the next line brings it back.
    await world.run(T0 + DAY)
    world.host.log(app, T0 + DAY + MIN, ["INFO before 1", "ERROR disk full"])

    await world.run(T0 + DAY + 5 * MIN)

    kept = await world.windows("ERROR disk full")
    assert [texts(w)[w.trigger - 1] for w in kept] == ["INFO before 1", "INFO before 0"]
    assert [w.onset_ms for w in kept] == [T0 + DAY + MIN + 1, T0 - MIN + 1]


async def test_only_the_newest_windows_of_an_issue_are_kept(world: World) -> None:
    app = world.host.add("app")
    world.host.log(app, T0 - MIN, ["ERROR disk full"])
    await world.run(T0)
    issue = await world.issue("ERROR disk full")
    async with world.engine.begin() as conn:
        for n in range(KEEP + 1):
            kept = Cut([(n, f"ERROR {n}")], 0, 0, n, full=True)
            await windows.add(conn, issue.id, issue.stream_id, n, kept, T0)

    found = await world.windows("ERROR disk full")

    assert [texts(w) for w in found] == [[f"ERROR {n}"] for n in range(KEEP, 0, -1)]


async def test_the_hub_keeps_the_tails_from_pass_to_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Tails] = []

    async def fake_run_once(*_args: Any, tails: Tails, **_kwargs: Any) -> None:
        seen.append(tails)

    monkeypatch.setattr(local, "run_once", fake_run_once)
    runs = local.LocalRuns(BOX)
    await runs(runner_engine(), {})
    await runs(runner_engine(), {})

    assert len(seen) == 2 and seen[0] is seen[1]


def runner_engine() -> Any:
    # LocalRuns hands the engine on untouched, so the fake run never needs a real one.
    return object()
