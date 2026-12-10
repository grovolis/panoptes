"""A pass marks a stream logging far more than it usually does, and ends the mark once it calms."""

import itertools
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX
from fakes.docker import FakeContainer, FakeDocker, client_for
from panoptes.db import schema
from panoptes.pipeline.runner import run_once
from panoptes.pipeline.spikes import MIN_HOURS
from panoptes.sources.base import Source
from panoptes.sources.docker import DockerSource

MIN = 60_000
H = 60 * MIN
DAY = 24 * H
T0 = 1_767_323_045_000
HOUR = T0 - T0 % H


@dataclass
class World:
    engine: AsyncEngine
    docker: FakeDocker
    sources: dict[int, Source]
    ids: Any = None

    def add(self, name: str) -> FakeContainer:
        self.ids = self.ids or itertools.count(1)
        container = FakeContainer(id=f"{next(self.ids):012x}" + "0" * 52, name=name)
        self.docker.add(container)
        return container

    def log(self, container: FakeContainer, at_ms: int, lines: Sequence[str]) -> None:
        for n, text in enumerate(lines):
            container.lines.append((at_ms * 1_000_000 + n * 1_000, False, text.encode()))

    async def run(self, now_ms: int) -> None:
        summary = await run_once(self.engine, self.sources, now_ms=now_ms, box=BOX)
        assert summary.errors == ()

    async def spikes(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list(await conn.execute(sa.select(schema.spikes)))

    async def quiet_history(self, stream_name: str, events: int = 10) -> None:
        async with self.engine.begin() as conn:
            stream = (
                await conn.execute(
                    sa.select(schema.streams.c.id).where(schema.streams.c.name == stream_name)
                )
            ).scalar_one()
            # From three hours back, clear of the hour the first pass read.
            for n in range(3, MIN_HOURS + 3):
                hour = HOUR - n * H
                await conn.execute(
                    sa.insert(schema.stream_read_hours).values(stream_id=stream, hour_ms=hour)
                )
                await conn.execute(
                    sa.insert(schema.stream_hours).values(
                        stream_id=stream, hour_ms=hour, events=events, candidates=0
                    )
                )


@pytest.fixture
async def world(engine: AsyncEngine) -> AsyncIterator[World]:
    docker = FakeDocker()
    source = DockerSource(client_for(docker))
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
    yield World(engine, docker, {source_id: source})
    await source.aclose()


def burst(n: int) -> list[str]:
    return [f"WARNING retrying job {i}" for i in range(n - 50)] + [
        f"INFO request {i} served" for i in range(50)
    ]


async def test_a_stream_far_busier_than_usual_is_marked_with_what_grew(world: World) -> None:
    app = world.add("app")
    world.log(app, HOUR - 2 * H, ["INFO started"])
    await world.run(HOUR - 2 * H + MIN)
    await world.quiet_history("app")
    world.log(app, HOUR + MIN, burst(600))

    await world.run(HOUR + 5 * MIN)

    [spike] = await world.spikes()
    assert (spike.start_ms, spike.end_ms, spike.lines, spike.usual) == (HOUR, None, 600, 10)
    assert spike.times_usual == 60
    first = spike.top[0]
    assert first["count"] == 550
    assert first["example"] == "WARNING retrying job 0"


async def test_an_ordinary_hour_marks_nothing(world: World) -> None:
    app = world.add("app")
    world.log(app, HOUR - 2 * H, ["INFO started"])
    await world.run(HOUR - 2 * H + MIN)
    await world.quiet_history("app", events=100)
    world.log(app, HOUR + MIN, burst(600))

    await world.run(HOUR + 5 * MIN)

    assert await world.spikes() == []


async def test_a_spike_ends_an_hour_after_it_was_last_over_the_bar(world: World) -> None:
    app = world.add("app")
    world.log(app, HOUR - 2 * H, ["INFO started"])
    await world.run(HOUR - 2 * H + MIN)
    await world.quiet_history("app")
    world.log(app, HOUR + MIN, burst(600))
    await world.run(HOUR + 5 * MIN)
    world.log(app, HOUR + H + MIN, ["INFO calm"])
    await world.run(HOUR + H + 2 * MIN)
    [going] = await world.spikes()
    assert going.end_ms is None

    world.log(app, HOUR + H + 10 * MIN, ["INFO calm"])
    await world.run(HOUR + H + 6 * MIN)

    [ended] = await world.spikes()
    assert ended.end_ms == HOUR + 5 * MIN
