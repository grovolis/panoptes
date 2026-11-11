from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.db import schema
from seed import Seed


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


async def add(client: AsyncClient, body: dict[str, Any]) -> Response:
    return await client.post("/api/ignore-rules", json=body, headers=await csrf_headers(client))


async def delete(client: AsyncClient, rule: int | str) -> Response:
    return await client.delete(f"/api/ignore-rules/{rule}", headers=await csrf_headers(client))


async def rules(client: AsyncClient) -> list[dict[str, Any]]:
    r = await client.get("/api/ignore-rules")
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["rules"]
    return found


async def test_regex_rule_round_trip_and_delete(signed_in: AsyncClient, clock: Clock) -> None:
    r = await add(signed_in, {"kind": "regex", "value": r"(?i)deprecated api v\d", "note": "noisy"})
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule == {
        "id": rule["id"],
        "kind": "regex",
        "value": r"(?i)deprecated api v\d",
        "stream": None,
        "note": "noisy",
        "created_ms": clock.now_ms,
        "problem": None,
        "issue": None,
    }
    assert await rules(signed_in) == [rule]

    r = await delete(signed_in, rule["id"])
    assert (r.status_code, r.content) == (204, b"")
    assert await rules(signed_in) == []
    r = await delete(signed_in, rule["id"])
    assert r.status_code == 404
    assert r.json() == {"detail": "No such rule."}


async def test_stream_rule_and_a_regex_for_one_stream(signed_in: AsyncClient, seed: Seed) -> None:
    source = await seed.source()
    stream = await seed.stream(source, "app")
    whole = (await add(signed_in, {"kind": "stream", "stream_id": stream})).json()
    assert (whole["kind"], whole["value"], whole["stream"], whole["note"]) == (
        "stream",
        "",
        {"id": stream, "name": "app"},
        None,
    )
    scoped = (await add(signed_in, {"kind": "regex", "value": "job", "stream_id": stream})).json()
    assert scoped["stream"] == {"id": stream, "name": "app"}
    assert [r["id"] for r in await rules(signed_in)] == [whole["id"], scoped["id"]]


async def test_a_rules_problem_is_shown(signed_in: AsyncClient, seed: Seed) -> None:
    await seed.insert(
        schema.ignore_rules,
        kind="regex",
        value="(a+)+$",
        created_ms=seed.now_ms,
        problem="This pattern took too long on a log line and was passed over.",
    )
    [rule] = await rules(signed_in)
    assert rule["problem"] == "This pattern took too long on a log line and was passed over."


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"kind": "regex"}, "Write the pattern to ignore."),
        ({"kind": "regex", "value": ""}, "Write the pattern to ignore."),
        ({"kind": "regex", "value": "x" * 301}, "Keep the pattern to 300 characters."),
        (
            {"kind": "regex", "value": "(unclosed"},
            "This is not a pattern Panoptes can read. Check its brackets and escapes.",
        ),
        (
            {"kind": "regex", "value": ".*"},
            "This pattern matches every line, so it would ignore everything.",
        ),
        ({"kind": "stream"}, "Choose the stream to ignore."),
        ({"kind": "stream", "stream_id": 999}, "No such stream."),
        ({"kind": "stream", "stream_id": 0}, "No such stream."),
        ({"kind": "stream", "stream_id": 2**70}, "No such stream."),
        ({"kind": "regex", "value": "job", "stream_id": 999}, "No such stream."),
        ({"kind": "regex", "value": "job", "note": "n" * 201}, "Keep the note to 200 characters."),
        ({"kind": "fingerprint", "value": "0" * 32}, "The request is not valid."),
        ({"kind": "regex", "value": 5}, "The request is not valid."),
        ({"kind": "stream", "stream_id": "1"}, "The request is not valid."),
        ({"kind": "regex", "value": "job", "extra": 1}, "The request is not valid."),
    ],
)
async def test_a_wrong_rule_is_refused_plainly(
    signed_in: AsyncClient, body: dict[str, Any], detail: str
) -> None:
    r = await add(signed_in, body)
    assert r.status_code == 422
    assert r.json() == {"detail": detail}
    assert await rules(signed_in) == []


async def test_a_note_at_the_limit_is_kept(signed_in: AsyncClient) -> None:
    r = await add(signed_in, {"kind": "regex", "value": "job", "note": "n" * 200})
    assert r.status_code == 201
    assert r.json()["note"] == "n" * 200


@pytest.mark.parametrize("path", ["404", "0", "x", "9" * 30])
async def test_deleting_an_unknown_rule_is_404(signed_in: AsyncClient, path: str) -> None:
    r = await delete(signed_in, path)
    assert r.status_code == 404
    assert r.json() == {"detail": "No such rule."}


async def test_the_list_is_bounded(signed_in: AsyncClient, seed: Seed) -> None:
    async with seed.engine.begin() as conn:
        await conn.execute(
            schema.ignore_rules.insert(),
            [{"kind": "regex", "value": f"job {n}", "created_ms": seed.now_ms} for n in range(501)],
        )
    found = await rules(signed_in)
    assert len(found) == 500
    assert found[0]["value"] == "job 0"
