"""Whether a provider answers with a key at an address, and has a model, in a sentence for the
owner. `panoptes doctor`, Settings and the setup wizard share it, so that each says the same."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from panoptes.model.base import ErrorKind, Provider, ProviderError, error_sentence
from panoptes.model.factory import build_provider
from panoptes.model.presets import Preset
from panoptes.store.model import JobSettings

Outcome = Literal["ok", "model_unknown", "not_listed", "no_address"] | ErrorKind
Level = Literal["ok", "warn", "fail"]

NO_ADDRESS = "The model provider needs an address for this job."
NOT_LISTED = "The model provider does not list its models, so the key could not be checked."

# What is not the owner's to fix at once, or may well be right after all.
_WARNINGS: frozenset[Outcome] = frozenset({"not_listed", "rate_limited"})


@dataclass(frozen=True)
class ProviderCheck:
    outcome: Outcome
    level: Level
    sentence: str


Build = Callable[[Preset, JobSettings, str | None], Provider]


async def check_provider(
    preset: Preset,
    job: JobSettings,
    key: str | None,
    model: str | None,
    *,
    build: Build = build_provider,
) -> ProviderCheck:
    """Ask the provider for its models with this key, at the job's address or the preset's, and
    whether it has `model` when one is named. Saves nothing and spends nothing. `build` is the
    caller's own, so that each module's tests can stand a fake in for the provider."""
    try:
        provider = build(preset, job, key)
    except ValueError:
        return ProviderCheck("no_address", "fail", NO_ADDRESS)
    try:
        found = await provider.check(model)
    except ProviderError as error:
        return _refusal(error)
    finally:
        await provider.aclose()
    if found is None:
        return ProviderCheck("ok", "ok", f"{preset.name} answered with its models.")
    if found:
        return ProviderCheck(
            "ok", "ok", f"{preset.name} answered, and {model} is one of its models."
        )
    if preset.adapter == "anthropic":
        # Anthropic answers for each model, so one it does not know is one the key cannot use.
        return ProviderCheck(
            "model_unknown",
            "fail",
            f"{preset.name} answered, but {model} is not one of the models this key can use.",
        )
    # Another server's list may name a model otherwise than the owner does and still serve it.
    return ProviderCheck(
        "model_unknown",
        "warn",
        f"{preset.name} answered, but {model} is not among the models it lists.",
    )


def _refusal(error: ProviderError) -> ProviderCheck:
    if error.status == 404:
        # An OpenAI-compatible server need not serve `/models`; the address may well be right.
        return ProviderCheck("not_listed", "warn", NOT_LISTED)
    level: Level = "warn" if error.kind in _WARNINGS else "fail"
    return ProviderCheck(error.kind, level, error_sentence(error.kind))
