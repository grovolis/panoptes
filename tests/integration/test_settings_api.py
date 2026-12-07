import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner, csrf_headers, sign_in
from panoptes.db.schema import settings as settings_table
from panoptes.store.settings import pipeline_bounds, pipeline_defaults, set_setting

INVALID = "Some settings are not valid."


@pytest.fixture
async def client_signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def patch(client: AsyncClient, body: object) -> Response:
    return await client.patch(
        "/api/settings/pipeline", json=body, headers=await csrf_headers(client)
    )


async def stored(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(settings_table.c.key, cast(settings_table.c.value, Text)))
        return {key: json.loads(value) for key, value in rows}


async def test_settings_round_trip_and_bounds(client_signed_in: AsyncClient) -> None:
    r = await client_signed_in.get("/api/settings/pipeline")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"values", "defaults", "bounds", "lengths", "after_restart"}
    assert body["values"] == body["defaults"] == pipeline_defaults()
    assert body["bounds"] == {name: [low, high] for name, (low, high) in pipeline_bounds().items()}
    assert body["lengths"] == {"ha_expected_offline_label": [1, 60]}
    assert set(body["bounds"]) == set(body["values"]) - {
        "triage_first_sightings",
        "ha_expected_offline_label",
    }
    assert body["values"]["ha_expected_offline_label"] == "expected_offline"
    assert body["values"]["first_read_entries"] == 500
    assert body["values"]["triage_first_sightings"] is False
    assert body["after_restart"] == []
    assert body["values"]["min_level"] == 30

    r = await patch(
        client_signed_in, {"interval_seconds": 600, "min_level": 40, "escalation_multiple": 2.5}
    )
    assert r.status_code == 200
    values = r.json()["values"]
    assert values["interval_seconds"] == 600 and values["min_level"] == 40
    assert values["escalation_multiple"] == 2.5
    assert (await client_signed_in.get("/api/settings/pipeline")).json()["values"] == values
    assert r.json()["defaults"]["interval_seconds"] == 300

    low, high = pipeline_bounds()["interval_seconds"]
    for value in (low - 1, high + 1, "600", True, None, 1.5):
        r = await patch(client_signed_in, {"interval_seconds": value})
        assert r.status_code == 422
        assert r.json() == {
            "detail": INVALID,
            "fields": {"interval_seconds": f"Must be a whole number from {low} to {high}."},
        }


async def test_the_expected_offline_label_is_changed_as_text(
    client_signed_in: AsyncClient,
) -> None:
    r = await patch(client_signed_in, {"ha_expected_offline_label": "away"})
    assert r.status_code == 200
    assert r.json()["values"]["ha_expected_offline_label"] == "away"
    # Spaces around it would match no label, so they are not kept.
    r = await patch(client_signed_in, {"ha_expected_offline_label": "  away for winter "})
    assert r.status_code == 200
    assert r.json()["values"]["ha_expected_offline_label"] == "away for winter"
    r = await patch(client_signed_in, {"ha_expected_offline_label": "x" * 61})
    assert r.status_code == 422
    assert r.json() == {
        "detail": INVALID,
        "fields": {"ha_expected_offline_label": "Must be text of 1 to 60 characters."},
    }


async def test_settings_never_show_or_take_lease_keys(
    client_signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    lease = {"holder": "abc", "expires_ms": 1}
    async with engine.begin() as conn:
        await set_setting(conn, "lease.run", lease)
        await set_setting(conn, "pipeline.not_a_setting", 5)
    r = await client_signed_in.get("/api/settings/pipeline")
    assert "lease" not in r.text and "not_a_setting" not in r.text
    r = await patch(client_signed_in, {"lease.run": {}})
    assert r.status_code == 422
    assert r.json() == {"detail": INVALID, "fields": {"lease.run": "Not a setting."}}
    assert (await stored(engine))["lease.run"] == lease


async def test_settings_patch_is_all_or_nothing(
    client_signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    before = await stored(engine)
    r = await patch(client_signed_in, {"interval_seconds": 600, "samples_first": 0})
    assert r.status_code == 422 and set(r.json()["fields"]) == {"samples_first"}
    assert await stored(engine) == before
    body = (await client_signed_in.get("/api/settings/pipeline")).json()
    assert body["values"]["interval_seconds"] == 300


async def test_settings_refusals_are_bounded(client_signed_in: AsyncClient) -> None:
    # A key is echoed cut short, and never more than a page of them.
    r = await patch(client_signed_in, {"k" * 500: 1})
    assert r.status_code == 422
    [name] = r.json()["fields"]
    assert name == "k" * 80
    r = await patch(client_signed_in, {f"junk{i}": 1 for i in range(50)})
    assert r.status_code == 422 and len(r.json()["fields"]) == 50
    # Larger bodies are refused before any key is looked at.
    r = await patch(client_signed_in, {f"junk{i}": 1 for i in range(51)})
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}
    r = await patch(client_signed_in, {"interval_seconds": "x" * 20_000})
    assert r.status_code == 413 and "xxxx" not in r.text

    async def chunks() -> AsyncIterator[bytes]:
        # Sent without a length, so that only counting what arrives can stop it.
        yield b'{"interval_seconds": "'
        for _ in range(20):
            yield b"x" * 1_000

    r = await client_signed_in.patch(
        "/api/settings/pipeline", content=chunks(), headers=await csrf_headers(client_signed_in)
    )
    assert r.status_code == 413
    # A superscript two counts as a digit to `str.isdigit`, and `int` cannot read it.
    headers = {k.encode(): v.encode() for k, v in (await csrf_headers(client_signed_in)).items()}
    r = await client_signed_in.patch(
        "/api/settings/pipeline",
        content=b'{"min_level": 40}',
        headers=headers | {b"content-length": "\u00b2".encode("latin-1")},
    )
    assert r.status_code == 200
    for body in ([1, 2], "interval_seconds", None):
        r = await patch(client_signed_in, body)
        assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}
    r = await client_signed_in.patch(
        "/api/settings/pipeline",
        content=b"{" * 5_000,
        headers=await csrf_headers(client_signed_in),
    )
    assert r.status_code == 422
    r = await client_signed_in.patch(
        "/api/settings/pipeline",
        content=b"[" * 4_000 + b"]" * 4_000,
        headers=await csrf_headers(client_signed_in),
    )
    assert r.status_code == 422


async def test_settings_need_a_session_and_the_page_token(
    client: AsyncClient, client_signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    before = await stored(engine)
    r = await client_signed_in.patch("/api/settings/pipeline", json={"interval_seconds": 600})
    assert r.status_code == 403
    await client_signed_in.post("/api/auth/sign-out", headers=await csrf_headers(client_signed_in))
    assert (await client.get("/api/settings/pipeline")).status_code == 401
    assert (await patch(client, {"interval_seconds": 600})).status_code == 401
    assert await stored(engine) == before


@pytest.mark.parametrize(
    ("name", "default", "low", "high"),
    [
        ("keep_runs_days", 90, 7, 3_650),
        ("keep_resolved_days", 90, 7, 3_650),
        ("keep_digests_days", 365, 30, 3_650),
        ("keep_placeholders_days", 180, 30, 3_650),
        ("keep_gone_days", 7, 1, 365),
    ],
)
async def test_the_keeping_periods_round_trip_within_their_bounds(
    client_signed_in: AsyncClient, name: str, default: int, low: int, high: int
) -> None:
    body = (await client_signed_in.get("/api/settings/pipeline")).json()
    assert body["values"][name] == body["defaults"][name] == default
    assert body["bounds"][name] == [low, high]
    for value in (low, high):
        r = await patch(client_signed_in, {name: value})
        assert r.status_code == 200
        assert r.json()["values"][name] == value
    for value in (low - 1, high + 1):
        r = await patch(client_signed_in, {name: value})
        assert r.status_code == 422
        assert r.json()["fields"] == {name: f"Must be a whole number from {low} to {high}."}
