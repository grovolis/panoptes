"""`POST /api/settings/model/keys/{preset}/test`: whether a provider answers with the key stored
for it, sent only to the address that key was given for."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner, csrf_headers, sign_in
from fakes.anthropic import FakeAnthropic
from fakes.openai import FakeOpenAI
from fakes.server import Status
from panoptes.api import model as model_api
from panoptes.crypto import SecretUnreadable
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.model.factory import build_provider
from panoptes.model.presets import Preset
from panoptes.store.model import JobSettings, key_name
from panoptes.store.secrets import get_secret

# Made up for the tests, and long enough to be found by a search of any body.
KEY = "synthetic-provider-key-0123456789abcdef"


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


@pytest.fixture(autouse=True)
def anthropic_is_the_fake(fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch) -> None:
    def build(preset: Preset, job: JobSettings, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        if preset.id == "anthropic":
            return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)
        return build_provider(preset, job, key)

    monkeypatch.setattr(model_api, "build_provider", build)


@pytest.fixture
async def elsewhere() -> AsyncIterator[FakeOpenAI]:
    """A second server, where a key must never go."""
    fake = FakeOpenAI()
    await fake.start()
    yield fake
    await fake.stop()


async def test_key(client: AsyncClient, preset: str, body: object | None = None) -> Response:
    return await client.post(
        f"/api/settings/model/keys/{preset}/test",
        json={} if body is None else body,
        headers=await csrf_headers(client),
    )


# Not a test of its own: pytest collects only what it is told is one.
test_key.__test__ = False  # type: ignore[attr-defined]


async def put_key(client: AsyncClient, preset: str, body: dict[str, Any]) -> Response:
    return await client.put(
        f"/api/settings/model/keys/{preset}", json=body, headers=await csrf_headers(client)
    )


async def patch(client: AsyncClient, body: object) -> Response:
    return await client.patch("/api/settings/model", json=body, headers=await csrf_headers(client))


async def test_a_stored_key_that_works_with_the_model_named(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic
) -> None:
    assert (await put_key(signed_in, "anthropic", {"key": KEY})).status_code == 200
    r = await test_key(signed_in, "anthropic", {"model": "claude-synthetic-1"})
    assert r.status_code == 200
    assert r.json() == {
        "ok": True,
        "level": "ok",
        "outcome": "ok",
        "sentence": "Anthropic answered, and claude-synthetic-1 is one of its models.",
    }
    assert [request.headers["x-api-key"] for request in fake_anthropic.requests] == [KEY, KEY]
    assert KEY not in r.text


async def test_with_no_model_named_the_presets_own_is_looked_for(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic
) -> None:
    await put_key(signed_in, "anthropic", {"key": KEY})
    r = await test_key(signed_in, "anthropic", {"model": None})
    assert r.json()["outcome"] == "model_unknown"
    assert fake_anthropic.requests[-1].path == "/v1/models/claude-haiku-5-5"


async def test_a_refused_key_stays_stored(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic, engine: AsyncEngine, app: FastAPI
) -> None:
    await put_key(signed_in, "anthropic", {"key": KEY})
    fake_anthropic.script(Status(401))
    r = await test_key(signed_in, "anthropic")
    assert r.status_code == 200
    assert r.json() == {
        "ok": False,
        "level": "fail",
        "outcome": "auth",
        "sentence": "The model provider refused the key.",
    }
    async with engine.connect() as conn:
        assert await get_secret(conn, app.state.box, key_name("anthropic")) == KEY


async def test_a_preset_that_needs_a_key_and_has_none(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic
) -> None:
    r = await test_key(signed_in, "anthropic")
    assert r.status_code == 409
    assert r.json()["detail"] == model_api.NO_KEY_STORED
    assert fake_anthropic.requests == []


async def test_a_preset_with_its_own_address_takes_no_other(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic, elsewhere: FakeOpenAI
) -> None:
    await put_key(signed_in, "anthropic", {"key": KEY})
    r = await test_key(signed_in, "anthropic", {"base_url": elsewhere.base_url})
    assert r.status_code == 422
    assert r.json()["fields"] == {"base_url": model_api.ADDRESS_REQUIREMENT}
    assert elsewhere.requests == [] and fake_anthropic.requests == []


async def test_a_stored_key_goes_only_to_the_address_it_was_given_for(
    signed_in: AsyncClient, fake_openai: FakeOpenAI, elsewhere: FakeOpenAI
) -> None:
    assert (
        await patch(signed_in, {"triage": {"preset": "custom", "base_url": fake_openai.base_url}})
    ).status_code == 200
    assert (await put_key(signed_in, "custom", {"key": KEY})).status_code == 200
    r = await test_key(signed_in, "custom", {"base_url": elsewhere.base_url})
    assert r.status_code == 409
    assert r.json()["detail"] == model_api.KEY_ELSEWHERE
    assert elsewhere.requests == [] and fake_openai.requests == []
    # At its own address, written as the owner may write it.
    r = await test_key(signed_in, "custom", {"base_url": fake_openai.base_url + "/"})
    assert r.status_code == 200 and r.json()["outcome"] == "ok"
    assert [request.headers["authorization"] for request in fake_openai.requests] == [
        f"Bearer {KEY}"
    ]
    assert elsewhere.requests == []


async def test_a_stored_key_with_no_address_given_goes_to_its_own(
    signed_in: AsyncClient, fake_openai: FakeOpenAI
) -> None:
    await patch(signed_in, {"triage": {"preset": "custom", "base_url": fake_openai.base_url}})
    await put_key(signed_in, "custom", {"key": KEY})
    r = await test_key(signed_in, "custom", {"model": "gpt-synthetic-1"})
    assert r.json() == {
        "ok": True,
        "level": "ok",
        "outcome": "ok",
        "sentence": "Custom answered, and gpt-synthetic-1 is one of its models.",
    }


async def test_an_address_that_takes_no_key_can_be_tried_before_it_is_saved(
    signed_in: AsyncClient, fake_openai: FakeOpenAI
) -> None:
    r = await test_key(signed_in, "ollama", {"base_url": fake_openai.base_url, "model": None})
    assert r.status_code == 200
    assert r.json()["sentence"] == "Ollama answered with its models."
    [sent] = fake_openai.requests
    assert "authorization" not in sent.headers


async def test_a_model_a_local_server_does_not_list_is_a_warning(
    signed_in: AsyncClient, fake_openai: FakeOpenAI
) -> None:
    r = await test_key(
        signed_in, "ollama", {"base_url": fake_openai.base_url, "model": "llama-synthetic"}
    )
    assert r.json() == {
        "ok": False,
        "level": "warn",
        "outcome": "model_unknown",
        "sentence": "Ollama answered, but llama-synthetic is not among the models it lists.",
    }


async def test_a_key_that_cannot_be_opened(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    await put_key(signed_in, "anthropic", {"key": KEY})

    async def unreadable(*_: object) -> str:
        raise SecretUnreadable

    monkeypatch.setattr(model_api, "get_secret", unreadable)
    r = await test_key(signed_in, "anthropic")
    assert r.status_code == 409
    assert r.json()["detail"] == model_api.UNREADABLE_KEY
    assert fake_anthropic.requests == []


async def test_one_test_at_a_time(
    signed_in: AsyncClient, fake_anthropic: FakeAnthropic, app: FastAPI
) -> None:
    await put_key(signed_in, "anthropic", {"key": KEY})
    async with app.state.key_tests:
        r = await test_key(signed_in, "anthropic")
    assert r.status_code == 409
    assert r.json()["detail"] == model_api.TEST_RUNNING
    assert fake_anthropic.requests == []


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({"model": "two words"}, {"model": model_api.MODEL_REQUIREMENT}),
        ({"model": 7}, {"model": model_api.MODEL_REQUIREMENT}),
        ({"base_url": "not an address"}, {"base_url": model_api.ADDRESS_REQUIREMENT}),
    ],
)
async def test_what_is_not_a_model_or_an_address(
    signed_in: AsyncClient, body: dict[str, Any], fields: dict[str, str]
) -> None:
    r = await test_key(signed_in, "ollama", body)
    assert r.status_code == 422
    assert r.json()["fields"] == fields


async def test_a_field_it_does_not_take(signed_in: AsyncClient) -> None:
    r = await test_key(signed_in, "ollama", {"key": KEY})
    assert r.status_code == 422
    assert KEY not in r.text


async def test_an_unknown_preset(signed_in: AsyncClient) -> None:
    assert (await test_key(signed_in, "nonesuch")).status_code == 404


async def test_it_needs_a_session(client: AsyncClient) -> None:
    r = await client.post("/api/settings/model/keys/ollama/test", content=json.dumps({}))
    assert r.status_code in (401, 403)
