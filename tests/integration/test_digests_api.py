"""The digests the web app lists and shows."""

from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner, sign_in
from panoptes.db import schema
from seed import DAY, Seed

T = 1_800_000_000_000
# Returned as stored: the web app renders it as text.
HOSTILE = "<img src=x onerror=alert(1)> **now** @everyone"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def digest(seed: Seed, end_ms: int, **values: Any) -> int:
    row: dict[str, Any] = {
        "period_start_ms": end_ms - DAY,
        "period_end_ms": end_ms,
        "created_ms": end_ms + 10_000,
        "kind": "list",
        "reason": "no_key",
        "summary": None,
        "items": [],
        "counts": {"sources": {}, "muted": 0, "ignored": 0},
    }
    return await seed.insert(schema.digests, **(row | values))


async def deliveries(engine: AsyncEngine, digest_id: int, *statuses: str) -> None:
    async with engine.begin() as conn:
        notification = await conn.execute(
            sa.insert(schema.notifications)
            .values(kind="digest", created_ms=T, title="Digest", message={}, digest_id=digest_id)
            .returning(schema.notifications.c.id)
        )
        notification_id = notification.scalar_one()
        for status in statuses:
            await conn.execute(
                sa.insert(schema.deliveries).values(
                    notification_id=notification_id, status=status, attempts=1
                )
            )


async def test_digest_routes(signed_in: AsyncClient, engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    item = {
        "issue_id": 4,
        "title": HOSTILE,
        "source": "nas",
        "stream": "web",
        "category": "new",
        "severity": "alert",
        "count": 3,
        "summary": "The web server cannot reach its database.",
        "flapping": False,
        "known_since_learning": False,
    }
    older = await digest(seed, T - DAY)
    newer = await digest(
        seed,
        T,
        kind="summary",
        reason=None,
        summary={"broke": HOSTILE, "still_broken": "", "can_wait": ""},
        items=[item],
        counts={"sources": {"nas": {"web": {"new": 1}}}, "muted": 2, "ignored": 1, "learning": 4},
    )
    await deliveries(engine, newer, "sent", "failed")
    r = await signed_in.get("/api/digests")
    assert r.status_code == 200
    assert r.json() == {
        "digests": [
            {
                "id": newer,
                "period_start_ms": T - DAY,
                "period_end_ms": T,
                "created_ms": T + 10_000,
                "kind": "summary",
                "delivered": "failed",
            },
            {
                "id": older,
                "period_start_ms": T - 2 * DAY,
                "period_end_ms": T - DAY,
                "created_ms": T - DAY + 10_000,
                "kind": "list",
                "delivered": "none",
            },
        ]
    }
    detail = (await signed_in.get(f"/api/digests/{newer}")).json()
    assert detail["summary"] == {"broke": HOSTILE, "still_broken": "", "can_wait": ""}
    assert detail["items"] == [item]
    assert detail["counts"] == {"nas": {"web": {"new": 1}}}
    assert (detail["muted"], detail["ignored"], detail["learning"]) == (2, 1, 4)
    assert detail["reason_sentence"] is None
    listed = (await signed_in.get(f"/api/digests/{older}")).json()
    # A digest stored before the count was kept reads it as none.
    assert listed["learning"] == 0
    assert listed["reason_sentence"] == (
        "No key is stored for the digest's model provider, so it was made as a list."
    )
    assert listed["delivered"] == "none" and listed["summary"] is None
    for path in ("/api/digests/999", "/api/digests/nope", "/api/digests/0"):
        r = await signed_in.get(path)
        assert (r.status_code, r.json()) == (404, {"detail": "No such digest."})


async def test_the_list_pages_by_id(signed_in: AsyncClient, engine: AsyncEngine) -> None:
    seed = Seed(engine, T)
    ids = [await digest(seed, T - n * DAY) for n in range(35, 0, -1)]
    first = (await signed_in.get("/api/digests")).json()["digests"]
    assert [d["id"] for d in first] == ids[::-1][:30]
    rest = (await signed_in.get(f"/api/digests?before_id={first[-1]['id']}")).json()["digests"]
    assert [d["id"] for d in rest] == ids[::-1][30:]
    for bad in ("0", "x", "-1", "1.5"):
        r = await signed_in.get(f"/api/digests?before_id={bad}")
        assert r.status_code == 422
        assert r.json() == {"detail": "before_id must be a whole number from 1."}


async def test_a_digest_names_the_ones_before_and_after_it(
    signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    seed = Seed(engine, T)
    first = await digest(seed, T - 3 * DAY)
    gone = await digest(seed, T - 2 * DAY)
    middle = await digest(seed, T - DAY)
    last = await digest(seed, T)
    # A gap in the ids, as a digest removed by hand would leave.
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.digests).where(schema.digests.c.id == gone))

    async def neighbours(digest_id: int) -> tuple[Any, Any]:
        body = (await signed_in.get(f"/api/digests/{digest_id}")).json()
        return body["older"], body["newer"]

    assert await neighbours(first) == (None, {"id": middle, "period_end_ms": T - DAY})
    assert await neighbours(middle) == (
        {"id": first, "period_end_ms": T - 3 * DAY},
        {"id": last, "period_end_ms": T},
    )
    assert await neighbours(last) == ({"id": middle, "period_end_ms": T - DAY}, None)


@pytest.mark.parametrize(
    ("statuses", "word"),
    [
        ((), "none"),
        (("logged",), "logged"),
        (("sent", "logged"), "sent"),
        (("sent", "pending"), "pending"),
        (("sending",), "pending"),
        (("failed", "sent"), "failed"),
    ],
)
async def test_delivered_is_one_word(
    signed_in: AsyncClient, engine: AsyncEngine, statuses: tuple[str, ...], word: str
) -> None:
    found = await digest(Seed(engine, T), T)
    await deliveries(engine, found, *statuses)
    [row] = (await signed_in.get("/api/digests")).json()["digests"]
    assert row["delivered"] == word


async def test_the_routes_need_a_session(client: AsyncClient) -> None:
    for path in ("/api/digests", "/api/digests/1"):
        r = await client.get(path)
        assert (r.status_code, r.json()) == (401, {"detail": "Sign in first."})
