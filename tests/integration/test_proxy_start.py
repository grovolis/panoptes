import logging

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.api.app import create_app
from panoptes.auth.proxy import ProxySettings
from panoptes.config import Settings
from panoptes.crypto import SecretBox

SECRET = "q" * 40


def app_with(settings: Settings, engine: AsyncEngine, box: SecretBox, **given: object) -> FastAPI:
    return create_app(settings.model_copy(update=given), engine, box=box)


def proxy_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if "proxy" in r.getMessage().lower()]


async def test_with_none_of_it_set_it_is_off_and_nothing_is_logged(
    settings: Settings, engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    app = app_with(settings, engine, box)
    with caplog.at_level(logging.DEBUG):
        async with app.router.lifespan_context(app):
            pass
    assert app.state.proxy is None
    assert proxy_records(caplog) == []


async def test_with_all_three_valid_it_is_on_and_nothing_is_logged(
    settings: Settings, engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    app = app_with(
        settings,
        engine,
        box,
        proxy_user_header="Remote-User",
        proxy_secret=SecretStr(SECRET),
        trusted_proxies="172.18.0.2",
    )
    with caplog.at_level(logging.DEBUG):
        async with app.router.lifespan_context(app):
            pass
    assert app.state.proxy == ProxySettings("Remote-User", SECRET.encode(), "172.18.0.2")
    assert proxy_records(caplog) == []
    assert SECRET not in caplog.text


async def test_half_set_up_starts_with_it_off_and_one_warning_that_names_no_value(
    settings: Settings, engine: AsyncEngine, box: SecretBox, caplog: pytest.LogCaptureFixture
) -> None:
    app = app_with(
        settings, engine, box, proxy_user_header="Cookie", proxy_secret=SecretStr(SECRET)
    )
    with caplog.at_level(logging.DEBUG):
        async with app.router.lifespan_context(app):
            pass
    assert app.state.proxy is None
    [record] = proxy_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage().startswith("Sign-in through a proxy is half set up: ")
    assert "PANOPTES_TRUSTED_PROXIES" in record.getMessage()
    assert SECRET not in caplog.text and "Cookie" not in caplog.text
