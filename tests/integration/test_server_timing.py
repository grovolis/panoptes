"""Where a signed-in read's time went, told to the owner's browser in `Server-Timing`."""

import re

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from accounts import Owner, sign_in
from panoptes.api.public_app import create_public_app
from panoptes.config import Settings

PART = re.compile(r'^(db|app|total);dur=\d+(\.\d+)?(;desc="\d+ quer(y|ies)")?$')


def parts(value: str) -> dict[str, str]:
    found = {}
    for part in value.split(","):
        part = part.strip()
        assert PART.match(part), part
        found[part.split(";", 1)[0]] = part
    return found


async def test_a_signed_in_read_says_where_its_time_went(
    client: AsyncClient, account: Owner
) -> None:
    assert (await sign_in(client, account)).status_code == 200
    r = await client.get("/api/issues")
    assert r.status_code == 200
    told = parts(r.headers["server-timing"])
    assert set(told) == {"db", "app", "total"}
    # The read asks the database at least once, and counts what it asked.
    assert re.search(r'desc="[1-9]\d* quer', told["db"])


async def test_nothing_is_told_before_sign_in(client: AsyncClient, account: Owner) -> None:
    for path in ("/api/auth/state", "/api/health", "/api/issues"):
        r = await client.get(path)
        assert "server-timing" not in r.headers, path
    # A sign-in's own answer carries no timing, so a password check is never timed for anyone.
    r = await sign_in(client, account)
    assert "server-timing" not in r.headers


async def test_the_web_app_s_files_carry_no_timing(client_with_web: AsyncClient) -> None:
    r = await client_with_web.get("/")
    assert "server-timing" not in r.headers


async def test_the_public_listener_never_tells_timing(
    app: FastAPI, settings: Settings, account: Owner
) -> None:
    public = create_public_app(app.state, settings)
    async with AsyncClient(transport=ASGITransport(app=public), base_url="http://test") as c:
        for path in ("/api/health", "/.well-known/oauth-authorization-server"):
            r = await c.get(path)
            assert "server-timing" not in r.headers, path
