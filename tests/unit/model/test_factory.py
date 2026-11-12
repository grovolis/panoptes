from decimal import Decimal

import pytest

from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.factory import build_provider
from panoptes.model.openai_api import OpenAIProvider
from panoptes.model.presets import PRESETS, Price
from panoptes.store.model import JobSettings

KEY = "sk-synthetic-provider-key-0123456789"


async def test_anthropic_preset_builds_the_anthropic_adapter() -> None:
    provider = build_provider(PRESETS["anthropic"], JobSettings(preset="anthropic"), KEY)
    try:
        assert isinstance(provider, AnthropicProvider)
        assert provider.base_url == "https://api.anthropic.com"
    finally:
        await provider.aclose()


async def test_openai_preset_takes_the_presets_address_capability_and_auth() -> None:
    provider = build_provider(PRESETS["deepseek"], JobSettings(preset="deepseek"), KEY)
    try:
        assert isinstance(provider, OpenAIProvider)
        assert provider.base_url == "https://api.deepseek.com"
        assert provider.capability == "json_object"
        assert provider.auth == "bearer"
    finally:
        await provider.aclose()


async def test_the_jobs_address_and_capability_win() -> None:
    job = JobSettings(
        preset="ollama",
        base_url="http://host.docker.internal:11434/v1",
        capability="prompt_only",
        price=Price(Decimal(1), Decimal(2)),
    )
    provider = build_provider(PRESETS["ollama"], job, None)
    try:
        assert isinstance(provider, OpenAIProvider)
        assert provider.base_url == "http://host.docker.internal:11434/v1"
        assert provider.capability == "prompt_only"
        assert provider.auth == "none"
    finally:
        await provider.aclose()


async def test_azure_sends_its_key_in_its_own_header() -> None:
    job = JobSettings(preset="azure", base_url="https://example.org/openai/v1/")
    provider = build_provider(PRESETS["azure"], job, KEY)
    try:
        assert isinstance(provider, OpenAIProvider)
        assert provider.auth == "api_key_header"
    finally:
        await provider.aclose()


def test_a_preset_without_an_address_needs_one_from_the_job() -> None:
    with pytest.raises(ValueError, match="address") as caught:
        build_provider(PRESETS["custom"], JobSettings(), KEY)
    assert KEY not in str(caught.value)


async def test_the_key_is_not_in_the_providers_repr() -> None:
    provider = build_provider(PRESETS["openai"], JobSettings(preset="openai"), KEY)
    try:
        assert KEY not in repr(provider)
    finally:
        await provider.aclose()
