import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import type { ModelStatus } from "../model-status";
import { bandPath, Funnel, halfThickness } from "./funnel";

const OFF: ModelStatus = {
  state: "off",
  reason: "no_provider",
  sentence: "No model provider is set up, so issues are judged by rules.",
  preset: null,
  model: null,
  priced: false,
  last_error: null,
};

const ON: ModelStatus = { ...OFF, state: "on", reason: null, sentence: null };

function pipeline(overrides: Record<string, unknown> = {}) {
  return {
    events_read: 48210,
    candidates: 312,
    patterns: 41,
    known_or_ignored: 32,
    new_issues: 3,
    runs: 12,
    triaged: 9,
    model_cost_usd: "0.004213",
    model_cost_known: true,
    digest_items: 6,
    alerts: 2,
    ...overrides,
  };
}

test("half thickness is 1 for nothing and 36 for the largest, never NaN", () => {
  expect(halfThickness(0, 0)).toBe(1);
  expect(halfThickness(48210, 48210)).toBe(36);
  expect(halfThickness(0, 48210)).toBe(1);
  for (const [v, largest] of [
    [0, 0],
    [5, 0],
    [-1, 10],
    [1, 1],
  ] as const) {
    expect(Number.isNaN(halfThickness(v, largest))).toBe(false);
  }
});

test("the band's path holds no NaN for six zeros or for a real day", () => {
  for (const values of [
    [0, 0, 0, 0, 0, 0],
    [48210, 312, 41, 9, 6, 2],
  ]) {
    const path = bandPath(values);
    expect(path).not.toContain("NaN");
    expect(path.startsWith("M0,")).toBe(true);
    expect(path.endsWith("Z")).toBe(true);
  }
  // Six zeros draw a hairline: 1 above and 1 below the middle.
  expect(bandPath([0, 0, 0, 0, 0, 0])).toContain("M0,39 ");
  expect(bandPath([0, 0, 0, 0, 0, 0])).toContain("V41 ");
});

test("the six stages read in order, whole, with the cost beside the model's", () => {
  render(<Funnel pipeline={pipeline({ events_read: 12345678 })} model={ON} />);
  const stages = Array.from(document.querySelectorAll(".stage")).map((s) => [
    s.querySelector(".v")?.textContent,
    s.querySelector(".l")?.textContent,
  ]);
  expect(stages).toEqual([
    ["12,345,678", "Log lines read"],
    ["312", "Warnings or errors"],
    ["41", "Distinct patterns"],
    ["9 $0.0042", "Sent to the model"],
    ["6", "For the digest"],
    ["2", "Alerts sent"],
  ]);
});

test("with the model on, the last three stages are lit and the caption says nothing left", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const lit = Array.from(document.querySelectorAll(".stage")).map((s) =>
    s.classList.contains("lit"),
  );
  expect(lit).toEqual([false, false, false, true, true, true]);
  expect(document.querySelector(".band-lit")).not.toBeNull();
  expect(
    screen.getByText("Filtered on the hub. Nothing in grey left your network."),
  ).toBeInTheDocument();
  expect(
    screen.getByText("32 patterns were already known or ignored."),
  ).toBeInTheDocument();
});

test("without the model and nothing sent, nothing is lit and the caption says why", () => {
  render(<Funnel pipeline={pipeline({ triaged: 0 })} model={OFF} />);
  expect(document.querySelectorAll(".stage.lit")).toHaveLength(0);
  expect(document.querySelector(".band-lit")).toBeNull();
  expect(screen.queryByText(/Nothing in grey/)).toBeNull();
  expect(screen.getByText(/No model provider is set up/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Model providers" })).toHaveAttribute(
    "href",
    "/settings/model",
  );
});

test("the model's stages stay lit once it has sent today, even when off now", () => {
  render(<Funnel pipeline={pipeline({ triaged: 2 })} model={OFF} />);
  expect(document.querySelectorAll(".stage.lit")).toHaveLength(3);
});

test("the list states all six figures once, and the band is hidden", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const items = within(screen.getByRole("list")).getAllByRole("listitem");
  expect(
    items.map((item) => item.querySelector(".v")?.firstChild?.textContent),
  ).toEqual(["48,210", "312", "41", "9", "6", "2"]);
  expect(screen.queryByRole("img")).toBeNull();
  const band = document.querySelector(".funnel svg");
  expect(band).toHaveAttribute("aria-hidden", "true");
  expect(band).not.toHaveAttribute("aria-label");
  expect(band).not.toHaveAttribute("role");
});
