import logging
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.crypto import SecretBox
from panoptes.store import facts
from panoptes.store.facts import EMPTY, FULL, HOLDS_SECRET, MAX_FACTS, TOO_LONG
from panoptes.store.model import key_name
from panoptes.store.secrets import put_secret
from seed import Seed

NO_SUCH_FACT = {"detail": "No such fact."}
NO_SUCH_SCOPE = {"detail": "No such host or stream."}
KEY = "kr-plainword-123456"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def post(client: AsyncClient, body: Any) -> Any:
    return await client.post("/api/facts", json=body, headers=await csrf_headers(client))


async def put(client: AsyncClient, fact_id: int | str, body: Any) -> Any:
    return await client.put(f"/api/facts/{fact_id}", json=body, headers=await csrf_headers(client))


async def delete(client: AsyncClient, fact_id: int | str) -> Any:
    return await client.delete(f"/api/facts/{fact_id}", headers=await csrf_headers(client))


async def stored(engine: AsyncEngine) -> list[facts.Fact]:
    async with engine.connect() as conn:
        return await facts.all_facts(conn)


async def test_lists_a_fact_of_each_scope_with_what_it_is_about(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "backup")
    async with engine.begin() as conn:
        hub = await facts.add(conn, text="One hub.", now_ms=clock.now_ms)
        host = await facts.add(conn, text="One host.", source_id=source, now_ms=clock.now_ms)
        one = await facts.add(
            conn,
            text="One stream.",
            stream_id=stream,
            now_ms=clock.now_ms,
            origin="suggestion",
        )
        await facts.mark_used(conn, [one], clock.now_ms + 5)

    r = await signed_in.get("/api/facts")

    assert r.status_code == 200, r.text
    assert r.json() == {
        "facts": [
            {
                "id": hub,
                "scope": "hub",
                "source_id": None,
                "stream_id": None,
                "name": None,
                "host": None,
                "text": "One hub.",
                "origin": "owner",
                "created_ms": clock.now_ms,
                "last_used_ms": None,
            },
            {
                "id": host,
                "scope": "source",
                "source_id": source,
                "stream_id": None,
                "name": "nas",
                "host": "nas",
                "text": "One host.",
                "origin": "owner",
                "created_ms": clock.now_ms,
                "last_used_ms": None,
            },
            {
                "id": one,
                "scope": "stream",
                "source_id": source,
                "stream_id": stream,
                "name": "backup",
                "host": "nas",
                "text": "One stream.",
                "origin": "suggestion",
                "created_ms": clock.now_ms,
                "last_used_ms": clock.now_ms + 5,
            },
        ]
    }


async def test_nothing_stored_is_an_empty_list(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/facts")
    assert (r.status_code, r.json()) == (200, {"facts": []})


async def test_adds_a_fact_for_the_hub_a_host_and_a_stream(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source("nas")
    stream = await seed.stream(source, "backup")

    ids = []
    for body in (
        {"text": "  Hub note. "},
        {"text": "Host note.", "source_id": source},
        {"text": "Stream note.", "stream_id": stream},
    ):
        r = await post(signed_in, body)
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])

    found = await stored(engine)
    assert [f.id for f in found] == ids
    assert [f.text for f in found] == ["Hub note.", "Host note.", "Stream note."]
    assert [(f.source_id, f.stream_id) for f in found] == [
        (None, None),
        (source, None),
        (source, stream),
    ]
    assert {f.origin for f in found} == {"owner"}
    assert {f.created_ms for f in found} == {clock.now_ms}


@pytest.mark.parametrize(
    "scope",
    [
        {"source_id": 9999},
        {"stream_id": 9999},
        {"source_id": 9999, "stream_id": 9999},
        # Past what SQLite can hold, so never an id it has.
        {"source_id": 2**63},
        {"source_id": -(2**63) - 1},
        {"stream_id": 2**63},
        {"stream_id": -(2**63) - 1},
        {"source_id": 0},
    ],
)
async def test_an_unknown_scope_is_not_found(
    signed_in: AsyncClient, engine: AsyncEngine, scope: dict[str, int]
) -> None:
    r = await post(signed_in, {"text": "Somewhere.", **scope})
    assert (r.status_code, r.json()) == (404, NO_SUCH_SCOPE)
    assert await stored(engine) == []


async def test_a_stream_of_another_source_is_not_found(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    one = await seed.source("nas")
    other = await seed.source("pi")
    stream = await seed.stream(one, "backup")

    r = await post(signed_in, {"text": "Mixed.", "source_id": other, "stream_id": stream})

    assert (r.status_code, r.json()) == (404, NO_SUCH_SCOPE)
    assert await stored(engine) == []


@pytest.mark.parametrize(
    ("text", "sentence"),
    [
        ("", EMPTY),
        ("   \n ", EMPTY),
        ("x" * 301, TOO_LONG),
        ("Token ghp_" + "a1B2c3D4e5" * 4, HOLDS_SECRET),
    ],
)
async def test_a_text_that_is_not_allowed_is_refused_with_a_sentence(
    signed_in: AsyncClient, engine: AsyncEngine, text: str, sentence: str
) -> None:
    r = await post(signed_in, {"text": text})

    assert (r.status_code, r.json()) == (422, {"detail": sentence})
    assert await stored(engine) == []


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"text": 5},
        {"text": None},
        {"text": "ok", "origin": "suggestion"},
        {"text": "ok", "source_id": "1"},
        {"text": "ok", "source_id": True},
        {"text": "ok", "stream_id": 1.5},
    ],
)
async def test_a_body_that_is_not_a_fact_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, body: Any
) -> None:
    r = await post(signed_in, body)

    assert r.status_code == 422
    assert await stored(engine) == []


async def test_a_body_that_is_not_json_is_refused(signed_in: AsyncClient) -> None:
    r = await signed_in.post(
        "/api/facts",
        content=b"{not json",
        headers=await csrf_headers(signed_in) | {"Content-Type": "application/json"},
    )
    assert r.status_code == 422


async def test_a_stored_provider_key_in_a_fact_is_refused_and_never_repeated(
    signed_in: AsyncClient,
    engine: AsyncEngine,
    box: SecretBox,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("openai"), KEY, clock.now_ms)
        kept = await facts.add(conn, text="A fine note.", now_ms=clock.now_ms)

    added = await post(signed_in, {"text": f"The key is {KEY}, keep it."})
    edited = await put(signed_in, kept, {"text": f"Now {KEY} here."})

    for r in (added, edited):
        assert (r.status_code, r.json()) == (422, {"detail": HOLDS_SECRET})
        assert KEY not in r.text
    assert KEY not in caplog.text
    assert [f.text for f in await stored(engine)] == ["A fine note."]


@pytest.mark.parametrize("hidden", ["\u0007", "\u200e", "\x1b[0m"])
async def test_a_stored_key_split_by_what_cleaning_removes_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, clock: Clock, hidden: str
) -> None:
    async with engine.begin() as conn:
        await put_secret(conn, box, key_name("openai"), KEY, clock.now_ms)
        kept = await facts.add(conn, text="A fine note.", now_ms=clock.now_ms)
    split = KEY[:5] + hidden + KEY[5:]

    added = await post(signed_in, {"text": f"The key is {split}."})
    edited = await put(signed_in, kept, {"text": f"Now {split} here."})

    for r in (added, edited):
        assert (r.status_code, r.json()) == (422, {"detail": HOLDS_SECRET})
    assert [f.text for f in await stored(engine)] == ["A fine note."]


async def test_a_text_refused_is_not_echoed_in_a_malformed_body_either(
    signed_in: AsyncClient,
) -> None:
    r = await post(signed_in, {"text": KEY, "source_id": "not a number"})
    assert r.status_code == 422
    assert KEY not in r.text


async def test_the_hundred_and_first_fact_is_refused(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        for number in range(MAX_FACTS):
            await facts.add(conn, text=f"Note {number}.", now_ms=clock.now_ms)

    r = await post(signed_in, {"text": "One too many."})

    assert (r.status_code, r.json()) == (422, {"detail": FULL})
    assert len(await stored(engine)) == MAX_FACTS


async def test_edit_changes_the_text_only_and_makes_the_fact_the_owners(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, clock: Clock
) -> None:
    source = await seed.source("nas")
    other = await seed.source("pi")
    async with engine.begin() as conn:
        row = await facts.add(
            conn, text="Before.", source_id=source, now_ms=clock.now_ms, origin="suggestion"
        )

    r = await put(signed_in, row, {"text": " After edit. "})
    assert (r.status_code, r.json()) == (200, {"id": row})

    (found,) = await stored(engine)
    assert (found.text, found.origin, found.source_id) == ("After edit.", "owner", source)

    # The scope is not the edit's to change.
    moved = await put(signed_in, row, {"text": "Moved.", "source_id": other})
    assert moved.status_code == 422
    assert (await stored(engine))[0].source_id == source


@pytest.mark.parametrize(
    ("text", "sentence"),
    [("", EMPTY), ("x" * 301, TOO_LONG)],
)
async def test_an_edit_that_is_not_allowed_leaves_the_fact(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock, text: str, sentence: str
) -> None:
    async with engine.begin() as conn:
        row = await facts.add(conn, text="Kept.", now_ms=clock.now_ms)

    r = await put(signed_in, row, {"text": text})

    assert (r.status_code, r.json()) == (422, {"detail": sentence})
    assert [f.text for f in await stored(engine)] == ["Kept."]


async def test_edit_and_delete_of_a_fact_that_is_not_there_are_not_found(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        row = await facts.add(conn, text="Here.", now_ms=clock.now_ms)

    for missing in (row + 1, "0", "abc", "-1", "99999999999999999999"):
        edited = await put(signed_in, missing, {"text": "Gone."})
        removed = await delete(signed_in, missing)
        assert (edited.status_code, edited.json()) == (404, NO_SUCH_FACT)
        assert (removed.status_code, removed.json()) == (404, NO_SUCH_FACT)

    assert [f.text for f in await stored(engine)] == ["Here."]


async def test_delete_removes_the_fact_then_says_there_is_none(
    signed_in: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        row = await facts.add(conn, text="Short lived.", now_ms=clock.now_ms)

    r = await delete(signed_in, row)
    assert (r.status_code, r.content) == (204, b"")
    assert await stored(engine) == []

    r = await delete(signed_in, row)
    assert (r.status_code, r.json()) == (404, NO_SUCH_FACT)


async def test_every_route_needs_a_session(
    client: AsyncClient, engine: AsyncEngine, clock: Clock
) -> None:
    async with engine.begin() as conn:
        row = await facts.add(conn, text="Private.", now_ms=clock.now_ms)

    assert (await client.get("/api/facts")).status_code == 401
    for response in (
        await client.post("/api/facts", json={"text": "No."}),
        await client.put(f"/api/facts/{row}", json={"text": "No."}),
        await client.delete(f"/api/facts/{row}"),
    ):
        assert response.status_code in (401, 403)

    assert [f.text for f in await stored(engine)] == ["Private."]
