"""The measurement of the web app's reads: its self-test passes over the made-up hub."""

import pytest

import read_costs


async def test_the_self_test_passes_over_the_made_up_hub(
    capsys: pytest.CaptureFixture[str],
) -> None:
    await read_costs.self_test()
    reads = sum(len(paths) for paths in read_costs.PAGES.values())
    assert capsys.readouterr().out == (
        f"Self-test passed: {reads} reads on {len(read_costs.PAGES)} pages, remembered and fresh.\n"
    )
