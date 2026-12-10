from typing import Any

import pytest

from panoptes.model.base import ModelRequest, Turn, conversation


def request(*turns: Turn, **changes: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "model": "synthetic-model",
        "fixed": "Fixed words.",
        "data": "The data.",
        "schema": {"type": "object"},
        "max_tokens": 100,
        "timeout_s": 1.0,
        "turns": turns,
    }
    values.update(changes)
    return ModelRequest(**values)


def test_a_request_has_no_turns_by_default() -> None:
    plain = ModelRequest(model="m", fixed="f", data="d", schema={}, max_tokens=1, timeout_s=1.0)
    assert plain.turns == ()
    assert conversation(plain) == [("user", ["d"])]


def test_the_conversation_alternates_and_owner_turns_in_a_row_share_a_message() -> None:
    sent = request(
        Turn("owner", "one"), Turn("model", "two"), Turn("owner", "three"), Turn("owner", "four")
    )
    assert conversation(sent) == [
        ("user", ["The data.", "one"]),
        ("assistant", ["two"]),
        ("user", ["three", "four"]),
    ]


def test_a_conversation_ends_with_the_owner() -> None:
    # A reply begun for the model is a prefill, which structured output does not take.
    with pytest.raises(ValueError, match="owner"):
        request(Turn("owner", "one"), Turn("model", "two"))


def test_a_turn_has_words() -> None:
    with pytest.raises(ValueError, match="empty"):
        request(Turn("owner", ""))


def test_the_size_counts_every_part_sent() -> None:
    plain = request()
    asked = request(Turn("owner", "héllo"))
    assert plain.size_bytes == len(b"Fixed words.") + len(b"The data.") + len(b'{"type": "object"}')
    assert asked.size_bytes == plain.size_bytes + len("héllo".encode())
