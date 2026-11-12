"""Model providers as data, so that adding one is a small contribution.

Base URLs, authentication and the structured-output capability come from each provider's own
documentation (see docs/providers.md for the pages). Where a page did not state something plainly
the value here is the cautious one, or it is left for the owner to fill in.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

# The strictest way a provider can be asked for structured output: a JSON schema it enforces, a
# JSON object it only promises is valid JSON, or a prompt that asks for JSON and nothing more.
Capability = Literal["json_schema", "json_object", "prompt_only"]
AuthStyle = Literal["x_api_key", "bearer", "api_key_header", "none"]


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal | None = None
    cache_write: Decimal | None = None


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    adapter: Literal["anthropic", "openai"]
    # None when the address is the owner's own (a deployment, a server of theirs).
    base_url: str | None
    auth: AuthStyle
    key_required: bool
    triage_model: str | None
    digest_model: str | None
    capability: Capability
    prices: Mapping[str, Price] = field(default_factory=dict)
    local: bool = False
    # Exercised by the maintainer before each release; the rest are community presets.
    tested: bool = False


def _price(input: str, output: str, cache_read: str, cache_write: str) -> Price:
    return Price(Decimal(input), Decimal(output), Decimal(cache_read), Decimal(cache_write))


def _local(
    id: str, name: str, base_url: str, capability: Capability, *, tested: bool = False
) -> Preset:
    # A server of the owner's own, which costs nothing per token. `localhost` is only right
    # outside a container; inside one the owner enters the Docker host's address.
    return Preset(
        id=id,
        name=name,
        adapter="openai",
        base_url=base_url,
        auth="none",
        key_required=False,
        triage_model=None,
        digest_model=None,
        capability=capability,
        local=True,
        tested=tested,
    )


def _cloud(
    id: str,
    name: str,
    base_url: str | None,
    *,
    capability: Capability,
    triage_model: str | None = None,
    digest_model: str | None = None,
    auth: AuthStyle = "bearer",
    tested: bool = False,
) -> Preset:
    return Preset(
        id=id,
        name=name,
        adapter="openai",
        base_url=base_url,
        auth=auth,
        key_required=True,
        triage_model=triage_model,
        digest_model=digest_model,
        capability=capability,
        tested=tested,
    )


_PRESET_LIST = [
    Preset(
        id="anthropic",
        name="Anthropic",
        adapter="anthropic",
        base_url="https://api.anthropic.com",
        auth="x_api_key",
        key_required=True,
        triage_model="claude-haiku-5-5",
        digest_model="claude-sonnet-5-5",
        capability="json_schema",
        prices={
            "claude-haiku-5-5": _price("0.10", "0.50", "0.01", "0.125"),
            "claude-sonnet-5-5": _price("2", "10", "0.10", "2.50"),
        },
        tested=True,
    ),
    _cloud(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        capability="json_schema",
        triage_model="gpt-6-luna",
        digest_model="gpt-6.1-terra",
        tested=True,
    ),
    _cloud(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        # Support is per endpoint behind a model, so the owner picks a model that has it.
        capability="json_schema",
        tested=True,
    ),
    _local("ollama", "Ollama", "http://localhost:11434/v1", "json_schema", tested=True),
    _local("lmstudio", "LM Studio", "http://localhost:1234/v1", "json_schema"),
    _local("llamacpp", "llama.cpp server", "http://localhost:8080/v1", "json_schema"),
    _local("vllm", "vLLM", "http://localhost:8000/v1", "json_schema"),
    _local("localai", "LocalAI", "http://localhost:8080/v1", "json_object"),
    _cloud(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        capability="json_schema",
        triage_model="openai/gpt-oss-20b",
        digest_model="openai/gpt-oss-120b",
    ),
    _cloud(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        # The page read does not mention structured output, so only the JSON mode is assumed.
        capability="json_object",
        triage_model="deepseek-flash",
        digest_model="deepseek-v4-pro",
    ),
    _cloud("together", "Together AI", "https://api.together.ai/v1", capability="json_schema"),
    _cloud(
        "fireworks",
        "Fireworks AI",
        "https://api.fireworks.ai/inference/v1",
        capability="json_schema",
    ),
    _cloud(
        "cerebras",
        "Cerebras",
        "https://api.cerebras.ai/v1",
        capability="json_schema",
        triage_model="qwen-3.8-27b",
        digest_model="gpt-oss-120b",
    ),
    _cloud(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        capability="json_schema",
        triage_model="gemini-3.8-flash",
        digest_model="gemini-3.8-flash",
    ),
    _cloud(
        "xai",
        "xAI",
        "https://api.x.ai/v1",
        capability="json_schema",
        triage_model="grok-4.7",
        digest_model="grok-4.7",
    ),
    _cloud(
        "mistral",
        "Mistral",
        "https://api.mistral.ai/v1",
        capability="json_schema",
        triage_model="mistral-small-latest",
        digest_model="mistral-large-latest",
    ),
    # The address and the model are the owner's resource and deployments.
    _cloud("azure", "Azure OpenAI", None, capability="json_schema", auth="api_key_header"),
    Preset(
        id="custom",
        name="Custom",
        adapter="openai",
        base_url=None,
        auth="bearer",
        key_required=False,
        triage_model=None,
        digest_model=None,
        capability="prompt_only",
    ),
]

PRESETS: Mapping[str, Preset] = {preset.id: preset for preset in _PRESET_LIST}

_FREE = Price(Decimal(0), Decimal(0))


def price_for(preset: Preset, model: str, override: Price | None) -> Price | None:
    """What a model costs: nothing on a local preset, else the owner's own price, else the
    preset's, else None, which a spending cap has to be given a price or a token limit for."""
    if preset.local:
        return _FREE
    if override is not None:
        return override
    return preset.prices.get(model)
