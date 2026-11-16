import json
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import BOX, Owner, csrf_headers, sign_in
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.db.schema import settings as settings_table
from panoptes.store.settings import VOLUME_PRESETS, pipeline_defaults

INVALID = "Some settings are not valid."


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def put(client: AsyncClient, body: object) -> Response:
    return await client.put("/api/settings/volume", json=body, headers=await csrf_headers(client))


async def stored(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(settings_table.c.key, cast(settings_table.c.value, Text)))
        return {key: json.loads(value) for key, value in rows}


async def test_volume_route(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/settings/volume")
    assert r.status_code == 200
    assert r.json() == {
        "preset": "balanced",
        "presets": {name: dict(values) for name, values in VOLUME_PRESETS.items()},
    }

    r = await put(signed_in, {"preset": "thorough"})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"preset", "values", "defaults", "bounds", "lengths", "after_restart"}
    assert body["preset"] == "thorough" and body["defaults"] == pipeline_defaults()
    assert {name: body["values"][name] for name in VOLUME_PRESETS["thorough"]} == dict(
        VOLUME_PRESETS["thorough"]
    )
    assert body["values"]["triage_first_sightings"] is True
    assert (await signed_in.get("/api/settings/volume")).json()["preset"] == "thorough"

    # Any field edited by hand makes it custom.
    r = await signed_in.patch(
        "/api/settings/pipeline",
        json={"triage_samples": 9},
        headers=await csrf_headers(signed_in),
    )
    assert r.status_code == 200
    assert (await signed_in.get("/api/settings/volume")).json()["preset"] == "custom"
    assert (await put(signed_in, {"preset": "balanced"})).json()["preset"] == "balanced"


@pytest.mark.parametrize(
    "body",
    [
        {"preset": "custom"},
        {"preset": "Frugal"},
        {"preset": 1},
        {"preset": None},
    ],
)
async def test_a_preset_that_is_not_one_is_refused_and_nothing_changes(
    signed_in: AsyncClient, engine: AsyncEngine, body: object
) -> None:
    before = await stored(engine)
    r = await put(signed_in, body)
    assert r.status_code == 422
    assert r.json() == {
        "detail": INVALID,
        "fields": {"preset": "Must be frugal, balanced or thorough."},
    }
    assert await stored(engine) == before


@pytest.mark.parametrize("body", [{}, {"preset": "frugal", "extra": 1}, ["frugal"], "frugal"])
async def test_a_body_that_is_not_a_choice_is_refused(signed_in: AsyncClient, body: object) -> None:
    r = await put(signed_in, body)
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}
    r = await signed_in.put(
        "/api/settings/volume", content=b"{", headers=await csrf_headers(signed_in)
    )
    assert r.status_code == 422


async def test_the_volume_needs_a_session_and_the_page_token(
    client: AsyncClient, signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    before = await stored(engine)
    r = await signed_in.put("/api/settings/volume", json={"preset": "frugal"})
    assert r.status_code == 403
    await signed_in.post("/api/auth/sign-out", headers=await csrf_headers(signed_in))
    assert (await client.get("/api/settings/volume")).status_code == 401
    assert (await put(client, {"preset": "frugal"})).status_code == 401
    assert await stored(engine) == before


async def test_frugal_runs_at_fifteen_minutes_without_a_restart(
    signed_in: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    r = await put(signed_in, {"preset": "frugal"})
    assert r.status_code == 200
    assert r.json()["after_restart"] == []
    assert r.json()["values"]["interval_seconds"] == 900
    restarted = create_app(settings.model_copy(update={"docker_host": None}), engine, box=BOX)
    async with restarted.router.lifespan_context(restarted):
        assert restarted.state.scheduler.interval_seconds == 900
