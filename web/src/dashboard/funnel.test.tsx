import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import type { ModelStatus } from "../model-status";
import { Funnel } from "./funnel";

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

function width(stage: Element): number {
  const fill = stage.querySelector<HTMLElement>(".track i");
  return Number.parseFloat(fill?.style.width ?? "NaN");
}

function expected(value: number, largest: number): number {
  return Math.max(1.5, (Math.log10(value + 1) / Math.log10(largest + 1)) * 100);
}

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

test("a line sits between the patterns and the model, and the stages after it are out", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const items = Array.from(document.querySelectorAll(".stages > li"));
  expect(items.map((item) => item.className)).toEqual([
    "stage",
    "stage",
    "stage",
    "boundary",
    "stage out",
    "stage out",
    "stage out",
  ]);
  const line = items[3] as HTMLElement;
  expect(line).toHaveTextContent("Below this line, sent off your network");
  expect(items[2]).toHaveTextContent("Distinct patterns");
  expect(items[4]).toHaveTextContent("Sent to the model");
});

test("each bar is drawn on a log scale of the largest, never under 1.5 per cent", () => {
  const values = [48210, 312, 41, 9, 6, 2];
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const stages = Array.from(document.querySelectorAll(".stage"));
  stages.forEach((stage, index) => {
    expect(width(stage)).toBeCloseTo(expected(values[index] ?? 0, 48210), 1);
  });
  expect(width(stages[0] as Element)).toBeCloseTo(100, 1);
});

test("a day of nothing draws every bar at the floor, with no NaN", () => {
  render(
    <Funnel
      pipeline={pipeline({
        events_read: 0,
        candidates: 0,
        patterns: 0,
        triaged: 0,
        digest_items: 0,
        alerts: 0,
      })}
      model={OFF}
    />,
  );
  for (const stage of document.querySelectorAll(".stage")) {
    expect(width(stage)).toBe(1.5);
  }
  expect(document.body.innerHTML).not.toContain("NaN");
});

test("the bars fill in order, 70 ms apart, counting the line as a place", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const delays = Array.from(
    document.querySelectorAll<HTMLElement>(".track i"),
  ).map((fill) => fill.style.animationDelay);
  expect(delays).toEqual(["0ms", "70ms", "140ms", "280ms", "350ms", "420ms"]);
});

test("the caption says what stayed on the hub while the model is used", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  expect(
    screen.getByText(
      "Filtered on the hub. Nothing above the line left your network.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "32 patterns repeated an issue already recorded or matched an ignore rule.",
    ),
  ).toBeInTheDocument();
});

test("one repeated pattern is said in the singular", () => {
  render(<Funnel pipeline={pipeline({ known_or_ignored: 1 })} model={ON} />);
  expect(
    screen.getByText(
      "1 pattern repeated an issue already recorded or matched an ignore rule.",
    ),
  ).toBeInTheDocument();
});

test("without the model and nothing sent, the caption says why", () => {
  render(<Funnel pipeline={pipeline({ triaged: 0 })} model={OFF} />);
  expect(screen.queryByText(/Nothing above the line/)).toBeNull();
  expect(screen.getByText(/No model provider is set up/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Model providers" })).toHaveAttribute(
    "href",
    "/settings/model",
  );
});

test("the list states all six figures once, and no band is drawn", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const items = within(screen.getByRole("list")).getAllByRole("listitem");
  expect(
    items
      .filter((item) => item.classList.contains("stage"))
      .map((item) => item.querySelector(".v")?.firstChild?.textContent),
  ).toEqual(["48,210", "312", "41", "9", "6", "2"]);
  expect(document.querySelector(".funnel svg")).toBeNull();
  // The bars say nothing the figures do not.
  for (const track of document.querySelectorAll(".track")) {
    expect(track).toHaveAttribute("aria-hidden", "true");
  }
});

test("the list has six items, the line between them being no item of its own", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const items = within(screen.getByRole("list")).getAllByRole("listitem");
  expect(items).toHaveLength(6);
  expect(screen.getByRole("list")).toHaveTextContent(
    "Below this line, sent off your network",
  );
});

test("the funnel is a region named for what it counts, headed Today", () => {
  render(<Funnel pipeline={pipeline()} model={ON} />);
  const region = screen.getByRole("region", {
    name: "Since midnight, from log lines to alerts",
  });
  expect(
    within(region).getByRole("heading", { level: 2, name: "Today" }),
  ).toBeInTheDocument();
});

test("a later read moves the bars without drawing them again", () => {
  const { rerender } = render(<Funnel pipeline={pipeline()} model={ON} />);
  const before = Array.from(document.querySelectorAll(".track i"));
  rerender(<Funnel pipeline={pipeline({ candidates: 400 })} model={ON} />);
  const after = Array.from(document.querySelectorAll(".track i"));
  // The same elements, so the fill animation, which runs when one is added,
  // is not started again by every read.
  expect(after).toHaveLength(6);
  after.forEach((fill, index) => {
    expect(fill).toBe(before[index]);
  });
  expect(Number.parseFloat((after[1] as HTMLElement).style.width)).toBeCloseTo(
    expected(400, 48210),
    1,
  );
});
