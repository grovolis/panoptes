import json
import re
from collections.abc import Iterator
from typing import Any, ClassVar, Literal

import pytest
from mcp.types import TextContent
from pydantic import Field
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.auth.grants import Privacy, Scope
from panoptes.crypto import SecretBox
from panoptes.db.schema import placeholders
from panoptes.mcp.aliases import Aliases
from panoptes.mcp.models import Echo, Item, Own, Refusal, Result, Untrusted
from panoptes.mcp.present import (
    ERROR_BYTES,
    KEY_BYTES,
    OverBudget,
    Presentation,
    as_result,
    cut,
    effective_privacy,
    present,
    present_error,
    refusal,
    strip_controls,
)
from panoptes.pipeline.redact import REDACTED, Redactor
from panoptes.store.grants import Grant

K = bytes(range(32))
SENTINEL = "zq-sentinel-7f3a"
# Control and bidirectional-override characters a log can carry to a client's screen.
HOSTILE = "\x1b\u202e\u2066\x00\x7f\x85\u2028\u200f"
SECRET = "password=hunter2-synthetic"  # noqa: S105  (made up for the tests)
SOURCE = "atlas"


class LineText(Untrusted):
    title: str
    lines: list[str] = Field(default_factory=list)
    detail: dict[str, str] = Field(default_factory=dict)
    note: str | None = None


class Line(Item):
    id: int
    untrusted: LineText


class Lines(Result):
    cut_at: ClassVar[str | None] = "rows"
    host: Own
    rows: list[Line]
    omitted: int = 0

    def summary(self) -> str:
        first = self.rows[0].untrusted.title if self.rows else ""
        return f"{len(self.rows)} lines on {self.host}, {self.omitted} left out. First: {first}"


class Detail(Result):
    id: int
    untrusted: LineText

    def summary(self) -> str:
        return f"Issue {self.id}: {self.untrusted.title}"


def grant(grant_id: int = 1, privacy: Privacy = "standard") -> Grant:
    return Grant(
        id=grant_id,
        kind="token",
        client_id=None,
        name="Laptop agent",
        scopes=frozenset({Scope.READ}),
        privacy=privacy,
        audience="lan",
        created_ms=0,
        last_used_ms=None,
        last_address=None,
        expires_ms=1,
        idle_expires_ms=None,
        revoked_ms=None,
    )


def context(
    *,
    hub: Privacy = "standard",
    mine: Privacy = "standard",
    grant_id: int = 1,
    budget: int = 8 * 1024,
    names: tuple[str, ...] = (SOURCE,),
) -> Presentation:
    return Presentation(
        grant=grant(grant_id, mine),
        hub_privacy=hub,
        redactor=Redactor(),
        aliases=Aliases(SecretBox(K), grant_id),
        known_names=names,
        budget=budget,
    )


def size(structured: dict[str, Any], summary: str) -> int:
    def encoded(value: Any) -> int:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

    return encoded(structured) + encoded(summary)


def strings(value: Any) -> Iterator[str]:
    """Every string in a structured result, keys included."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, str):
        yield value


def outside_untrusted(value: Any) -> Iterator[str]:
    """Every string in a structured result, keys included, that is not inside `untrusted`."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            if key != "untrusted":
                yield from outside_untrusted(item)
    elif isinstance(value, list):
        for item in value:
            yield from outside_untrusted(item)
    elif isinstance(value, str):
        yield value


def hostile_lines(count: int = 2, line: str = "") -> Lines:
    text = f"{SENTINEL}{HOSTILE} {SECRET} on {SOURCE} and nas.example.org {line}"
    return Lines(
        host="hub",
        rows=[
            Line(
                id=index,
                untrusted=LineText(
                    origin="log",
                    title=text,
                    lines=[text, f"{SOURCE.upper()} at 192.0.2.10"],
                    detail={text: text},
                ),
            )
            for index in range(count)
        ],
    )


def test_text_outside_panoptes_stays_inside_untrusted_with_nothing_hostile_left() -> None:
    structured, summary = present(hostile_lines(), context())
    assert not any(SENTINEL in text for text in outside_untrusted(structured))
    dumped = json.dumps(structured, ensure_ascii=False)
    assert SENTINEL in dumped
    for char in HOSTILE:
        assert not any(char in text for text in strings(structured))
        assert char not in summary
    assert "hunter2" not in dumped
    assert REDACTED in structured["rows"][0]["untrusted"]["title"]
    key = next(iter(structured["rows"][0]["untrusted"]["detail"]))
    assert SENTINEL in key and "hunter2" not in key
    assert structured["rows"][0]["untrusted"]["origin"] == "log"


def test_a_summary_never_quotes_text_from_outside() -> None:
    _, summary = present(hostile_lines(), context())
    assert summary == "2 lines on hub, 0 left out. First: "
    _, single = present(Detail(id=4, untrusted=LineText(title=SENTINEL)), context())
    assert single == "Issue 4: "


def test_own_words_are_stripped_of_controls_too() -> None:
    structured, summary = present(Lines(host=f"hub{HOSTILE}", rows=[]), context())
    assert structured["host"] == "hub"
    assert summary == "0 lines on hub, 0 left out. First: "


def test_standard_leaves_names_and_addresses_alone() -> None:
    structured, _ = present(hostile_lines(1), context())
    text = structured["rows"][0]["untrusted"]["title"]
    assert SOURCE in text and "nas.example.org" in text


@pytest.mark.parametrize(("hub", "mine"), [("strict", "standard"), ("standard", "strict")])
def test_either_level_strict_hides_known_names_and_addresses(hub: Privacy, mine: Privacy) -> None:
    ctx = context(hub=hub, mine=mine)
    structured, summary = present(hostile_lines(), ctx)
    dumped = json.dumps(structured, ensure_ascii=False).lower()
    for value in (SOURCE, "nas.example.org", "192.0.2.10"):
        assert value not in dumped
        assert value not in summary.lower()
    assert ctx.aliases.alias("host", SOURCE) in dumped
    assert ctx.aliases.alias("host", "nas.example.org") in dumped
    assert SENTINEL in dumped


def test_strict_hides_names_in_errors() -> None:
    ctx = context(hub="strict")
    structured, summary = present_error("not_found", "There is no such issue.", ctx, SOURCE)
    assert SOURCE not in json.dumps(structured)
    assert structured["untrusted"]["text"] == ctx.aliases.alias("host", SOURCE)
    assert summary == "There is no such issue."


@pytest.mark.parametrize(
    ("hub", "mine", "effective"),
    [
        ("standard", "standard", "standard"),
        ("strict", "standard", "strict"),
        ("standard", "strict", "strict"),
        ("strict", "strict", "strict"),
    ],
)
def test_the_effective_level_is_the_stricter(hub: Privacy, mine: Privacy, effective: str) -> None:
    assert effective_privacy(hub, mine) == effective
    assert context(hub=hub, mine=mine).privacy == effective


def test_two_grants_see_different_aliases_for_one_value() -> None:
    one, _ = present(hostile_lines(1), context(hub="strict", grant_id=1))
    other, _ = present(hostile_lines(1), context(hub="strict", grant_id=2))
    assert one["rows"][0]["untrusted"]["title"] != other["rows"][0]["untrusted"]["title"]


async def test_strict_writes_nothing_and_never_shows_the_hubs_own_placeholders(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        # As a triage request under Strict would have left it.
        await conn.execute(
            insert(placeholders).values(kind="host", value=SOURCE, number=1, last_used_ms=0)
        )
        before = (await conn.execute(select(func.count()).select_from(placeholders))).scalar()
    structured, summary = present(hostile_lines(25), context(hub="strict"))
    async with engine.begin() as conn:
        after = (await conn.execute(select(func.count()).select_from(placeholders))).scalar()
        rows = (await conn.execute(select(placeholders.c.value))).scalars().all()
    assert before == after == 1
    assert rows == [SOURCE]
    assert not re.search(r"host-1(?![0-9a-f])", json.dumps(structured) + summary)


def test_a_list_over_budget_is_cut_at_whole_items_and_says_how_many() -> None:
    budget = 2 * 1024
    structured, summary = present(hostile_lines(25, "x" * 200), context(budget=budget))
    assert size(structured, summary) <= budget
    kept = len(structured["rows"])
    assert 0 < kept < 25
    assert structured["omitted"] == 25 - kept
    assert [row["id"] for row in structured["rows"]] == list(range(kept))
    assert not any(row.get("truncated") for row in structured["rows"])
    assert summary.startswith(f"{kept} lines on hub, {25 - kept} left out.")


def test_an_item_alone_over_budget_is_returned_truncated() -> None:
    budget = 16 * 1024
    structured, summary = present(hostile_lines(3, "y" * 16 * 1024), context(budget=budget))
    assert size(structured, summary) <= budget
    assert len(structured["rows"]) == 1
    assert structured["rows"][0]["truncated"] is True
    assert structured["omitted"] == 2
    assert SENTINEL in structured["rows"][0]["untrusted"]["title"]


def test_many_long_lines_stay_within_budget() -> None:
    budget = 16 * 1024
    model = hostile_lines(200, '\u00e9\n"' * 5_000)
    structured, summary = present(model, context(budget=budget, hub="strict"))
    assert size(structured, summary) <= budget


def test_a_single_result_over_budget_is_truncated_and_says_so() -> None:
    model = Detail(id=1, untrusted=LineText(title="z" * 10_000, lines=["w" * 10_000]))
    structured, summary = present(model, context(budget=1024))
    assert size(structured, summary) <= 1024
    assert structured["truncated"] is True
    assert structured["untrusted"]["title"].endswith("\u2026")


def test_nothing_is_cut_within_budget_and_the_flags_are_left_out() -> None:
    structured, _ = present(hostile_lines(2), context())
    assert len(structured["rows"]) == 2
    assert "truncated" not in structured
    assert all("truncated" not in row for row in structured["rows"])


def test_a_result_that_cannot_fit_in_its_own_words_is_refused() -> None:
    with pytest.raises(OverBudget):
        present(Lines(host="h" * 2048, rows=[]), context(budget=512))


def test_cut_keeps_whole_items_in_order() -> None:
    items = [{"id": index, "text": "x" * 90} for index in range(10)]
    kept, omitted = cut(items, 350)
    assert kept == items[:3]
    assert omitted == 7
    assert cut(items, 10_000) == (items, 0)
    assert cut(items, 10) == ([], 10)


def test_an_error_is_bounded_and_keeps_what_was_echoed_inside_untrusted() -> None:
    echoed = f"{SENTINEL}{HOSTILE}" + "e" * 20_000
    structured, summary = present_error("stale", f"Changed since{HOSTILE}.", context(), echoed)
    assert size(structured, summary) <= ERROR_BYTES
    assert structured["code"] == "stale"
    assert structured["detail"] == "Changed since."
    assert summary == "Changed since."
    assert not any(SENTINEL in text for text in outside_untrusted(structured))
    assert structured["untrusted"]["text"].startswith(SENTINEL)
    assert structured["untrusted"]["origin"] == "assistant"
    assert structured["truncated"] is True


def test_a_refusal_in_own_words_is_a_bounded_error_result() -> None:
    result = refusal("scope", f"Not allowed{HOSTILE}.")
    assert result.is_error
    assert result.structured_content == {"code": "scope", "detail": "Not allowed."}
    assert result.content == [TextContent(type="text", text="Not allowed.")]


def test_as_result_carries_both_parts() -> None:
    result = as_result({"id": 1}, "One.")
    assert not result.is_error
    assert result.structured_content == {"id": 1}
    assert result.content == [TextContent(type="text", text="One.")]


def test_strip_controls_keeps_text_lines_and_tabs() -> None:
    # An escape loses its ESC, which is what a terminal acts on; what follows it is only text.
    text = f"a\x1b[31m{HOSTILE}\tb\nc\r\u061c\ud800\u2029d"
    assert strip_controls(text) == "a[31m\tb\ncd"


def test_the_refusal_and_echo_models_are_the_error_shape() -> None:
    model = Refusal(code="busy", detail="Busy.", untrusted=Echo(origin="assistant", text="x"))
    assert model.summary() == "Busy."


class Counts(Result):
    by_level: dict[Literal["alert", "warning"], int]

    def summary(self) -> str:
        return f"{sum(self.by_level.values())} open."


class Uncounted(Result):
    cut_at: ClassVar[str | None] = "rows"
    rows: list[Line]

    def summary(self) -> str:
        return ""


def test_keys_that_read_alike_once_redacted_are_both_kept() -> None:
    model = Detail(
        id=1, untrusted=LineText(title="t", detail={"password=a1": "x", "password=b2": "y"})
    )
    structured, _ = present(model, context())
    assert list(structured["untrusted"]["detail"].values()) == ["x", "y"]
    assert len(set(structured["untrusted"]["detail"])) == 2
    assert not any("a1" in key or "b2" in key for key in structured["untrusted"]["detail"])


def test_a_long_key_is_cut_before_any_budget() -> None:
    model = Detail(id=1, untrusted=LineText(title="t", detail={"k" * 1_000: "v"}))
    structured, _ = present(model, context())
    (key,) = structured["untrusted"]["detail"]
    assert len(key.encode()) <= KEY_BYTES and key.endswith("\u2026")


def test_a_summary_may_count_a_mapping_of_its_own() -> None:
    structured, summary = present(Counts(by_level={"alert": 2, "warning": 3}), context())
    assert structured == {"by_level": {"alert": 2, "warning": 3}}
    assert summary == "5 open."


def test_a_list_that_cannot_say_how_many_it_cut_is_refused() -> None:
    with pytest.raises(TypeError):
        present(Uncounted(rows=[]), context())


def test_a_refusal_over_the_error_budget_is_refused() -> None:
    with pytest.raises(OverBudget):
        refusal("busy", "x" * ERROR_BYTES)
