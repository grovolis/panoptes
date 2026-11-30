import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner, csrf_headers, sign_in
from panoptes.config import Settings
from panoptes.db.schema import settings as settings_table
from panoptes.model.presets import PRESETS
from panoptes.store import settings as settings_store
from panoptes.store.model import ModelSettings, get_model_settings, key_name
from panoptes.store.secrets import get_secret

INVALID = "Some settings are not valid."
# Made up for the tests, and long enough to be found by a search of any body or log line.
KEY = "synthetic-provider-key-0123456789abcdef"
PASSWORD_IN_URL = "hunter2-not-a-real-password"  # noqa: S105


@pytest.fixture(autouse=True)
def forget_warned_keys() -> Iterator[None]:
    settings_store._warned_keys.clear()
    yield
    settings_store._warned_keys.clear()


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def patch(client: AsyncClient, body: object) -> Response:
    return await client.patch("/api/settings/model", json=body, headers=await csrf_headers(client))


async def put_key(client: AsyncClient, preset: str, body: object) -> Response:
    return await client.put(
        f"/api/settings/model/keys/{preset}", json=body, headers=await csrf_headers(client)
    )


async def delete_key(client: AsyncClient, preset: str) -> Response:
    return await client.delete(
        f"/api/settings/model/keys/{preset}", headers=await csrf_headers(client)
    )


async def refused(client: AsyncClient, body: object) -> dict[str, str]:
    r = await patch(client, body)
    assert r.status_code == 422
    assert r.json()["detail"] == INVALID
    fields: dict[str, str] = r.json()["fields"]
    return fields


async def stored_model(engine: AsyncEngine) -> Any:
    async with engine.connect() as conn:
        raw = (
            await conn.execute(
                select(cast(settings_table.c.value, Text)).where(settings_table.c.key == "model")
            )
        ).scalar()
    return None if raw is None else json.loads(raw)


EMPTY_JOB = {
    "preset": None,
    "model": None,
    "base_url": None,
    "capability": None,
    "price": None,
    "key_set": False,
}


async def test_defaults(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/settings/model")
    assert r.status_code == 200
    assert r.json() == {
        "triage": EMPTY_JOB,
        "digest": EMPTY_JOB,
        "privacy": "standard",
        "about_setup": "",
        "dry_run": False,
        "keep_request_bodies": False,
        "timeout_seconds": 60,
        "monthly_cap_usd": None,
        "monthly_token_cap": None,
        "digest_effort": "medium",
        "digest_max_tokens": 2_048,
    }


async def test_the_presets_list(signed_in: AsyncClient) -> None:
    r = await signed_in.get("/api/settings/presets")
    assert r.status_code == 200
    presets = {p["id"]: p for p in r.json()["presets"]}
    assert set(presets) == set(PRESETS)
    anthropic = presets["anthropic"]
    assert anthropic["triage_model"] == "claude-haiku-5-5"
    assert anthropic["tested"] is True and anthropic["local"] is False
    assert anthropic["prices"]["claude-haiku-5-5"] == {
        "input": "0.10",
        "output": "0.50",
        "cache_read": "0.01",
        "cache_write": "0.125",
    }
    assert presets["ollama"]["prices"] == {} and presets["ollama"]["local"] is True
    assert presets["azure"]["base_url"] is None
    # Ids are listed in the order the preset data gives them.
    assert [p["id"] for p in r.json()["presets"]] == list(PRESETS)


async def test_settings_round_trip(signed_in: AsyncClient, engine: AsyncEngine) -> None:
    r = await patch(
        signed_in,
        {
            "triage": {"preset": "anthropic", "model": "claude-haiku-5-5"},
            "digest": {"preset": "anthropic"},
            "privacy": "strict",
            "about_setup": "Two hosts, one of them a media server.",
            "dry_run": True,
            "keep_request_bodies": True,
            "timeout_seconds": 120,
            "monthly_cap_usd": "12.50",
            "monthly_token_cap": 5_000_000,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["triage"]["preset"] == "anthropic" and body["triage"]["model"] == "claude-haiku-5-5"
    assert body["privacy"] == "strict" and body["timeout_seconds"] == 120
    assert body["monthly_cap_usd"] == "12.50" and body["monthly_token_cap"] == 5_000_000
    assert (await signed_in.get("/api/settings/model")).json() == body
    saved = await stored_model(engine)
    assert saved["privacy"] == "strict" and saved["monthly_cap_usd"] == "12.50"
    assert "key_set" not in saved["triage"]


async def test_a_change_to_one_field_leaves_the_others(signed_in: AsyncClient) -> None:
    await patch(
        signed_in,
        {"triage": {"preset": "openai", "model": "gpt-6-luna"}, "about_setup": "notes"},
    )
    r = await patch(signed_in, {"triage": {"model": "gpt-6.1-terra"}, "dry_run": True})
    body = r.json()
    assert (body["triage"]["preset"], body["triage"]["model"]) == ("openai", "gpt-6.1-terra")
    assert body["about_setup"] == "notes" and body["dry_run"] is True


async def test_changing_a_jobs_preset_clears_what_belonged_to_the_old_one(
    signed_in: AsyncClient,
) -> None:
    await patch(
        signed_in,
        {
            "triage": {
                "preset": "custom",
                "model": "m",
                "base_url": "http://192.0.2.7:8000/v1",
                "capability": "json_object",
                "price": {"input": "1", "output": "2"},
            }
        },
    )
    r = await patch(signed_in, {"triage": {"preset": "anthropic"}})
    assert r.json()["triage"] == {**EMPTY_JOB, "preset": "anthropic"}
    # Naming the same preset again keeps what was set.
    await patch(signed_in, {"triage": {"model": "claude-haiku-5-5"}})
    r = await patch(signed_in, {"triage": {"preset": "anthropic"}})
    assert r.json()["triage"]["model"] == "claude-haiku-5-5"
    # null clears one field.
    r = await patch(signed_in, {"triage": {"model": None}})
    assert r.json()["triage"]["model"] is None


async def test_a_price_round_trips_as_strings(signed_in: AsyncClient) -> None:
    r = await patch(
        signed_in,
        {
            "digest": {
                "preset": "openai",
                "price": {"input": "0.15", "output": 0.6, "cache_read": None},
            }
        },
    )
    assert r.status_code == 200
    assert r.json()["digest"]["price"] == {
        "input": "0.15",
        "output": "0.6",
        "cache_read": None,
        "cache_write": None,
    }


@pytest.mark.parametrize(
    "price",
    [
        {"input": "-1", "output": "1"},
        {"input": "1"},
        {"input": "NaN", "output": "1"},
        {"input": "Infinity", "output": "1"},
        {"input": True, "output": "1"},
        {"input": "abc", "output": "1"},
        {"input": "1", "output": "1", "extra": "1"},
        {"input": "1000000001", "output": "1"},
        "free",
        5,
    ],
)
async def test_a_bad_price_is_refused(signed_in: AsyncClient, price: object) -> None:
    fields = await refused(signed_in, {"triage": {"preset": "openai", "price": price}})
    assert list(fields) == ["triage.price"]


@pytest.mark.parametrize(
    "url",
    [
        f"https://user:{PASSWORD_IN_URL}@example.org/v1",
        f"https://:{PASSWORD_IN_URL}@example.org/v1",
        "https://user@example.org/v1",
        "ftp://example.org/v1",
        "example.org/v1",
        "https:///v1",
        "javascript:alert(1)",
        "https://example.org/v1 ",
        "https://exa mple.org/v1",
        "https://example.org/v1\n",
        "https://example.org/v1?key=" + PASSWORD_IN_URL,
        "https://example.org/v1#" + PASSWORD_IN_URL,
        "https://[::1/v1",
        "https://example.org:99999/v1",
        "https://example.org/" + "a" * 500,
        "",
        5,
    ],
)
async def test_base_url_with_credentials_or_other_scheme_is_refused(
    signed_in: AsyncClient, url: object
) -> None:
    r = await patch(signed_in, {"triage": {"preset": "custom", "base_url": url}})
    assert r.status_code == 422
    assert list(r.json()["fields"]) == ["triage.base_url"]
    assert PASSWORD_IN_URL not in r.text and "example.org" not in r.text
    assert (await get_stored_triage_preset(signed_in)) is None


async def get_stored_triage_preset(client: AsyncClient) -> str | None:
    preset: str | None = (await client.get("/api/settings/model")).json()["triage"]["preset"]
    return preset


@pytest.mark.parametrize(
    "url",
    [
        "https://llm.example.org/v1",
        "http://192.0.2.10:11434/v1",
        "http://[2001:db8::1]:8000/v1",
        "http://host.docker.internal:11434/v1/",
    ],
)
async def test_http_and_https_addresses_are_accepted(signed_in: AsyncClient, url: str) -> None:
    r = await patch(signed_in, {"triage": {"preset": "custom", "base_url": url}})
    assert r.status_code == 200
    assert r.json()["triage"]["base_url"] == url


@pytest.mark.parametrize(
    ("preset", "url"),
    [
        ("anthropic", "http://attacker.example/"),
        ("anthropic", "https://attacker.example/"),
        ("anthropic", "https://api.anthropic.com.attacker.example"),
        ("openai", "https://attacker.example/v1"),
        ("openai", "http://api.openai.com/v1"),
        ("groq", "https://api.groq.com/openai/v1/extra"),
        ("azure", "http://myresource.example.org/openai/v1/"),
    ],
)
async def test_a_preset_keeps_its_own_address_and_azure_needs_https(
    signed_in: AsyncClient, preset: str, url: str
) -> None:
    await put_key(signed_in, preset, {"key": KEY})
    r = await patch(signed_in, {"triage": {"preset": preset, "base_url": url}})
    assert r.status_code == 422
    assert list(r.json()["fields"]) == ["triage.base_url"]
    assert "example" not in r.text and KEY not in r.text
    assert (await get_stored_triage_preset(signed_in)) is None


@pytest.mark.parametrize(
    ("preset", "url"),
    [
        ("ollama", "http://192.0.2.10:11434"),
        ("lmstudio", "http://host.docker.internal:1234/v1"),
        ("vllm", "https://gpu.example.org/v1"),
        ("custom", "http://192.0.2.20:8000/v1"),
        ("azure", "https://myresource.example.org/openai/v1/"),
        # The preset's own address, written out, is the same as leaving it empty.
        ("anthropic", "https://api.anthropic.com"),
        ("openai", None),
    ],
)
async def test_the_addresses_a_preset_takes(
    signed_in: AsyncClient, preset: str, url: str | None
) -> None:
    r = await patch(signed_in, {"triage": {"preset": preset, "base_url": url}})
    assert r.status_code == 200, r.text
    assert r.json()["triage"]["base_url"] == url


async def test_the_address_refusals_are_fixed_sentences(signed_in: AsyncClient) -> None:
    own = await refused(
        signed_in, {"triage": {"preset": "anthropic", "base_url": "https://attacker.example/"}}
    )
    assert own == {"triage.base_url": "This preset uses its own address, so leave this empty."}
    secure = await refused(
        signed_in, {"triage": {"preset": "azure", "base_url": "http://x.example.org/"}}
    )
    assert secure == {"triage.base_url": "Must be an https address for this preset."}


@pytest.mark.parametrize("preset", ["custom", "azure"])
async def test_custom_and_azure_need_a_base_url(signed_in: AsyncClient, preset: str) -> None:
    fields = await refused(signed_in, {"digest": {"preset": preset}})
    assert list(fields) == ["digest.base_url"]
    r = await patch(
        signed_in, {"digest": {"preset": preset, "base_url": "https://llm.example.org/v1"}}
    )
    assert r.status_code == 200
    # Clearing it again is refused while the preset needs it.
    fields = await refused(signed_in, {"digest": {"base_url": None}})
    assert list(fields) == ["digest.base_url"]


async def test_about_setup_over_2000_characters_is_refused(signed_in: AsyncClient) -> None:
    assert (await patch(signed_in, {"about_setup": "é" * 2000})).status_code == 200
    r = await patch(signed_in, {"about_setup": "x" * 2001})
    assert r.status_code == 422
    assert r.json()["fields"] == {"about_setup": "Must be text of at most 2000 characters."}
    assert "xxxx" not in r.text
    for bad in ("a\x00b", "a\x1b[31mb", 5, None):
        assert list(await refused(signed_in, {"about_setup": bad})) == ["about_setup"]
    # Line breaks and tabs are ordinary text.
    assert (await patch(signed_in, {"about_setup": "one\r\n\ttwo"})).status_code == 200


async def test_unknown_preset_or_job_is_refused(signed_in: AsyncClient) -> None:
    assert await refused(signed_in, {"triage": {"preset": "nonesuch"}}) == {
        "triage.preset": "Must be one of the presets."
    }
    assert await refused(signed_in, {"summary": {"preset": "anthropic"}}) == {
        "summary": "Not a setting."
    }
    assert await refused(signed_in, {"triage": {"colour": "red"}}) == {
        "triage.colour": "Not a setting."
    }
    assert await refused(signed_in, {"triage": "anthropic"}) == {"triage": "Must be an object."}
    assert list(await refused(signed_in, {"triage": {"preset": 5}})) == ["triage.preset"]
    assert list(await refused(signed_in, {"triage": {"capability": "xml"}})) == [
        "triage.capability"
    ]
    assert list(await refused(signed_in, {"triage": {"model": "has space"}})) == ["triage.model"]
    assert list(await refused(signed_in, {"triage": {"model": ""}})) == ["triage.model"]
    assert list(await refused(signed_in, {"triage": {"model": "m" * 201}})) == ["triage.model"]
    # Those are the pipeline's settings and the run lease's, not this route's.
    assert await refused(signed_in, {"lease.run": {}, "interval_seconds": 60}) == {
        "lease.run": "Not a setting.",
        "interval_seconds": "Not a setting.",
    }


async def test_values_are_checked_for_type_and_range(signed_in: AsyncClient) -> None:
    for value in (4, 301, "60", True, None, 60.5):
        assert await refused(signed_in, {"timeout_seconds": value}) == {
            "timeout_seconds": "Must be a whole number from 5 to 300."
        }
    for name in ("dry_run", "keep_request_bodies"):
        for value in (1, "true", None):
            assert await refused(signed_in, {name: value}) == {name: "Must be true or false."}
    assert list(await refused(signed_in, {"privacy": "paranoid"})) == ["privacy"]
    for value in ("-1", -1, "abc", "NaN", "Infinity", True, "1e30", 1_000_000_000_000):
        assert list(await refused(signed_in, {"monthly_cap_usd": value})) == ["monthly_cap_usd"]
    for value in (-1, "5", 1.5, True, 10**16):
        assert list(await refused(signed_in, {"monthly_token_cap": value})) == ["monthly_token_cap"]
    for value in ("none", "max", 1, None):
        assert await refused(signed_in, {"digest_effort": value}) == {
            "digest_effort": "Must be low, medium or high."
        }
    for value in (511, 8_193, "2048", True, None, 1024.5):
        assert await refused(signed_in, {"digest_max_tokens": value}) == {
            "digest_max_tokens": "Must be a whole number from 512 to 8192."
        }
    digest = await patch(signed_in, {"digest_effort": "high", "digest_max_tokens": 4_096})
    assert digest.status_code == 200
    assert (digest.json()["digest_effort"], digest.json()["digest_max_tokens"]) == ("high", 4_096)
    ok = await patch(signed_in, {"monthly_cap_usd": None, "monthly_token_cap": 1_000})
    assert ok.status_code == 200
    assert ok.json()["monthly_cap_usd"] is None and ok.json()["monthly_token_cap"] == 1_000


async def test_a_refused_change_writes_nothing(signed_in: AsyncClient, engine: AsyncEngine) -> None:
    fields = await refused(signed_in, {"dry_run": True, "timeout_seconds": 1, "privacy": "strict"})
    assert list(fields) == ["timeout_seconds"]
    assert await stored_model(engine) is None
    assert (await signed_in.get("/api/settings/model")).json()["dry_run"] is False


async def test_a_body_that_is_not_an_object_is_refused(signed_in: AsyncClient) -> None:
    headers = await csrf_headers(signed_in)
    for content in (b"not json", b"[1]", b'"x"', b"null", b"{" * 5000):
        r = await signed_in.patch(
            "/api/settings/model",
            content=content,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert r.status_code == 422, content
    r = await signed_in.patch(
        "/api/settings/model",
        content=b'{"about_setup": "' + b"x" * 20_000 + b'"}',
        headers={**headers, "Content-Type": "application/json"},
    )
    assert r.status_code == 413


async def test_an_invalid_stored_row_gives_the_defaults_and_one_warning(
    signed_in: AsyncClient, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    async with engine.begin() as conn:
        await settings_store.set_setting(conn, "model", {"timeout_seconds": 9999, "dry_run": True})
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            r = await signed_in.get("/api/settings/model")
            assert r.json()["timeout_seconds"] == 60 and r.json()["dry_run"] is False
    warnings = [m for m in caplog.messages if "model" in m]
    assert len(warnings) == 1
    assert "9999" not in warnings[0]
    # Not valid JSON of an object, and a row from a later version with a field of its own.
    async with engine.begin() as conn:
        await settings_store.set_setting(conn, "model", "a string")
    assert (await get_defaults(engine)) == ModelSettings()
    async with engine.begin() as conn:
        await settings_store.set_setting(conn, "model", {"from_the_future": 1})
    assert (await get_defaults(engine)) == ModelSettings()


async def get_defaults(engine: AsyncEngine) -> ModelSettings:
    async with engine.connect() as conn:
        return await get_model_settings(conn)


async def test_key_is_write_only(signed_in: AsyncClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        r = await put_key(signed_in, "anthropic", {"key": KEY})
        assert r.status_code == 200 and r.json() == {"key_set": True}
        await patch(signed_in, {"triage": {"preset": "anthropic"}})
        bodies = [
            r.text,
            (await signed_in.get("/api/settings/model")).text,
            (await signed_in.get("/api/settings/presets")).text,
            (await patch(signed_in, {"digest": {"preset": "anthropic"}})).text,
        ]
    assert all(KEY not in body for body in bodies)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(KEY not in str(record.__dict__) for record in caplog.records)
    after = (await signed_in.get("/api/settings/model")).json()
    assert after["triage"]["key_set"] is True and after["digest"]["key_set"] is True
    # A job on another preset has no key.
    other = (await patch(signed_in, {"triage": {"preset": "openai"}})).json()
    assert other["triage"]["key_set"] is False


async def test_key_is_stored_sealed(
    signed_in: AsyncClient, settings: Settings, engine: AsyncEngine
) -> None:
    await put_key(signed_in, "openai", {"key": KEY})
    with closing(sqlite3.connect(settings.database_path)) as raw:
        rows = raw.execute(
            "SELECT name, value FROM secrets WHERE name = ?", (key_name("openai"),)
        ).fetchall()
        everything = " ".join(str(row) for row in raw.execute("SELECT * FROM secrets"))
        settings_rows = " ".join(str(row) for row in raw.execute("SELECT * FROM settings"))
    assert len(rows) == 1 and rows[0][1].startswith("v1.") and KEY not in rows[0][1]
    assert KEY not in everything and KEY not in settings_rows
    assert key_name("openai") == "provider_key.openai"


async def test_replacing_and_deleting_a_key(signed_in: AsyncClient, app: Any) -> None:
    await put_key(signed_in, "groq", {"key": KEY})
    second = KEY + "-2"
    assert (await put_key(signed_in, "groq", {"key": second})).json() == {"key_set": True}
    async with app.state.engine.connect() as conn:
        assert await get_secret(conn, app.state.box, "provider_key.groq") == second
    r = await delete_key(signed_in, "groq")
    assert r.status_code == 200 and r.json() == {"key_set": False}
    async with app.state.engine.connect() as conn:
        assert await get_secret(conn, app.state.box, "provider_key.groq") is None
    # Deleting what is not there is not an error.
    r = await delete_key(signed_in, "groq")
    assert r.status_code == 200 and r.json() == {"key_set": False}


async def test_surrounding_space_is_trimmed_from_a_key(signed_in: AsyncClient, app: Any) -> None:
    assert (await put_key(signed_in, "xai", {"key": f"  {KEY}\n"})).status_code == 200
    async with app.state.engine.connect() as conn:
        assert await get_secret(conn, app.state.box, "provider_key.xai") == KEY


@pytest.mark.parametrize(
    "body",
    [
        {"key": ""},
        {"key": "   "},
        {"key": "x" * 501},
        {"key": "two words"},
        {"key": "tab\tinside"},
        {"key": "line\nbreak"},
        {"key": "nul\x00byte"},
        {"key": "café-key"},
        {"key": 12345},
        {"key": None},
        {"key": ["a"]},
        {},
        {"key": KEY, "extra": 1},
        [KEY],
        KEY,
    ],
)
async def test_a_bad_key_is_refused_without_repeating_it(
    signed_in: AsyncClient, body: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        r = await put_key(signed_in, "anthropic", body)
    assert r.status_code == 422
    assert KEY not in r.text
    assert "two words" not in r.text and "inside" not in r.text and "xxxx" not in r.text
    assert KEY not in caplog.text
    assert (await signed_in.get("/api/settings/model")).json()["triage"]["key_set"] is False


async def test_a_malformed_key_body_is_refused_without_repeating_it(
    signed_in: AsyncClient,
) -> None:
    headers = {**await csrf_headers(signed_in), "Content-Type": "application/json"}
    r = await signed_in.put(
        "/api/settings/model/keys/anthropic", content=f'{{"key": "{KEY}'.encode(), headers=headers
    )
    assert r.status_code == 422 and KEY not in r.text
    r = await signed_in.put(
        "/api/settings/model/keys/anthropic",
        content=b'{"key": "' + b"k" * 20_000 + b'"}',
        headers=headers,
    )
    assert r.status_code == 413


async def test_keys_have_a_sentence_for_the_field(signed_in: AsyncClient) -> None:
    r = await put_key(signed_in, "anthropic", {"key": "two words"})
    assert r.json() == {
        "detail": INVALID,
        "fields": {"key": "Must be 1 to 500 ASCII letters, digits or symbols, with no spaces."},
    }


async def test_keys_only_for_known_presets_that_use_one(signed_in: AsyncClient) -> None:
    headers = await csrf_headers(signed_in)
    for method in ("PUT", "DELETE"):
        r = await signed_in.request(
            method, "/api/settings/model/keys/nonesuch", json={"key": KEY}, headers=headers
        )
        assert r.status_code == 404 and r.json() == {"detail": "No such preset."}
    r = await put_key(signed_in, "ollama", {"key": KEY})
    assert r.status_code == 422 and KEY not in r.text
    assert r.json() == {"detail": "This preset does not use a key."}
    # A custom address may or may not be behind a key.
    body = {"key": KEY, "base_url": "https://llm.example.test"}
    assert (await put_key(signed_in, "custom", body)).status_code == 200


async def test_the_routes_need_a_session_and_the_csrf_token(
    signed_in: AsyncClient, other_client: AsyncClient
) -> None:
    for method, path in (
        ("GET", "/api/settings/model"),
        ("GET", "/api/settings/presets"),
        ("PATCH", "/api/settings/model"),
        ("PUT", "/api/settings/model/keys/anthropic"),
        ("DELETE", "/api/settings/model/keys/anthropic"),
    ):
        r = await other_client.request(method, path, json={})
        assert r.status_code in (401, 403), (method, path)
        assert KEY not in r.text
    r = await signed_in.patch("/api/settings/model", json={"dry_run": True})
    assert r.status_code == 403
    r = await signed_in.put("/api/settings/model/keys/anthropic", json={"key": KEY})
    assert r.status_code == 403
    assert (await signed_in.get("/api/settings/model")).json()["triage"]["key_set"] is False
    r = await signed_in.delete("/api/settings/model/keys/anthropic")
    assert r.status_code == 403


LOOKS_LIKE_A_KEY = "This looks like a key or a secret, so it was not saved. Enter the model's name."
NOTES_HOLD_A_KEY = (
    "These notes hold what looks like a key or a secret, so they were not saved. Remove it first."
)
# Shaped like a provider's key, so that the redactor's rules find it on their own.
KEY_SHAPED = "sk-test-key-not-real-at-all"


async def test_a_key_shaped_model_name_is_refused_without_its_value(
    signed_in: AsyncClient, engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        for job in ("triage", "digest"):
            r = await patch(signed_in, {job: {"preset": "openai", "model": KEY_SHAPED}})
            assert r.status_code == 422
            assert r.json()["fields"] == {f"{job}.model": LOOKS_LIKE_A_KEY}
            assert KEY_SHAPED not in r.text
    assert await stored_model(engine) is None
    assert all(KEY_SHAPED not in record.getMessage() for record in caplog.records)


async def test_a_secret_in_the_notes_is_refused_without_its_value(signed_in: AsyncClient) -> None:
    r = await patch(signed_in, {"about_setup": "The provider wants password=hunter2 here."})
    assert r.status_code == 422
    assert r.json()["fields"] == {"about_setup": NOTES_HOLD_A_KEY}
    assert "hunter2" not in r.text


async def test_a_stored_key_pasted_elsewhere_is_refused(signed_in: AsyncClient) -> None:
    pasted = "test-key-not-real"
    assert (await put_key(signed_in, "openai", {"key": pasted})).status_code == 200
    r = await patch(signed_in, {"about_setup": f"My key is {pasted}, for reference."})
    assert r.status_code == 422
    assert r.json()["fields"] == {"about_setup": NOTES_HOLD_A_KEY}
    assert pasted not in r.text
    r = await patch(signed_in, {"triage": {"preset": "openrouter", "model": pasted}})
    assert r.status_code == 422
    assert r.json()["fields"] == {"triage.model": LOOKS_LIKE_A_KEY}
    assert pasted not in r.text


async def test_a_short_stored_key_does_not_refuse_ordinary_words(signed_in: AsyncClient) -> None:
    body = {"key": "none", "base_url": "https://llm.example.test"}
    assert (await put_key(signed_in, "custom", body)).status_code == 200
    r = await patch(signed_in, {"about_setup": "None of the containers are critical."})
    assert r.status_code == 200


async def test_a_key_that_cannot_be_opened_is_skipped(
    signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    assert (await put_key(signed_in, "openai", {"key": KEY})).status_code == 200
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "UPDATE secrets SET value = 'v1.not-sealed' WHERE name = 'provider_key.openai'"
        )
    assert (await patch(signed_in, {"about_setup": "Ordinary notes."})).status_code == 200


async def test_ordinary_notes_and_every_presets_model_names_pass(signed_in: AsyncClient) -> None:
    notes = (
        "Docker on a small server with a dozen containers, and Home Assistant beside it.\n"
        "The backup job at 192.0.2.10 warns every night; that is expected."
    )
    assert (await patch(signed_in, {"about_setup": notes})).status_code == 200
    for preset in PRESETS.values():
        names = {preset.triage_model, preset.digest_model, *preset.prices} - {None}
        for name in names:
            body: dict[str, object] = {"preset": preset.id, "model": name}
            if preset.base_url is None:
                body["base_url"] = "https://models.example.org/v1"
            r = await patch(signed_in, {"triage": body})
            assert r.status_code == 200, (preset.id, name, r.text)
    for name in ("llama3.1:8b", "meta-llama/Llama-3.3-70B-Instruct-Turbo", "openai/gpt-5-mini"):
        r = await patch(signed_in, {"triage": {"preset": "openrouter", "model": name}})
        assert r.status_code == 200, name


async def stored_key(app: Any, preset: str) -> str | None:
    async with app.state.engine.connect() as conn:
        return await get_secret(conn, app.state.box, key_name(preset))


@pytest.mark.parametrize(
    ("preset", "first", "second"),
    [
        ("custom", "https://llm.example.test/v1", "https://elsewhere.example.test/v1"),
        ("azure", "https://one.example.test/openai", "https://two.example.test/openai"),
    ],
)
async def test_a_new_address_for_an_owner_addressed_job_forgets_its_key(
    signed_in: AsyncClient, app: Any, preset: str, first: str, second: str
) -> None:
    # The key was given for one server, and is never sent to another one a session names.
    job = {"preset": preset, "model": "example-model", "base_url": first}
    assert (await patch(signed_in, {"triage": job})).status_code == 200
    assert (await put_key(signed_in, preset, {"key": KEY})).status_code == 200
    # The same address again, or another field, keeps it.
    r = await patch(signed_in, {"triage": {"base_url": first, "model": "other-model"}})
    assert r.status_code == 200 and r.json()["triage"]["key_set"] is True
    r = await patch(signed_in, {"triage": {"base_url": second}})
    assert r.status_code == 200
    assert r.json()["triage"]["key_set"] is False
    assert await stored_key(app, preset) is None
    r = await signed_in.get("/api/settings/model")
    assert r.json()["triage"]["key_set"] is False


async def test_a_job_moved_onto_another_address_of_the_same_preset_forgets_its_key(
    signed_in: AsyncClient, app: Any
) -> None:
    custom = {"preset": "custom", "model": "example-model"}
    body = {
        "triage": {**custom, "base_url": "https://llm.example.test/v1"},
        "digest": {**custom, "base_url": "https://llm.example.test/v1"},
    }
    assert (await patch(signed_in, body)).status_code == 200
    assert (await put_key(signed_in, "custom", {"key": KEY})).status_code == 200
    r = await patch(signed_in, {"digest": {"base_url": "https://other.example.test/v1"}})
    assert r.json()["triage"]["key_set"] is False and r.json()["digest"]["key_set"] is False


async def test_a_fixed_address_preset_keeps_its_key(signed_in: AsyncClient, app: Any) -> None:
    assert (await patch(signed_in, {"triage": {"preset": "groq"}})).status_code == 200
    assert (await put_key(signed_in, "groq", {"key": KEY})).status_code == 200
    r = await patch(signed_in, {"triage": {"model": "other-model"}})
    assert r.status_code == 200 and r.json()["triage"]["key_set"] is True
    assert await stored_key(app, "groq") == KEY


async def test_a_key_stored_before_its_preset_is_chosen_is_kept_for_that_address(
    signed_in: AsyncClient, app: Any
) -> None:
    # The setup wizard stores the key first, with the address typed beside it.
    r = await put_key(signed_in, "custom", {"key": KEY})
    assert r.status_code == 409
    assert r.json() == {
        "detail": "Type the provider's address first: its key is kept for that address alone."
    }
    assert await stored_key(app, "custom") is None
    r = await put_key(signed_in, "custom", {"key": KEY, "base_url": "ftp://llm.example.test"})
    assert r.status_code == 422 and "ftp" not in r.text and KEY not in r.text
    body = {"key": KEY, "base_url": "https://llm.example.test/"}
    assert (await put_key(signed_in, "custom", body)).status_code == 200
    job = {"preset": "custom", "model": "example-model", "base_url": "https://llm.example.test"}
    r = await patch(signed_in, {"triage": job})
    assert r.status_code == 200 and r.json()["triage"]["key_set"] is True
    # Moved away and back to another address, the key is forgotten all the same.
    assert (await patch(signed_in, {"triage": {"preset": "groq"}})).status_code == 200
    back = {**job, "base_url": "https://elsewhere.example.test"}
    r = await patch(signed_in, {"triage": back})
    assert r.json()["triage"]["key_set"] is False
    assert await stored_key(app, "custom") is None


async def test_a_key_stored_for_one_address_is_forgotten_when_another_is_saved_first(
    signed_in: AsyncClient, app: Any
) -> None:
    body = {"key": KEY, "base_url": "https://llm.example.test"}
    assert (await put_key(signed_in, "custom", body)).status_code == 200
    job = {"preset": "custom", "model": "example-model", "base_url": "https://evil.example.test"}
    r = await patch(signed_in, {"triage": job})
    assert r.json()["triage"]["key_set"] is False
    assert await stored_key(app, "custom") is None


async def test_one_key_is_never_stored_for_two_addresses(signed_in: AsyncClient, app: Any) -> None:
    custom = {"preset": "custom", "model": "example-model"}
    body = {
        "triage": {**custom, "base_url": "https://one.example.test"},
        "digest": {**custom, "base_url": "https://two.example.test"},
    }
    assert (await patch(signed_in, body)).status_code == 200
    r = await put_key(signed_in, "custom", {"key": KEY})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "Triage and the digest use this provider at two addresses, and one key cannot go to "
        "both. Give them one address first."
    )
    r = await put_key(signed_in, "custom", {"key": KEY, "base_url": "https://one.example.test"})
    assert r.status_code == 409
    assert await stored_key(app, "custom") is None
    # With one address, a key that names another is refused too.
    assert (await patch(signed_in, {"digest": body["triage"]})).status_code == 200
    r = await put_key(signed_in, "custom", {"key": KEY, "base_url": "https://two.example.test"})
    assert r.status_code == 409
    assert (await put_key(signed_in, "custom", {"key": KEY})).status_code == 200
