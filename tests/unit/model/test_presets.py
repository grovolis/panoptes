from decimal import Decimal
from urllib.parse import urlsplit

import pytest

from panoptes.model.presets import PRESETS, Preset, Price, price_for

IDS = {
    "anthropic",
    "openai",
    "openrouter",
    "ollama",
    "lmstudio",
    "llamacpp",
    "vllm",
    "localai",
    "groq",
    "deepseek",
    "together",
    "fireworks",
    "cerebras",
    "gemini",
    "xai",
    "mistral",
    "azure",
    "custom",
}
LOCAL = {"ollama", "lmstudio", "llamacpp", "vllm", "localai"}


def test_every_spec_preset_exists_once() -> None:
    assert set(PRESETS) == IDS
    assert all(preset.id == key for key, preset in PRESETS.items())


def test_anthropic_defaults() -> None:
    p = PRESETS["anthropic"]
    assert (p.triage_model, p.digest_model, p.capability, p.tested) == (
        "claude-haiku-5-5",
        "claude-sonnet-5-5",
        "json_schema",
        True,
    )
    assert (p.adapter, p.base_url, p.auth, p.key_required) == (
        "anthropic",
        "https://api.anthropic.com",
        "x_api_key",
        True,
    )
    assert p.prices["claude-haiku-5-5"] == Price(
        Decimal("0.10"), Decimal("0.50"), Decimal("0.01"), Decimal("0.125")
    )
    assert p.prices["claude-sonnet-5-5"] == Price(
        Decimal("2"), Decimal("10"), Decimal("0.10"), Decimal("2.50")
    )


def test_tested_presets_are_exactly_the_four() -> None:
    assert {i for i, p in PRESETS.items() if p.tested} == {
        "anthropic",
        "openai",
        "openrouter",
        "ollama",
    }


def test_local_presets_are_the_five_and_need_no_key() -> None:
    assert {i for i, p in PRESETS.items() if p.local} == LOCAL
    for preset_id in LOCAL:
        p = PRESETS[preset_id]
        assert (p.key_required, p.auth, p.prices) == (False, "none", {})
        assert urlsplit(p.base_url or "").hostname == "localhost"


def test_local_presets_cost_nothing() -> None:
    assert price_for(PRESETS["ollama"], "anything", None) == Price(Decimal(0), Decimal(0))
    # An owner's price does not turn a local model into a billed one.
    assert price_for(PRESETS["ollama"], "x", Price(Decimal(1), Decimal(1))) == Price(
        Decimal(0), Decimal(0)
    )


def test_price_for_prefers_the_owners_price_then_the_presets_then_none() -> None:
    mine = Price(Decimal(3), Decimal(4))
    anthropic = PRESETS["anthropic"]
    assert price_for(anthropic, "claude-haiku-5-5", mine) == mine
    assert price_for(anthropic, "claude-haiku-5-5", None) == anthropic.prices["claude-haiku-5-5"]
    assert price_for(anthropic, "some-other-model", None) is None
    assert price_for(PRESETS["openai"], "gpt-6-luna", None) is None


def test_base_urls_are_https_unless_local() -> None:
    for preset in PRESETS.values():
        if preset.base_url is None:
            continue
        parts = urlsplit(preset.base_url)
        assert parts.scheme == ("http" if preset.local else "https"), preset.id
        assert parts.hostname and not parts.username and not parts.password, preset.id
        assert not parts.query and not parts.fragment, preset.id


def test_only_custom_and_azure_leave_the_address_to_the_owner() -> None:
    assert {i for i, p in PRESETS.items() if p.base_url is None} == {"custom", "azure"}


@pytest.mark.parametrize("preset", list(PRESETS.values()), ids=list(PRESETS))
def test_each_preset_is_consistent(preset: Preset) -> None:
    assert preset.name
    # The Anthropic adapter speaks only to Anthropic's own API.
    assert (preset.adapter == "anthropic") == (preset.id == "anthropic")
    assert preset.key_required == (not preset.local and preset.id != "custom")
    assert (preset.auth == "none") == preset.local
    # Only Anthropic's prices were stated per million tokens by a source read for this.
    assert bool(preset.prices) == (preset.id == "anthropic")
    for price in preset.prices.values():
        assert price.input >= 0 and price.output >= 0
