import { fireEvent, render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import type { RunTiming } from "../run";
import { RunContext } from "../tab";
import { useLive } from "./read";

function Ticks() {
  return <output>{useLive()}</output>;
}

function at(lastMs: number | null): RunTiming {
  return { lastMs, nextMs: null, intervalS: 300 };
}

function page(run: RunTiming | undefined) {
  return (
    <RunContext.Provider value={run}>
      <Ticks />
    </RunContext.Provider>
  );
}

test("counts each of the hub's reads after the first one known, and the window coming back", () => {
  const { rerender } = render(page(undefined));
  const ticks = screen.getByRole("status");
  expect(ticks).toHaveTextContent("0");
  // Learning when the hub last read is no new read.
  rerender(page(at(1_000)));
  expect(ticks).toHaveTextContent("0");
  rerender(page(at(1_000)));
  expect(ticks).toHaveTextContent("0");
  rerender(page(at(301_000)));
  expect(ticks).toHaveTextContent("1");
  fireEvent.focus(window);
  expect(ticks).toHaveTextContent("2");
});
