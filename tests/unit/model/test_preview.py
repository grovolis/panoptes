from collections.abc import Mapping
from decimal import Decimal
from math import ceil

from panoptes.model.base import Usage
from panoptes.model.presets import PRESETS, Price
from panoptes.model.preview import Sending, estimate, triage_price
from panoptes.model.spend import cost_micro, triage_choice
from panoptes.store.model import JobSettings, ModelSettings
from panoptes.store.settings import VOLUME_PRESETS
from panoptes.triage.prompt import FIXED

T0 = 1_700_000_000_000
MIN = 60_000
PRICE = Price(Decimal("1"), Decimal("5"), Decimal("0.1"), Decimal("1.25"))
FRUGAL = VOLUME_PRESETS["frugal"]
BALANCED = VOLUME_PRESETS["balanced"]
THOROUGH = VOLUME_PRESETS["thorough"]


def log(
    at_ms: int = T0,
    stream: str = "1",
    level: int | None = 40,
    *,
    hard_rule: bool = False,
    first_sighting: bool = False,
    sample_bytes: int | None = 100,
) -> Sending:
    return Sending(at_ms, stream, "log", level, hard_rule, first_sighting, sample_bytes)


def groups(sendings: list[Sending], values: Mapping[str, object] = BALANCED) -> int:
    return estimate(sendings, values, PRICE, window_start_ms=T0).groups


def test_frugal_drops_warnings_balanced_sends_them() -> None:
    s = [log(level=30), log(level=40)]
    assert groups(s, FRUGAL) == 1
    assert groups(s, BALANCED) == 2


def test_hard_rule_sent_whatever_its_level() -> None:
    s = [log(level=20, hard_rule=True)]
    assert groups(s, FRUGAL) == 1
    observation = Sending(T0, "source:1", "observation", None, True, False, None)
    assert groups([observation], FRUGAL) == 1


def test_an_observation_or_a_log_without_a_level_is_sent() -> None:
    s = [Sending(T0, "1", "observation", None, False, False, None), log(level=None)]
    assert groups(s, FRUGAL) == 2


def test_first_sightings_only_under_thorough() -> None:
    s = [log(level=20, first_sighting=True, sample_bytes=None)]
    assert groups(s, FRUGAL) == 0
    assert groups(s, BALANCED) == 0
    assert groups(s, THOROUGH) == 1


def test_a_first_sighting_at_the_triage_level_is_already_an_issue() -> None:
    s = [log(level=40, first_sighting=True, sample_bytes=None)]
    assert groups(s, THOROUGH) == 0


def test_max_groups_per_bucket() -> None:
    s = [log(T0 + i) for i in range(30)]
    assert groups(s, BALANCED) == 25
    assert groups(s, FRUGAL) == 10


def test_hard_rules_are_kept_first() -> None:
    s = [log(T0 + i) for i in range(11)] + [log(T0 + 100, "2", hard_rule=True)]
    e = estimate(s, FRUGAL, PRICE, window_start_ms=T0)
    assert (e.groups, e.requests) == (10, 2)


def test_frugal_interval_merges_buckets() -> None:
    s = [log(T0 + minute * MIN + i) for minute in (0, 5, 10) for i in range(4)]
    assert groups(s, FRUGAL) == 10
    assert groups(s, BALANCED) == 12


def test_requests_count_streams_per_bucket() -> None:
    s = [log(stream="1"), log(stream="1"), log(stream="2")]
    assert estimate(s, BALANCED, PRICE, window_start_ms=T0).requests == 2
    later = [log(stream="1"), log(T0 + 5 * MIN, stream="1")]
    assert estimate(later, BALANCED, PRICE, window_start_ms=T0).requests == 2


def test_cost_matches_cost_micro() -> None:
    e = estimate([log(sample_bytes=100)], BALANCED, PRICE, window_start_ms=T0)
    tokens_in = ceil((400 + 3 * 100) / 4)
    fixed = ceil(len(FIXED.encode()) / 4)
    assert e.cost_micro == cost_micro(Usage(tokens_in, 120, fixed, 0), PRICE)[0]


def test_cost_counts_context_lines_and_the_default_sample_size() -> None:
    e = estimate(
        [log(level=20, first_sighting=True, sample_bytes=None)], THOROUGH, PRICE, window_start_ms=T0
    )
    tokens_in = ceil((400 + 10 * 200 * 5) / 4)
    fixed = ceil(len(FIXED.encode()) / 4)
    assert e.cost_micro == cost_micro(Usage(tokens_in, 120, fixed, 0), PRICE)[0]


def test_without_a_cache_price_the_fixed_part_is_input() -> None:
    price = Price(Decimal("1"), Decimal("5"))
    e = estimate([log(sample_bytes=100)], BALANCED, price, window_start_ms=T0)
    tokens_in = ceil((400 + 3 * 100) / 4) + ceil(len(FIXED.encode()) / 4)
    assert e.cost_micro == cost_micro(Usage(tokens_in, 120), price)[0]


def test_nothing_sent_costs_nothing() -> None:
    assert estimate([], BALANCED, PRICE, window_start_ms=T0).cost_micro == 0


def test_no_price_no_cost() -> None:
    e = estimate([log()], BALANCED, None, window_start_ms=T0)
    assert (e.groups, e.requests, e.cost_micro) == (1, 1, None)


def settings(**triage: object) -> ModelSettings:
    return ModelSettings(triage=JobSettings.model_validate(triage))


def test_triage_price() -> None:
    assert triage_price(ModelSettings()) == (None, "no_provider")
    assert triage_price(settings(preset="ollama")) == (None, "no_provider")
    assert triage_price(settings(preset="openai")) == (None, "unpriced")
    anthropic = PRESETS["anthropic"]
    expected = anthropic.prices[anthropic.triage_model or ""]
    assert triage_price(settings(preset="anthropic")) == (expected, None)
    free, unknown = triage_price(settings(preset="ollama", model="local-model"))
    assert unknown is None and free is not None and free.input == 0 and free.output == 0


def test_triage_choice_is_what_the_gate_and_the_preview_read() -> None:
    assert triage_choice(ModelSettings()) == (None, None, None)
    assert triage_choice(settings(preset="ollama")) == (PRESETS["ollama"], None, None)
    anthropic = PRESETS["anthropic"]
    model = anthropic.triage_model or ""
    assert triage_choice(settings(preset="anthropic")) == (
        anthropic,
        model,
        anthropic.prices[model],
    )
    assert triage_choice(settings(preset="openai", model="custom-model")) == (
        PRESETS["openai"],
        "custom-model",
        None,
    )
