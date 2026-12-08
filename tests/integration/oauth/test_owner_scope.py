"""The `owner` scope: what the owner's own app holds, which can do what the owner does in the web
app but change settings, sources, channels and sign-in. Only the iOS app is ever given it, at
every door a grant comes through, and a grant holding it is never presented under Strict."""

from urllib.parse import urlsplit

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from accounts import Owner
from oauth_flow import RESOURCE, Asking, authorize, consent, exchange, single
from panoptes.auth.grants import Scope
from panoptes.db.schema import grants
from panoptes.oauth import consent as consents
from panoptes.oauth.clients import IOS_CALLBACK, owner_allowed
from panoptes.oauth.provider import issue_code

IOS = "https://grovolis.github.io/panoptes/clients/ios.json"


def ios(scope: str = "read logs act owner") -> Asking:
    return Asking(client_id=IOS, redirect_uri=IOS_CALLBACK, scope=scope)


def test_only_the_ios_app_may_hold_it() -> None:
    assert owner_allowed(IOS)
    for other in ("pan", "https://claude.ai/oauth/claude-code-client-metadata", "", IOS + "/"):
        assert not owner_allowed(other)


async def test_the_ios_app_is_granted_it_and_never_under_strict(
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    asking = ios()
    assert (await authorize(oauth_owner, asking)).status_code == 302
    shown = (await oauth_owner.get("/api/oauth/consent")).json()
    assert shown["scopes"] == ["act", "logs", "owner", "read"]
    # Strict asked for is not kept: on the owner's own phone it would only hide their own words.
    decided = await consent(oauth_owner, account, scopes=["logs", "act", "owner"], privacy="strict")
    assert decided.status_code == 200, decided.text
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    answered = await exchange(oauth_client, asking, code)
    assert answered.status_code == 200, answered.text
    assert answered.json()["scope"].split() == ["act", "logs", "owner", "read"]
    async with engine.connect() as conn:
        privacy = await conn.scalar(select(grants.c.privacy))
    assert privacy == "standard"


async def test_the_ios_app_may_be_allowed_less(
    oauth_owner: AsyncClient, oauth_client: AsyncClient, account: Owner, engine: AsyncEngine
) -> None:
    asking = ios()
    await authorize(oauth_owner, asking)
    decided = await consent(oauth_owner, account, scopes=["logs"], privacy="strict")
    code = single(urlsplit(decided.json()["redirect"]).query)["code"]
    answered = await exchange(oauth_client, asking, code)
    assert answered.json()["scope"].split() == ["logs", "read"]
    async with engine.connect() as conn:
        assert await conn.scalar(select(grants.c.privacy)) == "strict"


async def test_no_other_client_is_given_it(oauth_owner: AsyncClient) -> None:
    asking = Asking(scope="read owner")
    opened = await authorize(oauth_owner, asking)
    assert opened.status_code == 302
    back = urlsplit(opened.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == asking.redirect_uri
    assert single(back.query)["error"] == "invalid_scope"


async def test_no_code_carries_it_for_another_client(engine: AsyncEngine) -> None:
    asking = consents.Asking(
        id="r",
        client_id="pan",
        redirect_uri="http://127.0.0.1:5000/callback",
        challenge="c" * 43,
        resource=RESOURCE,
        audience="public",
        issuer="https://example.test",
        scopes=frozenset({Scope.READ, Scope.OWNER}),
        state=None,
        opened_ms=0,
    )
    with pytest.raises(ValueError, match="owner"):
        await issue_code(engine, asking, scopes=asking.scopes, privacy="standard", now_ms=0)
