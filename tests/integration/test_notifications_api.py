import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Clock, Owner, csrf_headers, sign_in
from fakes.notify import FakeWebhook
from panoptes.api.notifications import TYPE_ADDRESS
from panoptes.config import Settings
from panoptes.crypto import SecretBox
from panoptes.notify.addresses import ADDRESS
from panoptes.store import settings as settings_store
from panoptes.store.notify import ASSIGNMENT, NAME_TAKEN, Assignment, add_channel, channel_url
from panoptes.store.secrets import delete_secret

INVALID = "Some settings are not valid."
PASSWORD = "not-a-real-password"  # noqa: S105  (made up for the tests)
URL = f"json://owner:{PASSWORD}@example.org"
EMAIL = {
    "host": "smtp.example.org",
    "port": 587,
    "security": "starttls",
    "username": "owner",
    "password": PASSWORD,
    "sender": "hub@example.org",
    "recipient": "owner@example.org",
}
PUSHOVER = {
    "user_key": "test-user-not-real",
    "app_token": "test-token-not-real",
    "device": None,
    "priority": 0,
}
SETTINGS = "/api/settings/notifications"
CHANNELS = "/api/settings/notifications/channels"


@pytest.fixture(autouse=True)
def forget_warned_keys() -> Iterator[None]:
    settings_store._warned_keys.clear()
    yield
    settings_store._warned_keys.clear()


@pytest.fixture
async def signed_in(account: Owner, client: AsyncClient) -> AsyncClient:
    assert (await sign_in(client, account)).status_code == 200
    return client


async def send(client: AsyncClient, method: str, path: str, body: object = None) -> Response:
    headers = await csrf_headers(client)
    if body is None:
        return await client.request(method, path, headers=headers)
    return await client.request(method, path, json=body, headers=headers)


# Leaves the field out of the request.
OMIT = object()


def channel(**changes: object) -> dict[str, object]:
    body = {
        "name": "Phone",
        "kind": "apprise",
        "alerts": True,
        "digest": False,
        "notices": False,
        "url": URL,
    } | changes
    return {name: value for name, value in body.items() if value is not OMIT}


async def add(client: AsyncClient, **changes: object) -> dict[str, Any]:
    r = await send(client, "POST", CHANNELS, channel(**changes))
    assert r.status_code == 201, r.text
    found: dict[str, Any] = r.json()
    return found


def refusal(r: Response) -> dict[str, str]:
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == INVALID
    fields: dict[str, str] = r.json()["fields"]
    return fields


async def test_get_defaults(signed_in: AsyncClient) -> None:
    r = await signed_in.get(SETTINGS)
    assert r.status_code == 200
    assert r.json() == {
        "settings": {
            "base_url": None,
            "alerts_per_hour": 4,
            "cool_down_minutes": 30,
            "digest_time": "08:00",
            "digest_timezone": "",
            "all_clear": True,
        },
        "channels": [],
        "dry_run": False,
    }


async def test_get_reports_the_dry_run_setting(signed_in: AsyncClient) -> None:
    r = await send(signed_in, "PATCH", "/api/settings/model", {"dry_run": True})
    assert r.status_code == 200
    assert (await signed_in.get(SETTINGS)).json()["dry_run"] is True


async def test_patch_settings(signed_in: AsyncClient) -> None:
    r = await send(
        signed_in,
        "PATCH",
        SETTINGS,
        {"base_url": "https://panoptes.example.org/", "digest_timezone": "Europe/London"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["settings"]["base_url"] == "https://panoptes.example.org"
    assert body["settings"]["digest_timezone"] == "Europe/London"
    assert body["channels"] == [] and body["dry_run"] is False
    assert (await signed_in.get(SETTINGS)).json() == body


async def test_patch_settings_refuses_with_a_sentence_per_field(signed_in: AsyncClient) -> None:
    fields = refusal(
        await send(
            signed_in,
            "PATCH",
            SETTINGS,
            {"alerts_per_hour": 61, "digest_time": "24:00", "x" * 200: 1},
        )
    )
    assert set(fields) == {"alerts_per_hour", "digest_time", "x" * 80}
    assert fields["alerts_per_hour"] == "Must be a whole number from 1 to 60."
    assert (await signed_in.get(SETTINGS)).json()["settings"]["alerts_per_hour"] == 4


@pytest.mark.parametrize("body", ["[1]", "not json", '"text"'])
async def test_patch_settings_refuses_what_is_not_an_object(
    signed_in: AsyncClient, body: str
) -> None:
    headers = await csrf_headers(signed_in) | {"content-type": "application/json"}
    r = await signed_in.patch(SETTINGS, content=body, headers=headers)
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}


async def test_patch_settings_refuses_too_many_fields(signed_in: AsyncClient) -> None:
    r = await send(signed_in, "PATCH", SETTINGS, {f"f{n}": 1 for n in range(51)})
    assert r.status_code == 422 and r.json() == {"detail": "The request is not valid."}


async def test_add_an_apprise_channel(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, account: Owner
) -> None:
    r = await send(signed_in, "POST", CHANNELS, channel(digest=True))
    assert r.status_code == 201
    body = r.json()
    assert body == {
        "id": body["id"],
        "name": "Phone",
        "kind": "apprise",
        "alerts": True,
        "digest": True,
        "notices": False,
        "enabled": True,
        "address_set": True,
    }
    async with engine.connect() as conn:
        assert await channel_url(conn, box, body["id"]) == URL
    assert (await signed_in.get(SETTINGS)).json()["channels"] == [body]


async def test_add_an_email_channel(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    body = await add(signed_in, kind="email", url=OMIT, email=EMAIL)
    assert body["kind"] == "email"
    async with engine.connect() as conn:
        stored = await channel_url(conn, box, body["id"])
    assert stored is not None and stored.startswith("mailtos://")


async def test_an_email_channel_keeps_its_sender_name_sealed(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    name = "Panoptes Alerts"
    with caplog.at_level(logging.DEBUG):
        r = await send(
            signed_in,
            "POST",
            CHANNELS,
            channel(kind="email", url=OMIT, email=EMAIL | {"sender_name": name}),
        )
        listed = await signed_in.get(SETTINGS)
    assert r.status_code == 201
    for text in (r.text, listed.text, caplog.text):
        assert name not in text and "Panoptes%20Alerts" not in text
    async with engine.connect() as conn:
        stored = await channel_url(conn, box, r.json()["id"])
    assert stored is not None and "Panoptes%20Alerts" in stored
    # Replacing the address without a name leaves the channel on the bare address.
    path = f"{CHANNELS}/{r.json()['id']}/address"
    assert (await send(signed_in, "PUT", path, {"email": EMAIL})).status_code == 204
    async with engine.connect() as conn:
        stored = await channel_url(conn, box, r.json()["id"])
    assert stored is not None and "Panoptes" not in stored


@pytest.mark.parametrize(
    "name",
    [
        "x" * 61,
        "Pano\nptes",
        "Pano<ptes",
        'Say "hi"',
        "password=hunter2hunter2",
        5,
        "a:b",
        "Evil %3Cceo@bank.com%3E",
        "A%0D%0ABcc%3A x@evil.org",
        "=?utf-8?b?SGk=?=",
        "x@example.org",
        "C++",
        " Panoptes",
    ],
)
async def test_a_bad_sender_name_is_named_and_never_repeated(
    signed_in: AsyncClient, name: object, caplog: pytest.LogCaptureFixture
) -> None:
    form = EMAIL | {"sender_name": name}
    mail = await add(signed_in, kind="email", url=OMIT, email=EMAIL)
    with caplog.at_level(logging.DEBUG):
        r = await send(
            signed_in, "POST", CHANNELS, channel(name="Other", kind="email", url=OMIT, email=form)
        )
        put = await send(signed_in, "PUT", f"{CHANNELS}/{mail['id']}/address", {"email": form})
    expected = {
        "email.sender_name": (
            "Must be at most 60 letters, digits, spaces and . , - _ ( ) & ! /, with no space at "
            "the start or end or two in a row, and nothing that looks like a secret."
        )
    }
    assert refusal(r) == expected
    assert put.status_code == 422 and put.json()["fields"] == expected
    if isinstance(name, str):
        assert name not in r.text + put.text + caplog.text
    assert len((await signed_in.get(SETTINGS)).json()["channels"]) == 1


async def test_add_a_pushover_channel(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    body = await add(signed_in, kind="pushover", url=OMIT, pushover=PUSHOVER)
    async with engine.connect() as conn:
        stored = await channel_url(conn, box, body["id"])
    assert stored is not None and stored.startswith("pover://")


async def test_get_never_returns_the_address(
    signed_in: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        posted = await send(signed_in, "POST", CHANNELS, channel())
        email = await send(
            signed_in, "POST", CHANNELS, channel(name="Mail", kind="email", url=OMIT, email=EMAIL)
        )
        listed = await signed_in.get(SETTINGS)
        patched = await send(
            signed_in, "PATCH", f"{CHANNELS}/{posted.json()['id']}", {"name": "Pager"}
        )
    for r in (posted, email, listed, patched):
        assert r.status_code in (200, 201)
        assert PASSWORD not in r.text and "example.org" not in r.text
    assert listed.json()["channels"][0]["address_set"] is True
    assert PASSWORD not in caplog.text and "smtp.example.org" not in caplog.text


async def test_address_set_is_false_once_the_secret_is_gone(
    signed_in: AsyncClient, engine: AsyncEngine
) -> None:
    body = await add(signed_in)
    # As reset-2fa leaves it, having deleted the secrets the new key cannot open.
    async with engine.begin() as conn:
        await delete_secret(conn, f"channel_url.{body['id']}")
    assert (await signed_in.get(SETTINGS)).json()["channels"][0]["address_set"] is False


@pytest.mark.parametrize(
    "changes",
    [
        {"url": f"json://owner:{PASSWORD}@"},
        {"url": f"nope://owner:{PASSWORD}@example.org"},
        {"url": f"json://owner:{PASSWORD}@example.org/\x00"},
        {"url": f"json://owner:{PASSWORD}@example.org/" + "a" * 2_000},
        {"url": 5},
        {"kind": "email", "url": OMIT, "email": EMAIL | {"host": f"{PASSWORD}@bad host"}},
        {"kind": "email", "url": OMIT, "email": EMAIL | {"password": PASSWORD + "\x00"}},
        {"kind": "email", "url": OMIT, "email": EMAIL | {PASSWORD: 1}},
        {"kind": "pushover", "url": OMIT, "pushover": PUSHOVER | {"app_token": PASSWORD + " x"}},
    ],
)
async def test_refusal_never_repeats_the_address(
    signed_in: AsyncClient, changes: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    body = channel(**changes)
    with caplog.at_level(logging.DEBUG):
        r = await send(signed_in, "POST", CHANNELS, body)
    assert r.status_code == 422 and PASSWORD not in r.text
    assert PASSWORD not in caplog.text
    assert (await signed_in.get(SETTINGS)).json()["channels"] == []


async def test_an_address_apprise_refuses_is_named_with_the_address_sentence(
    signed_in: AsyncClient,
) -> None:
    fields = refusal(await send(signed_in, "POST", CHANNELS, channel(url="nope")))
    assert fields == {"url": ADDRESS}


async def test_an_email_form_is_refused_field_by_field(signed_in: AsyncClient) -> None:
    form = EMAIL | {"port": 0, "sender": "hub", "extra": 1}
    fields = refusal(
        await send(signed_in, "POST", CHANNELS, channel(kind="email", url=OMIT, email=form))
    )
    assert set(fields) == {"email.port", "email.sender", "email"}
    assert fields["email.port"] == "Must be a whole number from 1 to 65535."
    # A field of the form is not named, since its name could be part of the address.
    assert fields["email"] == "Holds a field that is not part of the form."


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"url": OMIT}, {"url": "Needed for this kind of channel."}),
        ({"email": EMAIL}, {"email": "Not used for this kind of channel."}),
        (
            {"kind": "email"},
            {
                "email": "Needed for this kind of channel.",
                "url": "Not used for this kind of channel.",
            },
        ),
        ({"kind": "pushover", "url": OMIT, "pushover": [1]}, {"pushover": "Must be an object."}),
        ({"kind": "sms"}, {"kind": "Must be email, pushover or apprise."}),
        ({"kind": None}, {"kind": "Must be email, pushover or apprise."}),
        ({"name": None}, {"name": "Must be 1 to 60 printable characters."}),
        ({"alerts": None}, {"alerts": "Must be true or false."}),
        # Never named, since a pasted address could arrive as a key.
        ({"loud": True}, {"unknown": "Holds a field that is not used here."}),
        ({"enabled": "yes"}, {"enabled": "Must be true or false."}),
    ],
)
async def test_a_channel_request_is_refused_field_by_field(
    signed_in: AsyncClient, changes: dict[str, object], expected: dict[str, str]
) -> None:
    assert refusal(await send(signed_in, "POST", CHANNELS, channel(**changes))) == expected


async def test_channel_needs_an_assignment(signed_in: AsyncClient) -> None:
    fields = refusal(
        await send(signed_in, "POST", CHANNELS, channel(alerts=False, digest=False, notices=False))
    )
    assert fields == {"assignment": "Choose at least one of alerts, the digest and system notices."}
    assert fields["assignment"] == ASSIGNMENT


async def test_channel_name_unique(signed_in: AsyncClient) -> None:
    await add(signed_in)
    fields = refusal(await send(signed_in, "POST", CHANNELS, channel()))
    assert fields == {"name": "A channel with this name exists."} == {"name": NAME_TAKEN}
    other = await add(signed_in, name="Pager")
    fields = refusal(await send(signed_in, "PATCH", f"{CHANNELS}/{other['id']}", {"name": "Phone"}))
    assert fields == {"name": NAME_TAKEN}


async def test_patch_a_channel(signed_in: AsyncClient) -> None:
    body = await add(signed_in)
    r = await send(
        signed_in,
        "PATCH",
        f"{CHANNELS}/{body['id']}",
        {"enabled": False, "notices": True, "alerts": False},
    )
    assert r.status_code == 200
    assert r.json() == body | {"enabled": False, "notices": True, "alerts": False}
    fields = refusal(await send(signed_in, "PATCH", f"{CHANNELS}/{body['id']}", {"notices": False}))
    assert fields == {"assignment": ASSIGNMENT}
    fields = refusal(await send(signed_in, "PATCH", f"{CHANNELS}/{body['id']}", {"kind": "email"}))
    assert fields == {"kind": "Not a setting."}
    fields = refusal(await send(signed_in, "PATCH", f"{CHANNELS}/{body['id']}", {"url": URL}))
    assert fields == {"url": "Not a setting."}


async def test_replace_an_address(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    body = await add(signed_in)
    other = "json://owner:another-not-real-password@example.org"
    r = await send(signed_in, "PUT", f"{CHANNELS}/{body['id']}/address", {"url": other})
    assert r.status_code == 204 and r.text == ""
    async with engine.connect() as conn:
        assert await channel_url(conn, box, body["id"]) == other


async def test_replace_an_address_must_fit_the_kind(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    body = await add(signed_in, kind="pushover", url=OMIT, pushover=PUSHOVER)
    path = f"{CHANNELS}/{body['id']}/address"
    fields = refusal(await send(signed_in, "PUT", path, {"url": URL}))
    assert fields == {
        "pushover": "Needed for this kind of channel.",
        "url": "Not used for this kind of channel.",
    }
    r = await send(signed_in, "PUT", path, {"pushover": PUSHOVER | {"user_key": PASSWORD + " "}})
    assert r.status_code == 422 and PASSWORD not in r.text
    r = await send(signed_in, "PUT", path, {"pushover": PUSHOVER | {"device": "phone"}})
    assert r.status_code == 204
    async with engine.connect() as conn:
        stored = await channel_url(conn, box, body["id"])
    assert stored is not None and "phone" in stored
    fields = refusal(await send(signed_in, "PUT", path, {"pushover": PUSHOVER, "name": "x"}))
    assert fields == {"unknown": "Holds a field that is not used here."}


async def test_unknown_keys_of_an_address_route_are_never_named(signed_in: AsyncClient) -> None:
    pasted = f"json://owner:{PASSWORD}@example.org"
    r = await send(signed_in, "POST", CHANNELS, channel() | {pasted: True})
    assert refusal(r) == {"unknown": "Holds a field that is not used here."}
    assert PASSWORD not in r.text
    body = await add(signed_in)
    r = await send(signed_in, "PUT", f"{CHANNELS}/{body['id']}/address", {"url": URL, pasted: 1})
    assert refusal(r) == {"unknown": "Holds a field that is not used here."}
    assert PASSWORD not in r.text


async def test_add_a_channel_turned_off(signed_in: AsyncClient) -> None:
    body = await add(signed_in, enabled=False)
    assert body["enabled"] is False
    assert (await signed_in.get(SETTINGS)).json()["channels"][0]["enabled"] is False


async def test_an_email_password_without_a_user_name_is_refused(signed_in: AsyncClient) -> None:
    form = EMAIL | {"username": ""}
    r = await send(signed_in, "POST", CHANNELS, channel(kind="email", url=OMIT, email=form))
    assert refusal(r) == {"email.password": "A password needs a user name."}
    assert PASSWORD not in r.text


async def test_delete_a_channel(signed_in: AsyncClient, settings: Settings) -> None:
    body = await add(signed_in)
    r = await send(signed_in, "DELETE", f"{CHANNELS}/{body['id']}")
    assert r.status_code == 204
    assert (await signed_in.get(SETTINGS)).json()["channels"] == []
    with closing(sqlite3.connect(settings.database_path)) as raw:
        assert raw.execute(
            "SELECT count(*) FROM secrets WHERE name LIKE 'channel%'"
        ).fetchone() == (0,)


@pytest.mark.parametrize("channel_id", ["99", "0", "x", "1" * 30])
async def test_a_missing_channel_is_404(signed_in: AsyncClient, channel_id: str) -> None:
    path = f"{CHANNELS}/{channel_id}"
    for method, target, body in (
        ("PATCH", path, {"enabled": False}),
        ("PUT", f"{path}/address", {"url": URL}),
        ("DELETE", path, None),
    ):
        r = await send(signed_in, method, target, body)
        assert r.status_code == 404, (method, target)
        assert r.json() == {"detail": "No such channel."}


async def test_test_route(
    signed_in: AsyncClient, fake_webhook: FakeWebhook, caplog: pytest.LogCaptureFixture
) -> None:
    body = await add(signed_in, url=fake_webhook.url(login=f"owner:{PASSWORD}@"))
    path = f"{CHANNELS}/{body['id']}/test"
    caplog.set_level(logging.DEBUG)
    r = await send(signed_in, "POST", path)
    assert r.status_code == 200
    assert r.json() == {"outcome": "sent", "sentence": None}
    assert fake_webhook.posts[0].body["title"] == "Test from Panoptes"
    fake_webhook.answer(500)
    r = await send(signed_in, "POST", path)
    assert r.json() == {"outcome": "failed", "sentence": "The channel did not accept the message."}
    listed = await signed_in.get(f"{SETTINGS}/deliveries")
    for found in (r, listed):
        assert PASSWORD not in found.text and "127.0.0.1" not in found.text
    assert PASSWORD not in caplog.text and "127.0.0.1" not in caplog.text


async def test_test_route_under_dry_run(signed_in: AsyncClient, fake_webhook: FakeWebhook) -> None:
    body = await add(signed_in, url=fake_webhook.url())
    await send(signed_in, "PATCH", "/api/settings/model", {"dry_run": True})
    r = await send(signed_in, "POST", f"{CHANNELS}/{body['id']}/test")
    assert r.json() == {"outcome": "logged", "sentence": None}
    assert fake_webhook.posts == []


@pytest.mark.parametrize("channel_id", ["99", "x"])
async def test_test_route_for_a_missing_channel(signed_in: AsyncClient, channel_id: str) -> None:
    r = await send(signed_in, "POST", f"{CHANNELS}/{channel_id}/test")
    assert r.status_code == 404 and r.json() == {"detail": "No such channel."}


async def test_deliveries_route_lists_failures(
    signed_in: AsyncClient, fake_webhook: FakeWebhook, clock: Clock
) -> None:
    assert (await signed_in.get(f"{SETTINGS}/deliveries")).json() == {"deliveries": []}
    body = await add(signed_in, url=fake_webhook.url())
    fake_webhook.answer(500)
    await send(signed_in, "POST", f"{CHANNELS}/{body['id']}/test")
    r = await signed_in.get(f"{SETTINGS}/deliveries")
    assert r.status_code == 200
    [row] = r.json()["deliveries"]
    assert row == {
        "id": row["id"],
        "created_ms": clock.now_ms,
        "kind": "test",
        "title": "Test from Panoptes",
        "channel": "Phone",
        "status": "failed",
        "attempts": 1,
        "sent_ms": None,
        "error": "The channel did not accept the message.",
    }


async def test_enable_channel_without_address_refused(
    signed_in: AsyncClient, engine: AsyncEngine, box: SecretBox
) -> None:
    async with engine.begin() as conn:
        restored = await add_channel(
            conn,
            box,
            name="Phone",
            kind="apprise",
            assignment=Assignment(alerts=True, digest=False, notices=False),
            url=None,
            now_ms=0,
            restore_enabled=True,
        )
    path = f"{CHANNELS}/{restored.id}"
    r = await send(signed_in, "PATCH", path, {"enabled": True, "name": "Pager"})
    assert r.status_code == 409
    assert r.json()["detail"] == TYPE_ADDRESS == "Type its address to turn it on."
    [listed] = (await signed_in.get(SETTINGS)).json()["channels"]
    assert (listed["name"], listed["enabled"], listed["address_set"]) == ("Phone", False, False)
    # Typing its address turns it on as it was in the file.
    r = await send(signed_in, "PUT", f"{path}/address", {"url": URL})
    assert r.status_code == 204
    [listed] = (await signed_in.get(SETTINGS)).json()["channels"]
    assert (listed["enabled"], listed["address_set"]) == (True, True)
