from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from panoptes.auth.grants import Scope
from panoptes.db import schema
from panoptes.learning.producers import NOTES
from panoptes.store import suggestions as suggestion_store
from panoptes.store.grants import create_token_grant
from panoptes.store.settings import set_setting
from panoptes.store.suggestions import (
    APPLIERS,
    NO_APPLIER,
    NOT_CHOOSABLE,
    NOT_ON_TRIAL,
    NOT_REOPENED,
    NOTHING_LEFT,
    WRONG_STATE_ACCEPT,
    WRONG_STATE_UNDO,
)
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


async def act(
    client: AsyncClient, suggestion_id: int | str, verb: str, revision: int = 0
) -> Response:
    return await client.post(
        f"/api/suggestions/{suggestion_id}/{verb}",
        json={"revision": revision},
        headers=await csrf_headers(client),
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

    assert set(body) == {"open", "open_total", "recent", "notes", "alone", "acting"}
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
        "revision": 0,
        "undoable": False,
        "proposed_by": None,
        "source": {"id": nas, "name": "nas"},
        "stream": {"id": app, "name": "app"},
        "decided_by": None,
        "trial_until_ms": None,
        "trial_ended_ms": None,
        "trial_end": None,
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
    assert r.json()["revision"] == 1
    assert "applied" not in r.json()
    assert await written(engine)

    r = await act(signed_in, accepted, "undo", r.json()["revision"])
    assert (r.status_code, r.json()["status"], r.json()["revision"]) == (200, "open", 2)
    assert not await written(engine)

    r = await act(signed_in, dismissed, "dismiss")
    assert (r.status_code, r.json()["status"], r.json()["revision"]) == (200, "dismissed", 1)
    r = await act(signed_in, dismissed, "undo", r.json()["revision"])
    assert (r.status_code, r.json()["status"], r.json()["revision"]) == (200, "open", 2)
    assert (fake.applied, fake.undone) == (1, 1)


async def test_a_choice_is_refused_for_a_suggestion_taken_only_whole(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()

    r = await signed_in.post(
        f"/api/suggestions/{target}/accept",
        json={"revision": 0, "issue_ids": [1]},
        headers=await csrf_headers(signed_in),
    )

    assert (r.status_code, r.json()["detail"]) == (409, NOT_CHOOSABLE)
    assert fake.applied == 0


async def test_a_choice_must_name_at_least_one_issue(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()

    r = await signed_in.post(
        f"/api/suggestions/{target}/accept",
        json={"revision": 0, "issue_ids": []},
        headers=await csrf_headers(signed_in),
    )

    assert r.status_code == 422
    assert fake.applied == 0


async def test_accept_twice_is_409(signed_in: AsyncClient, seed: Seed, fake: FakeApplier) -> None:
    target = await seed.suggestion()
    assert (await act(signed_in, target, "accept")).status_code == 200

    for revision in (0, 1):
        r = await act(signed_in, target, "accept", revision)
        assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_ACCEPT)
    assert fake.applied == 1


async def test_dismiss_and_undo_out_of_order_are_409(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()
    r = await act(signed_in, target, "undo")
    assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_UNDO)
    assert (await act(signed_in, target, "dismiss")).status_code == 200
    r = await act(signed_in, target, "dismiss", 1)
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


async def test_an_undo_from_a_page_that_missed_a_later_decision_is_409(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier, engine: AsyncEngine
) -> None:
    # One tab shows the first acceptance; another undoes it and accepts again, all in the same
    # millisecond. The first tab's Undo must not take back the second acceptance.
    target = await seed.suggestion()
    first = (await act(signed_in, target, "accept")).json()
    reopened = (await act(signed_in, target, "undo", first["revision"])).json()
    second = await act(signed_in, target, "accept", reopened["revision"])
    assert second.status_code == 200
    assert second.json()["decided_ms"] == first["decided_ms"]

    r = await act(signed_in, target, "undo", first["revision"])

    assert (r.status_code, r.json()["detail"]) == (409, WRONG_STATE_UNDO)
    assert (fake.applied, fake.undone) == (2, 1)
    assert await written(engine)
    # The decision's own answer names the revision to undo it with.
    r = await act(signed_in, target, "undo", second.json()["revision"])
    assert (r.status_code, r.json()["status"]) == (200, "open")
    assert not await written(engine)


@pytest.mark.parametrize("verb", ["accept", "dismiss", "undo"])
@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"revision": "0"},
        {"revision": 0.5},
        {"revision": True},
        {"revision": -1},
        {"revision": 2**63},
        {"revision": 0, "more": 1},
        [0],
    ],
)
async def test_a_missing_or_bad_revision_is_422(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier, verb: str, body: object
) -> None:
    decided: dict[str, Any] = {"status": "dismissed", "decided_ms": seed.now_ms}
    target = await seed.suggestion(**(decided if verb == "undo" else {}))
    r = await signed_in.post(
        f"/api/suggestions/{target}/{verb}", json=body, headers=await csrf_headers(signed_in)
    )
    assert r.status_code == 422, r.text
    assert fake.applied == 0
    listed = (await signed_in.get("/api/suggestions")).json()
    assert [s["revision"] for s in listed["open"] + listed["recent"]] == [0]


async def test_routes_need_a_session(account: Owner, client: AsyncClient) -> None:
    headers = await csrf_headers(client)
    assert (await client.get("/api/suggestions")).status_code == 401
    for verb in ("accept", "dismiss", "undo"):
        r = await client.post(f"/api/suggestions/1/{verb}", json={"revision": 0}, headers=headers)
        assert r.status_code == 401, verb


async def test_actions_need_the_csrf_token(
    signed_in: AsyncClient, seed: Seed, fake: FakeApplier
) -> None:
    target = await seed.suggestion()
    for verb in ("accept", "dismiss", "undo"):
        r = await signed_in.post(f"/api/suggestions/{target}/{verb}", json={"revision": 0})
        assert r.status_code == 403, verb
    assert fake.applied == 0
    assert (await signed_in.get("/api/suggestions")).json()["open_total"] == 1


async def test_an_assistant_s_proposal_names_its_grant_and_reason_and_closes_on_undo(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeApplier()
    monkeypatch.setitem(APPLIERS, "mcp_test", fake)
    async with engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name="<b>Laptop</b> agent",
            scopes=frozenset({Scope.READ, Scope.ACT}),
            privacy="standard",
            audience="lan",
            expires_ms=seed.now_ms + DAY,
            now_ms=seed.now_ms,
        )
    proposed = await seed.suggestion(
        kind="mcp_test",
        key="p",
        grant_id=grant.id,
        evidence={"by": "assistant", "grant": grant.id, "name": grant.name, "reason": "<i>Why</i>"},
    )
    [view] = (await signed_in.get("/api/suggestions")).json()["open"]
    assert view["proposed_by"] == {"name": "<b>Laptop</b> agent", "reason": "<i>Why</i>"}
    assert view["undoable"] is False
    r = await act(signed_in, proposed, "accept")
    assert (r.json()["status"], r.json()["undoable"]) == ("accepted", True)
    # The grant gone, as a restore deletes it: the card still says who proposed it.
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.grants))
    r = await act(signed_in, proposed, "undo", r.json()["revision"])
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["undoable"]) == ("undone", False)
    assert r.json()["proposed_by"]["name"] == "<b>Laptop</b> agent"
    [recent] = (await signed_in.get("/api/suggestions")).json()["recent"]
    assert recent["status"] == "undone"
    r = await act(signed_in, proposed, "undo", r.json()["revision"])
    assert r.status_code == 409


async def test_an_assistant_s_dismissal_is_not_offered_an_undo(
    signed_in: AsyncClient, seed: Seed
) -> None:
    proposed = await seed.suggestion(kind="mcp_test", key="p")
    r = await act(signed_in, proposed, "dismiss")
    assert (r.json()["status"], r.json()["undoable"]) == ("dismissed", False)
    r = await act(signed_in, proposed, "undo", r.json()["revision"])
    assert (r.status_code, r.json()["detail"]) == (409, NOT_REOPENED)


async def test_an_undo_that_reverted_nothing_says_so(
    signed_in: AsyncClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Nothing:
        async def apply(self, *args: Any) -> dict[str, Any]:
            return {"done": True}

        async def undo(self, *args: Any) -> bool:
            return False

    monkeypatch.setitem(APPLIERS, "mcp_test", Nothing())
    async with seed.engine.begin() as conn:
        grant, _ = await create_token_grant(
            conn,
            name="Agent",
            scopes=frozenset({Scope.READ, Scope.ACT}),
            privacy="standard",
            audience="lan",
            expires_ms=seed.now_ms + DAY,
            now_ms=seed.now_ms,
        )
    proposed = await seed.suggestion(kind="mcp_test", key="p", grant_id=grant.id)
    r = await act(signed_in, proposed, "accept")
    assert "said" not in r.json()
    r = await act(signed_in, proposed, "undo", r.json()["revision"])
    assert (r.json()["status"], r.json()["said"]) == ("undone", NOTHING_LEFT)


async def alone(engine: AsyncEngine, seed: Seed, key: str, *, trial: bool, ago: int = 0) -> int:
    """A change Panoptes made alone `ago` ms before now."""
    suggestion_id = await seed.suggestion(key=key)
    at = seed.now_ms - ago
    decided = await suggestion_store.accept(
        engine,
        suggestion_id,
        0,
        at,
        by=suggestion_store.PANOPTES,
        trial_until_ms=at + 14 * DAY if trial else None,
    )
    assert decided.outcome is suggestion_store.Outcome.DONE
    return suggestion_id


async def listed(client: AsyncClient) -> dict[str, Any]:
    body: dict[str, Any] = (await client.get("/api/suggestions")).json()
    return body


async def test_a_hub_that_has_not_begun_says_so(signed_in: AsyncClient) -> None:
    body = await listed(signed_in)
    assert body["alone"] == []
    assert body["acting"] == {"on": True, "since_ms": None, "noticed": False}


async def test_what_panoptes_did_alone_is_listed_apart_with_who_decided_and_its_trial(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, fake: FakeApplier
) -> None:
    owners = await seed.suggestion(key="mine")
    assert (await act(signed_in, owners, "accept")).status_code == 200
    applied = await alone(engine, seed, "applied", trial=False, ago=2 * DAY)
    trial = await alone(engine, seed, "trial", trial=True, ago=DAY)
    body = await listed(signed_in)
    assert [s["id"] for s in body["recent"]] == [owners]
    assert body["recent"][0]["decided_by"] == "owner"
    assert [s["id"] for s in body["alone"]] == [trial, applied]
    on_trial, plain = body["alone"]
    assert (on_trial["decided_by"], on_trial["status"], on_trial["undoable"]) == (
        "panoptes",
        "accepted",
        True,
    )
    assert (on_trial["trial_until_ms"], on_trial["trial_ended_ms"], on_trial["trial_end"]) == (
        seed.now_ms + 13 * DAY,
        None,
        None,
    )
    assert (plain["decided_by"], plain["trial_until_ms"]) == ("panoptes", None)
    # What asks is all the tab counts.
    assert body["open_total"] == 0
    assert (await signed_in.get("/api/tuning")).json()["counts"]["suggestions"] == 0


async def test_keep_ends_a_trial_as_kept(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, fake: FakeApplier
) -> None:
    trial = await alone(engine, seed, "trial", trial=True, ago=DAY)
    r = await act(signed_in, trial, "keep", 1)
    assert r.status_code == 200, r.text
    view = r.json()
    assert (view["status"], view["trial_end"], view["trial_ended_ms"], view["revision"]) == (
        "accepted",
        "kept",
        seed.now_ms,
        2,
    )
    assert fake.kept == 1
    [shown] = (await listed(signed_in))["alone"]
    assert shown["trial_end"] == "kept"


async def test_keep_refuses_what_is_no_trial_or_was_seen_before_a_later_change(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, fake: FakeApplier
) -> None:
    assert (await act(signed_in, 999, "keep")).status_code == 404
    assert (await act(signed_in, "nine", "keep")).status_code == 404
    plain = await alone(engine, seed, "plain", trial=False)
    trial = await alone(engine, seed, "trial", trial=True)
    for suggestion_id, revision in ((plain, 1), (trial, 0)):
        r = await act(signed_in, suggestion_id, "keep", revision)
        assert (r.status_code, r.json()["detail"]) == (409, NOT_ON_TRIAL)
    assert fake.kept == 0


async def test_undo_of_a_change_made_alone_closes_it_for_good(
    signed_in: AsyncClient, seed: Seed, engine: AsyncEngine, fake: FakeApplier
) -> None:
    trial = await alone(engine, seed, "trial", trial=True, ago=DAY)
    r = await act(signed_in, trial, "undo", 1)
    assert r.status_code == 200, r.text
    view = r.json()
    assert (view["status"], view["trial_end"], view["undoable"]) == ("dismissed", "undone", False)
    assert not await written(engine)
    body = await listed(signed_in)
    # Still told for a week as taken back, and never among what asks or what the owner decided.
    assert [s["id"] for s in body["alone"]] == [trial]
    assert body["open"] == [] and body["recent"] == []
    again = await act(signed_in, trial, "undo", view["revision"])
    assert (again.status_code, again.json()["detail"]) == (409, WRONG_STATE_UNDO)


async def put_alone(client: AsyncClient, body: dict[str, Any]) -> Response:
    return await client.put("/api/suggestions/alone", json=body, headers=await csrf_headers(client))


async def test_the_owner_turns_acting_alone_off_and_on(signed_in: AsyncClient) -> None:
    r = await put_alone(signed_in, {"on": False})
    assert r.status_code == 200, r.text
    assert r.json() == {"on": False, "since_ms": None, "noticed": False}
    assert (await listed(signed_in))["acting"]["on"] is False
    assert (await put_alone(signed_in, {"on": True})).json()["on"] is True


async def test_the_owner_puts_the_notice_away(signed_in: AsyncClient) -> None:
    r = await put_alone(signed_in, {"noticed": True})
    assert r.json() == {"on": True, "since_ms": None, "noticed": True}
    # Putting it away leaves the switch as it was.
    await put_alone(signed_in, {"on": False})
    assert (await put_alone(signed_in, {"noticed": True})).json()["on"] is False


@pytest.mark.parametrize(
    "body",
    [{}, {"on": "yes"}, {"on": 1}, {"noticed": False}, {"on": True, "since_ms": 5}, {"other": 1}],
)
async def test_the_switch_takes_only_its_own_two_values(
    signed_in: AsyncClient, body: dict[str, Any]
) -> None:
    assert (await put_alone(signed_in, body)).status_code == 422
    assert (await listed(signed_in))["acting"] == {"on": True, "since_ms": None, "noticed": False}


async def test_the_switch_needs_a_session_and_a_token(client: AsyncClient) -> None:
    assert (await client.put("/api/suggestions/alone", json={"on": False})).status_code in (
        401,
        403,
    )
