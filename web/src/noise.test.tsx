import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { NoiseTable } from "./noise";
import { stubApi } from "./test-helpers";

function figures(overrides: Record<string, unknown> = {}) {
  return {
    source_id: 1,
    name: "nas",
    kind: "docker_local",
    raised: 12,
    alerted: 3,
    muted: 2,
    ignored: 1,
    pinned_down: 4,
    resolved_untouched: 1234,
    ...overrides,
  };
}

test("shows what each source raised and how it was settled", async () => {
  stubApi({
    "GET /api/diagnostics/noise": {
      body: {
        days: 30,
        sources: [
          figures(),
          figures({ source_id: 2, name: "<b>pi</b>", kind: "home_assistant" }),
        ],
      },
    },
  });
  render(<NoiseTable />);
  const table = await screen.findByRole("table", { name: "Noise" });
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent),
  ).toEqual([
    "Source",
    "Raised",
    "Alerted",
    "Muted",
    "Ignored",
    "Pinned down",
    "Resolved untouched",
  ]);
  const [nas, pi] = within(table).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(
    within(nas)
      .getAllByRole("cell")
      .map((c) => c.textContent),
  ).toEqual(["docker · nas", "12", "3", "2", "1", "4", "1,234"]);
  expect(within(pi).getByText("Home Assistant · <b>pi</b>")).toBeVisible();
});

test("asks for 30 days and again for the period chosen", async () => {
  const fetched = stubApi({
    "GET /api/diagnostics/noise?days=30": {
      body: { days: 30, sources: [figures()] },
    },
    "GET /api/diagnostics/noise?days=90": {
      body: { days: 90, sources: [figures({ raised: 80 })] },
    },
  });
  render(<NoiseTable />);
  const choice = await screen.findByRole("combobox", { name: "Period" });
  expect(choice).toHaveValue("30");
  expect(
    within(choice)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["7 days", "30 days", "90 days"]);
  await screen.findByText("12");

  fireEvent.change(choice, { target: { value: "90" } });
  await screen.findByText("80");
  expect(fetched.to("GET /api/diagnostics/noise?days=90")).toHaveLength(1);
});

test("says so when there is no source, and when the figures cannot be read", async () => {
  stubApi({
    "GET /api/diagnostics/noise?days=30": { body: { days: 30, sources: [] } },
    "GET /api/diagnostics/noise?days=7": {
      status: 500,
      body: { detail: "The hub could not read the figures." },
    },
  });
  render(<NoiseTable />);
  await screen.findByText("No source is watched yet.");
  fireEvent.change(screen.getByRole("combobox", { name: "Period" }), {
    target: { value: "7" },
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not read the figures.",
  );
  await waitFor(() => {
    expect(screen.queryByRole("table")).toBeNull();
  });
});
