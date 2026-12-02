import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.learning.producers import NOTES
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import NO_APPLIER, WRONG_STATE_ACCEPT, WRONG_STATE_UNDO
from seed import DAY, Seed
from suggestions_fake import FakeApplier, register, written

NO_SUCH = "No such suggestion."


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture
def seed(engine: AsyncEngine, clock: Clock) -> Seed:
    return Seed(engine, clock.now_ms)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApplier:
    return register(monkeypatch)


async def act(client: AsyncClient, suggestion_id: int | str, verb: str) -> Response:
    return await client.post(
        f"/api/suggestions/{suggestion_id}/{verb}", headers=await csrf_headers(client)
    )


async def test_lists_open_recent_and_notes(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine
) -> None:
    first = await seed.suggestion(key="a", created_ms=seed.now_ms - 2000)
    second = await seed.suggestion(key="b", created_ms=seed.now_ms - 1000)
    done = await seed.suggestion(key="c", status="dismissed", decided_ms=seed.now_ms - DAY)
    await seed.suggestion(key="d", status="dismissed", decided_ms=seed.now_ms - 30 * DAY)
    async with engine.begin() as conn:
        await set_setting(conn, NOTES, {"mute": "Retention is too short to look back."})

    body = (await signed_in.get("/api/suggestions")).json()

    assert set(body) == {"open", "open_total", "recent", "notes"}
    assert [s["id"] for s in body["open"]] == [second, first]
    assert body["open_total"] == 2
    assert [s["id"] for s in body["recent"]] == [done]
    assert body["notes"] == ["Retention is too short to look back."]


async def test_view_names_source_and_stream_and_hides_applied(
    signed_in: AsyncClient, seed: Seed
) -> None:
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    with_refs = await seed.suggestion(
        key="a",
        title="Mute app",
        why="It is loud.",
        proposal={"stream": "app"},
        evidence={"lines": 90},
        source_id=nas,
        stream_id=app,
        applied={"secret": 1},
    )
    bare = await seed.suggestion(key="b", created_ms=seed.now_ms - 1)

    open_ = {s["id"]: s for s in (await signed_in.get("/api/suggestions")).json()["open"]}

    assert open_[with_refs] == {
        "id": with_refs,
        "kind": "test",
        "status": "open",
        "title": "Mute app",
        "why": "It is loud.",
        "proposal": {"stream": "app"},
        "evidence": {"lines": 90},
        "created_ms": seed.now_ms,
        "decided_ms": None,
        "source": {"id": nas, "name": "nas"},
        "stream": {"id": app, "name": "app"},
    }
    assert open_[bare]["source"] is None
    assert open_[bare]["stream"] is None


async def test_accept_dismiss_undo_round_trip(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier, engine: AsyncEngine
) -> None:
    accepted = await seed.suggestion(key="a")
    dismissed = await seed.suggestion(key="b")

    r = await act(signed_in, accepted, "accept")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["status"]) == (accepted, "accepted")
    assert r.json()["decided_ms"] == seed.now_ms
    assert "applied" not in r.json()
    assert await written(engine)

    r = await act(signed_in, accepted, "undo")
    assert (r.status_code, r.json()["status"]) == (200, "open")
    assert not await written(engine)

    r = await act(signed_in, dismissed, "dismiss")
    assert (r.status_code, r.json()["status"]) == (200, "dismissed")
    r = await act(signed_in, dismissed, "undo")
    assert (r.status_code, r.json()["status"]) == (200, "open")
    assert (fake.applied, fake.undone) == (1, 1)


async def test_accept_twice_is_409(signed_in: AsyncClient, seed: Seed, fake: FakeApplier) -> None:
    target = await seed.suggestion()
    assert (await act(signed_in, target, "accept")).status_code == 200

    r = await act(signed_in, target, "accept")

    assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_ACCEPT)
    assert fake.applied == 1


async def test_dismiss_and_undo_out_of_order_are_409(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()
    r = await act(signed_in, target, "undo")
    assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_UNDO)
    assert (await act(signed_in, target, "dismiss")).status_code == 200
    r = await act(signed_in, target, "dismiss")
    assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_ACCEPT)


async def test_not_applicable_is_409_with_the_sentence(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    unknown = await seed.suggestion(kind="no_such_kind", key="a")

    r = await act(signed_in, unknown, "accept")

    assert (r.status_code, r.json()["detail"]) == (409, NO_APPLIER)
    listed = (await signed_in.get("/api/suggestions")).json()
    assert [s["status"] for s in listed["recent"]] == ["expired"]


@pytest.mark.parametrize("verb", ["accept", "dismiss", "undo"])
async def test_unknown_and_malformed_ids_are_404(signed_in: AsyncClient, verb: str) -> None:
    for raw in ("999", "0", "abc", "-1", "9" * 30):
        r = await act(signed_in, raw, verb)
        assert (r.status_code, r.json()["detail"]) == (404, NO_SUCH), raw


async def test_routes_need_a_session(account: Owner, client: AsyncClient) -> None:
    headers = await csrf_headers(client)
    assert (await client.get("/api/suggestions")).status_code == 401
    for verb in ("accept", "dismiss", "undo"):
        r = await client.post(f"/api/suggestions/1/{verb}", headers=headers)
        assert r.status_code == 401, verb


async def test_actions_need_the_csrf_token(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()
    for verb in ("accept", "dismiss", "undo"):
        r = await signed_in.post(f"/api/suggestions/{target}/{verb}")
        assert r.status_code == 403, verb
    assert fake.applied == 0
    assert (await signed_in.get("/api/suggestions")).json()["open_total"] == 1
