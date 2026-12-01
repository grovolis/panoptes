import pytest

from panoptes.triage.response import tidy
from panoptes.triage.templates import hard_rule_summary

HARD_RULE_KEYS = ["obs:restart_loop", "obs:oom_killed", "obs:unhealthy", "obs:unreachable"]


def test_hard_rule_templates_cover_every_hard_rule_key() -> None:
    summaries = set()
    for key in HARD_RULE_KEYS:
        summary, cause, next_step = hard_rule_summary(key, "A title", "A detail.")
        assert summary and cause and next_step
        summaries.add(summary)
    assert len(summaries) == len(HARD_RULE_KEYS)


def test_a_host_out_of_reach_is_worded_as_a_host() -> None:
    summary, _, _ = hard_rule_summary("obs:unreachable", "A title", "A detail.")
    assert summary == "The host cannot be reached."


def test_the_hard_rule_keys_are_the_ones_the_pipeline_raises() -> None:
    from panoptes.store.needs import UNREACHABLE_KEY

    assert UNREACHABLE_KEY in HARD_RULE_KEYS


@pytest.mark.parametrize("key", [*HARD_RULE_KEYS, "obs:exited", "obs:something-new", "x"])
def test_each_template_fits_the_limits_a_verdict_keeps(key: str) -> None:
    parts = hard_rule_summary(key, "T" * 500, "D" * 2_000)
    for part, limit in zip(parts, (200, 400, 400), strict=True):
        assert part == tidy(part, limit)
        assert len(part) <= limit


def test_the_detail_is_in_the_cause() -> None:
    _, cause, _ = hard_rule_summary("obs:restart_loop", "Title", "It restarted 6 times.")
    assert "It restarted 6 times." in cause


def test_the_fallback_uses_the_title_and_detail() -> None:
    summary, cause, next_step = hard_rule_summary("obs:exited", "The container stopped", "Code 2.")
    assert summary == "The container stopped"
    assert "Code 2." in cause
    assert next_step


def test_a_template_never_tells_the_owner_that_panoptes_acted() -> None:
    for key in HARD_RULE_KEYS:
        text = " ".join(hard_rule_summary(key, "t", "d")).lower()
        assert "restarted it" not in text
        assert "panoptes will" not in text
