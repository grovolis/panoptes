"""The measurement `docs/mcp.md` reports: its self-test passes over the made-up hub, and fails when
the figures would not be worth documenting."""

from pathlib import Path

import pytest

import mcp_costs
from mcp_costs import SESSION, Measured, Message


async def test_the_self_test_passes_over_the_made_up_hub(
    capsys: pytest.CaptureFixture[str],
) -> None:
    await mcp_costs.self_test()
    assert capsys.readouterr().out == (
        f"Self-test passed: {len(SESSION)} messages, the same twice, within budget.\n"
    )


async def test_the_session_is_measured_message_by_message(tmp_path: Path) -> None:
    measured = await mcp_costs.measure(tmp_path)
    assert tuple(message.label for message in measured.session) == SESSION
    assert all(message.sent > 0 and message.received > 0 for message in measured.session)
    assert [m.label for m in measured.handshakes["legacy"]] == [
        "initialize",
        "notifications/initialized",
    ]
    assert measured.handshakes["legacy"][-1].received == 0
    assert list(measured.tool_lists) == ["read", "read+logs", "read+act", "read+logs+act"]
    sizes = [message.received for message in measured.tool_lists.values()]
    assert sizes[0] < sizes[1] < sizes[3] and sizes[2] < sizes[3]
    tools = [label.removeprefix("tools/call ") for label in SESSION if "tools/call" in label]
    assert [name for name, _ in measured.summaries] == tools
    assert all(0 < size < 300 for _, size in measured.summaries)
    # A message carries its result and more: the envelope, and the result's JSON once again.
    calls = [m for m in measured.session if m.label.startswith("tools/call ")]
    for message, (name, counted, _) in zip(calls, measured.budgets[4:], strict=True):
        assert message.label == f"tools/call {name}" and message.received >= counted
    lists = list(measured.tool_lists.values())
    assert all(
        m.received >= size for m, (_, size, _) in zip(lists, measured.budgets[:4], strict=True)
    )
    # The figures docs/mcp.md reports; a change to them is a change to that page.
    assert mcp_costs.total(measured.session) == {"sent": 4025, "received": 36886, "both": 40911}
    report = mcp_costs.report(measured)
    total = mcp_costs.total(measured.session)
    assert f"| **Session** | **{total['sent']:,}** | **{total['received']:,}** |" in report


async def test_a_result_over_its_budget_fails_the_self_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_costs, "PROMPT_BYTES", 10)
    with pytest.raises(SystemExit, match=r"what-needs-attention came to \d+ bytes, over its 10"):
        await mcp_costs.self_test()


async def test_figures_that_differ_between_runs_fail_the_self_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = iter([7, 8])

    async def measure(_: Path) -> Measured:
        received = next(runs)
        return Measured(session=[Message(label, 1, received) for label in SESSION])

    monkeypatch.setattr(mcp_costs, "measure", measure)
    with pytest.raises(SystemExit, match="two runs gave different figures"):
        await mcp_costs.self_test()


async def test_a_session_other_than_the_fixed_one_fails_the_self_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def measure(_: Path) -> Measured:
        return Measured(session=[Message("tools/list", 1, 1)])

    monkeypatch.setattr(mcp_costs, "measure", measure)
    with pytest.raises(SystemExit, match="not the fixed session"):
        await mcp_costs.self_test()
