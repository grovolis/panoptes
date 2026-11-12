from decimal import Decimal

from panoptes.model.base import Usage
from panoptes.model.presets import PRESETS, Price
from panoptes.model.spend import Gate, cost_micro, reservation_micro
from panoptes.store.model import ModelSettings, month_of

HAIKU = PRESETS["anthropic"].prices["claude-haiku-5-5"]
FREE = Price(Decimal(0), Decimal(0))
KEY = "synthetic-provider-key-0123456789abcdef"


def test_cost_from_tokens_and_price() -> None:
    assert cost_micro(Usage(1_000_000, 100_000), HAIKU) == (100_000 + 50_000, "price_table")


def test_cache_tokens_are_priced_separately() -> None:
    usage = Usage(0, 0, cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
    assert cost_micro(usage, HAIKU) == (10_000 + 125_000, "price_table")


def test_missing_cache_prices_fall_back_to_the_input_price() -> None:
    price = Price(Decimal(1), Decimal(2))
    usage = Usage(0, 0, cache_read_tokens=1_000, cache_write_tokens=1_000)
    assert cost_micro(usage, price) == (2_000, "price_table")


def test_a_fraction_of_a_micro_dollar_is_rounded_up() -> None:
    assert cost_micro(Usage(1, 0), HAIKU) == (1, "price_table")
    assert cost_micro(Usage(10, 0), HAIKU) == (1, "price_table")
    assert cost_micro(Usage(11, 0), HAIKU) == (2, "price_table")


def test_reported_cost_wins() -> None:
    usage = Usage(10, 10, reported_cost_usd=Decimal("0.5"))
    assert cost_micro(usage, HAIKU) == (500_000, "provider")
    assert cost_micro(usage, None) == (500_000, "provider")
    assert cost_micro(Usage(0, 0, reported_cost_usd=Decimal("0.0000001")), HAIKU) == (
        1,
        "provider",
    )


def test_local_is_free() -> None:
    assert cost_micro(Usage(5_000_000, 5_000_000), FREE) == (0, "free")
    assert reservation_micro(10_000, 1_000, FREE) == 0


def test_without_a_price_or_a_reported_cost_the_cost_is_unknown() -> None:
    assert cost_micro(Usage(1_000, 1_000), None) == (0, "unpriced")
    assert reservation_micro(10_000, 1_000, None) == 0


def test_reservation_takes_each_byte_as_a_token_at_the_dearer_input_price() -> None:
    # 1 000 bytes at the cache-write price (0.125) and 1 000 output tokens at 0.50.
    assert reservation_micro(1_000, 1_000, HAIKU) == 125 + 500
    cheap_writes = Price(Decimal(2), Decimal(3), Decimal("0.1"), Decimal(1))
    assert reservation_micro(1_000, 0, cheap_writes) == 2_000
    assert reservation_micro(1, 0, HAIKU) == 1


def test_month_is_the_utc_calendar_month() -> None:
    # 2026-11-30T23:59:59.999Z and the millisecond after it.
    assert month_of(1_796_083_199_999) == "2026-11"
    assert month_of(1_796_083_200_000) == "2026-12"


def test_the_gate_never_shows_its_key() -> None:
    gate = Gate(
        available=True,
        reason=None,
        preset=PRESETS["anthropic"],
        model="claude-haiku-5-5",
        key=KEY,
        price=HAIKU,
        job=None,
        settings=ModelSettings(),
    )
    assert KEY not in repr(gate)
    assert KEY not in str(gate)
    assert KEY not in f"{gate!r} {gate}"
    assert gate.key == KEY


def test_an_absurd_reported_cost_is_held_to_a_storable_figure() -> None:
    assert cost_micro(Usage(0, 0, reported_cost_usd=Decimal("1e300")), HAIKU) == (
        10**15,
        "provider",
    )
