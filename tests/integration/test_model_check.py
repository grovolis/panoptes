"""`model/check.py`: what a provider's answer to a check means, in a sentence for the owner."""

from collections.abc import Awaitable, Callable
from functools import partial

import pytest

from fakes.anthropic import FakeAnthropic
from fakes.openai import FakeOpenAI
from fakes.server import Status
from panoptes.model.anthropic_api import AnthropicProvider
from panoptes.model.base import Provider
from panoptes.model.check import ProviderCheck
from panoptes.model.check import check_provider as check
from panoptes.model.factory import build_provider
from panoptes.model.presets import PRESETS, Preset
from panoptes.store.model import JobSettings

KEY = "sk-synthetic-provider-key-0123456789"
# Models the fake has and has not.
HELD = "claude-synthetic-1"
MISSPELT = "claude-misspelt-1"

Check = Callable[[Preset, JobSettings, str | None, str | None], Awaitable[ProviderCheck]]


@pytest.fixture
def check_provider(fake_anthropic: FakeAnthropic) -> Check:
    def build(preset: Preset, job: JobSettings, key: str | None) -> Provider:
        # The Anthropic preset has a fixed address; the fake stands in for it.
        if preset.id == "anthropic":
            return AnthropicProvider(base_url=fake_anthropic.base_url, key=key)
        return build_provider(preset, job, key)

    return partial(check, build=build)


def _anthropic(fake: FakeAnthropic) -> JobSettings:
    return JobSettings(preset="anthropic")


def _ollama(fake: FakeOpenAI) -> JobSettings:
    return JobSettings(preset="ollama", base_url=fake.base_url)


async def test_a_provider_that_answers_with_no_model_named(
    check_provider: Check, fake_anthropic: FakeAnthropic
) -> None:
    found = await check_provider(PRESETS["anthropic"], _anthropic(fake_anthropic), KEY, None)
    assert (found.outcome, found.level) == ("ok", "ok")
    assert found.sentence == "Anthropic answered with its models."


async def test_a_provider_that_has_the_model(
    check_provider: Check, fake_anthropic: FakeAnthropic
) -> None:
    found = await check_provider(PRESETS["anthropic"], _anthropic(fake_anthropic), KEY, HELD)
    assert (found.outcome, found.level) == ("ok", "ok")
    assert found.sentence == "Anthropic answered, and claude-synthetic-1 is one of its models."


async def test_a_model_the_key_cannot_use(
    check_provider: Check, fake_anthropic: FakeAnthropic
) -> None:
    found = await check_provider(PRESETS["anthropic"], _anthropic(fake_anthropic), KEY, MISSPELT)
    assert (found.outcome, found.level) == ("model_unknown", "fail")
    assert found.sentence == (
        "Anthropic answered, but claude-misspelt-1 is not one of the models this key can use."
    )


async def test_a_model_a_server_does_not_list_is_only_a_warning(
    check_provider: Check, fake_openai: FakeOpenAI
) -> None:
    # A server's list may name a model otherwise than the owner does, and still serve it.
    found = await check_provider(PRESETS["ollama"], _ollama(fake_openai), None, "llama-synthetic")
    assert (found.outcome, found.level) == ("model_unknown", "warn")
    assert found.sentence == (
        "Ollama answered, but llama-synthetic is not among the models it lists."
    )


async def test_a_server_with_no_list_of_models(
    check_provider: Check, fake_openai: FakeOpenAI
) -> None:
    fake_openai.script(Status(404))
    found = await check_provider(PRESETS["ollama"], _ollama(fake_openai), None, None)
    assert (found.outcome, found.level) == ("not_listed", "warn")
    assert found.sentence == (
        "The model provider does not list its models, so the key could not be checked."
    )


@pytest.mark.parametrize(
    ("code", "outcome", "level", "sentence"),
    [
        (401, "auth", "fail", "The model provider refused the key."),
        (403, "auth", "fail", "The model provider refused the key."),
        (429, "rate_limited", "warn", "The model provider is limiting requests."),
        (500, "unreachable", "fail", "The model provider could not be reached."),
        (400, "refused_request", "fail", "The model provider refused the request."),
    ],
)
async def test_a_refusal_in_the_providers_words_never(
    check_provider: Check,
    fake_anthropic: FakeAnthropic,
    code: int,
    outcome: str,
    level: str,
    sentence: str,
) -> None:
    fake_anthropic.script(Status(code))
    found = await check_provider(PRESETS["anthropic"], _anthropic(fake_anthropic), KEY, HELD)
    assert (found.outcome, found.level, found.sentence) == (outcome, level, sentence)
    assert KEY not in found.sentence


async def test_an_address_that_nothing_answers_at(
    check_provider: Check, unused_tcp_port: int
) -> None:
    job = JobSettings(preset="ollama", base_url=f"http://127.0.0.1:{unused_tcp_port}/v1")
    found = await check_provider(PRESETS["ollama"], job, None, None)
    assert (found.outcome, found.level) == ("unreachable", "fail")


async def test_a_preset_with_no_address(check_provider: Check) -> None:
    found = await check_provider(
        # Settings refuse it, so only settings that bypassed them can get here.
        PRESETS["custom"],
        JobSettings.model_construct(preset="custom"),
        None,
        None,
    )
    assert (found.outcome, found.level) == ("no_address", "fail")
    assert found.sentence == "The model provider needs an address for this job."


async def test_a_preset_that_needs_a_key_and_has_none(
    check_provider: Check, fake_anthropic: FakeAnthropic
) -> None:
    found = await check_provider(PRESETS["anthropic"], _anthropic(fake_anthropic), None, None)
    assert (found.outcome, found.level) == ("auth", "fail")
    assert fake_anthropic.requests == []
