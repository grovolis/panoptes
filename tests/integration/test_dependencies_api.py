"""The Tuning page's dependencies: listed by name, added and removed, behind the session."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from seed import Seed


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def test_the_owner_adds_lists_and_removes_a_dependency(
    signed_in: AsyncClient, seed: Seed
) -> None:
    media = await seed.source("media")
    files = await seed.source("files")
    headers = await csrf_headers(signed_in)

    made = await signed_in.post(
        "/api/dependencies", json={"source_id": media, "on_source_id": files}, headers=headers
    )
    assert made.status_code == 201
    listed = (await signed_in.get("/api/dependencies")).json()
    assert listed["dependencies"] == [
        {
            "id": made.json()["id"],
            "host": {"id": media, "name": "media"},
            "on": {"id": files, "name": "files"},
            "origin": "owner",
            "created_ms": seed.now_ms,
        }
    ]
    assert [h["name"] for h in listed["hosts"]] == ["files", "media"]

    gone = await signed_in.delete(f"/api/dependencies/{made.json()['id']}", headers=headers)
    assert gone.status_code == 204
    assert (await signed_in.get("/api/dependencies")).json()["dependencies"] == []
    again = await signed_in.delete(f"/api/dependencies/{made.json()['id']}", headers=headers)
    assert again.status_code == 404


async def test_a_dependency_that_cannot_be_is_refused_in_words(
    signed_in: AsyncClient, seed: Seed
) -> None:
    media = await seed.source("media")
    headers = await csrf_headers(signed_in)
    for body, status, detail in (
        ({"source_id": media, "on_source_id": media}, 422, "A host cannot depend on itself."),
        ({"source_id": media, "on_source_id": 999}, 422, "No such host."),
        ({"source_id": media}, 422, None),
        ({"source_id": True, "on_source_id": media}, 422, None),
        ({"source_id": media, "on_source_id": 2, "x": 1}, 422, None),
    ):
        refused = await signed_in.post("/api/dependencies", json=body, headers=headers)
        assert refused.status_code == status
        if detail is not None:
            assert refused.json()["detail"] == detail


async def test_dependencies_need_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/dependencies")).status_code == 401
