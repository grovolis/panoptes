"""The made-up hub the documentation's screenshots are taken from shows what the pictures need."""

from collections.abc import AsyncIterator

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, csrf_headers
from panoptes.api.app import create_app
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from scene import PASSWORD, TOTP_SECRET, USERNAME, Scene, build_scene

NOW = 1_796_198_400_000  # 2026-12-02, mid-morning in London


@pytest.fixture
async def scene_client(
    settings: Settings, engine: AsyncEngine, box: SecretBox
) -> AsyncIterator[tuple[AsyncClient, Scene]]:
    scene = await build_scene(engine, box, NOW)
    clock = Clock(NOW)
    app = create_app(settings, engine, box=box, clock=clock, sources={})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        body = {
            "username": USERNAME,
            "password": PASSWORD,
            "code": pyotp.TOTP(TOTP_SECRET).at(NOW // 1000),
        }
        signed = await client.post(
            "/api/auth/sign-in", json=body, headers=await csrf_headers(client)
        )
        assert signed.status_code == 200, signed.text
        yield client, scene


async def test_the_overview_has_needs_hosts_and_a_settled_upgrade(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    dashboard = (await client.get("/api/dashboard")).json()
    assert dashboard["verdict"]["needs"] == 3
    assert len(dashboard["sources"]) == 5
    assert {s["network"] for s in dashboard["sources"]} == {"Home", "Office", "Cloud"}
    assert dashboard["model"]["state"] == "on"
    windows = (await client.get("/api/maintenance")).json()["windows"]
    assert [(w["began"], w["stopped"]) for w in windows] == [(4, 4)]


async def test_every_group_of_the_issues_page_has_rows(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, _ = scene_client
    for bucket in ("needs", "live", "wait", "stopped", "aside"):
        body = (await client.get("/api/issues", params={"bucket": bucket})).json()
        assert body["issues"], bucket
    totals = (await client.get("/api/issues", params={"bucket": "live"})).json()["totals"]
    assert totals["suggestions"] >= 3


async def test_the_issue_page_has_an_assessment_and_lines(
    scene_client: tuple[AsyncClient, Scene],
) -> None:
    client, scene = scene_client
    detail = (await client.get(f"/api/issues/{scene.issues['disk']}")).json()
    assert detail["assessment"]["action"] == "fix"
    assert detail["agent_details"]
    assert detail["samples"]


async def test_sign_in_leads_with_a_passkey_at_localhost(
    settings: Settings, engine: AsyncEngine, box: SecretBox
) -> None:
    await build_scene(engine, box, NOW)
    app = create_app(settings, engine, box=box, clock=Clock(NOW), sources={})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        state = (await client.get("/api/auth/state")).json()
    assert state["passkey"] is True
