"""Two Home Assistant instances watched by one hub, over the fakes and through the HTTP app: the
owner adds both from the Hosts page's route, each is read into streams of its own, a device
offline on one is an issue of that one only, a third at an address already watched or under a
name already taken is refused, and removing one leaves the other as it was."""

from datetime import datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Clock, Owner, csrf_headers, sign_in
from fakes.home_assistant import TOKEN, FakeHomeAssistant, config_entry, device, entity, state
from panoptes.api.sources import NAME_TAKEN, URL_WATCHED
from panoptes.pipeline.runner import RunSummary, run_once
from panoptes.sources.home_assistant import HomeAssistantSource
from panoptes.store import pipeline as store
from panoptes.store.secrets import has_secret

MIN = 60_000
LAMP = "A device is offline in Home Assistant: Example lamp"


def millis(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


@pytest.fixture
def clock(fake_home_assistant: FakeHomeAssistant) -> Clock:
    # A minute ahead of the fakes' newest entry, so that every entry is in the past.
    return Clock(millis(fake_home_assistant.now) + MIN)


def lamp_offline(fake: FakeHomeAssistant) -> None:
    fake.config_entries = [config_entry("entry0001", "example_lights", "Example lights")]
    fake.devices = [device("device0001", "Example lamp", ["entry0001"])]
    fake.entities = [entity("light.example_lamp", "device0001")]
    fake.states = [state("light.example_lamp", "unavailable")]


async def call(client: AsyncClient, method: str, path: str, body: Any = None) -> Any:
    r = await client.request(method, path, json=body, headers=await csrf_headers(client))
    assert r.is_success, r.text
    return r.json() if r.content else None


async def issues(client: AsyncClient, kind: str) -> list[dict[str, Any]]:
    r = await client.get("/api/issues", params={"status": "all", "kind": kind, "limit": 200})
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["issues"]
    return found


async def test_two_home_assistants_beside_each_other(
    app: FastAPI,
    client: AsyncClient,
    engine: AsyncEngine,
    clock: Clock,
    account: Owner,
    fake_home_assistant: FakeHomeAssistant,
    second_home_assistant: FakeHomeAssistant,
) -> None:
    house, cabin = fake_home_assistant, second_home_assistant
    lamp_offline(cabin)
    assert (await sign_in(client, account)).status_code == 200
    add = "/api/sources/home-assistant"
    first = await call(
        client, "POST", add, {"name": "House", "url": house.base_url, "token": TOKEN}
    )
    second = await call(
        client, "POST", add, {"name": "Cabin", "url": cabin.base_url, "token": TOKEN}
    )

    # A third is refused for a name or an address one of the two already has.
    again = {"name": "house", "url": cabin.base_url, "token": TOKEN}
    r = await client.post(add, json=again, headers=await csrf_headers(client))
    assert r.json()["fields"] == {"name": NAME_TAKEN, "url": URL_WATCHED}

    live = app.state.live_sources
    await live.start()
    try:
        opened = live.opened
        assert set(opened) == {first["id"], second["id"]}
        for source in opened.values():
            assert isinstance(source, HomeAssistantSource)
            source._clock = lambda: clock.now_ms * 1_000_000

        async def once(engine: AsyncEngine, sources: Any, *, requested: bool = False) -> RunSummary:
            return await run_once(
                engine, sources, now_ms=clock.now_ms, box=BOX, requested=requested
            )

        # An offline device is raised once two passes running have found it.
        for _ in range(2):
            clock.now_ms += MIN
            summary: RunSummary = await live.runs(once)(engine, live.opened)
            assert summary.errors == ()

        # Each instance has streams of its own, read from its own address.
        async with engine.connect() as conn:
            for source_id in (first["id"], second["id"]):
                assert await store.get_stream(conn, source_id, "core") is not None
        assert house.requests and cabin.requests

        # The lamp is offline in the cabin, and is an issue of the cabin alone.
        found = [i for i in await issues(client, "observation") if i["title"] == LAMP]
        assert [i["source"]["name"] for i in found] == ["Cabin"]
    finally:
        await live.close()

    # Removing the cabin leaves the house, its streams and its token as they were.
    await call(client, "DELETE", f"/api/sources/{second['id']}")
    async with engine.connect() as conn:
        assert await store.get_stream(conn, first["id"], "core") is not None
        assert await has_secret(conn, store.ha_token_name(first["id"]))
        assert not await has_secret(conn, store.ha_token_name(second["id"]))
    assert not [i for i in await issues(client, "observation") if i["title"] == LAMP]
    listed = (await client.get("/api/sources")).json()["sources"]
    assert [s["name"] for s in listed if s["kind"] == "home_assistant"] == ["House"]
