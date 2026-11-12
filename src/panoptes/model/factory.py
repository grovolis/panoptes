"""The provider a job talks to, from its preset and the owner's choices for it."""

from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.model.openai_api import OpenAIProvider
from panoptes.model.presets import Preset
from panoptes.store.model import JobSettings


def build_provider(preset: Preset, job: JobSettings, key: str | None) -> Provider:
    base_url = job.base_url or preset.base_url
    if base_url is None:
        raise ValueError("The preset needs an address for this job.")
    if preset.adapter == "anthropic":
        return AnthropicProvider(base_url=base_url, key=key)
    return OpenAIProvider(
        base_url=base_url,
        key=key,
        auth=preset.auth,
        capability=job.capability or preset.capability,
    )
