import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { keep, kept } from "../kept";
import {
  deletedClassesIn,
  fill,
  held,
  pinClock,
  press,
  saveSentence,
  signedInRoutes,
  stubApi,
} from "../test-helpers";

function model(overrides: Record<string, unknown> = {}) {
  return {
    state: "on",
    reason: null,
    sentence: null,
    preset: "anthropic",
    model: "small-model",
    priced: true,
    last_error: null,
    ...overrides,
  };
}

function spend(overrides: Record<string, unknown> = {}) {
  return {
    cap_usd: null,
    token_cap: null,
    spent_usd: "0.004213",
    spent_known: true,
    tokens: 12345,
    month: "2026-11",
    state: "ok",
    gate: null,
    priced: true,
    model: model(),
    months: [],
    days: [],
    ...overrides,
  };
}

async function openSpending(
  body: unknown = spend(),
  extra: Parameters<typeof stubApi>[0] = {},
) {
  const fetched = stubApi(
    signedInRoutes({ "GET /api/settings/spend": { body }, ...extra }),
  );
  window.history.replaceState(null, "", "/settings/spending");
  render(<App />);
  await screen.findByText("Spent this month");
  return fetched;
}

test("shows the month's spend and state from the hub", async () => {
  await openSpending(
    spend({ cap_usd: "5.000000", token_cap: 15000, state: "warning" }),
  );
  expect(
    screen.getByRole("heading", {
      level: 2,
      name: "This month",
    }),
  ).toBeInTheDocument();
  expect(screen.getByText("$0.0042")).toBeInTheDocument();
  expect(screen.getByText("12,345")).toBeInTheDocument();
  expect(screen.getByText("Near a cap").parentElement).toHaveClass(
    "chip",
    "amber",
  );
  expect(screen.getByText("$0.0042 of $5.00")).toBeInTheDocument();
  expect(screen.getByText("12,345 of 15,000 tokens")).toBeInTheDocument();
});

test.each([
  ["ok", "Within the caps", "green"],
  ["capped", "Cap reached", "amber"],
] as const)("words the %s state", async (state, word, kind) => {
  await openSpending(spend({ cap_usd: "5", state }));
  expect(screen.getByText(word).parentElement).toHaveClass("chip", kind);
});

test("the month's spend against its cap is the page's heading", async () => {
  await openSpending(spend({ cap_usd: "10.000000", spent_usd: "2.310000" }));
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "$2.31 spent of $10.00 this month.",
    }),
  ).toBeInTheDocument();
  expect(document.title).toBe("Spending · Panoptes");
  const nav = screen.getByRole("navigation", { name: "Settings" });
  expect(within(nav).getByRole("link", { current: "page" })).toHaveTextContent(
    "Spending",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("with no cap the heading is the spend alone, and what is known when a cost is not", async () => {
  await openSpending(spend({ spent_usd: "2.310000" }));
  expect(
    screen.getByRole("heading", { level: 1, name: "$2.31 spent this month." }),
  ).toBeInTheDocument();
});

test("draws the month's cost by day, and says each day in words", async () => {
  await openSpending(
    spend({
      spent_usd: "0.470000",
      days: [
        {
          day: "2026-11-01",
          cost_usd: "0.120000",
          cost_known: true,
          tokens: 900,
        },
        {
          day: "2026-11-03",
          cost_usd: "0.350000",
          cost_known: false,
          tokens: 2100,
        },
      ],
    }),
  );
  const chart = screen.getByRole("img", {
    name: "Cost by day in November 2026: 1 Nov $0.12, 3 Nov cost unknown for some calls ($0.35 known)",
  });
  // A bar for each day that cost anything, in a month of thirty.
  const bars = [...chart.querySelectorAll("rect")];
  expect(bars).toHaveLength(2);
  // The dearest day stands the chart's full height, however small the sums.
  const heights = bars.map((bar) => Number(bar.getAttribute("height")));
  expect(heights[1]).toBe(64);
  expect(heights[0]).toBeCloseTo((64 * 12) / 35, 0);
  expect(
    [...chart.querySelectorAll("text")].map((tick) => tick.textContent),
  ).toEqual(["1 Nov", "30 Nov"]);
});

test("says so when no day of the month has cost anything", async () => {
  await openSpending(
    spend({
      spent_usd: "0.000000",
      days: [
        {
          day: "2026-11-02",
          cost_usd: "0.000000",
          cost_known: true,
          tokens: 50,
        },
      ],
    }),
  );
  expect(
    screen.getByText("No day of this month has cost anything yet."),
  ).toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
});

test("says where the month ends at this rate, against the cap", async () => {
  // Noon on the eleventh, in UTC: a third of the way through November.
  pinClock(Date.UTC(2026, 10, 11));
  await openSpending(spend({ spent_usd: "2.000000", cap_usd: "5.000000" }));
  expect(
    screen.getByText("At this rate November ends near $6.00, over the cap."),
  ).toBeInTheDocument();
});

test.each([
  [
    { spent_usd: "1.000000", cap_usd: "5.000000" },
    "At this rate November ends near $3.00, within the cap.",
  ],
  [{ spent_usd: "1.000000" }, "At this rate November ends near $3.00."],
  [
    { spent_usd: "1.000000", spent_known: false },
    "This month's spend and the caps.",
  ],
  [{ spent_usd: "0.000000" }, "This month's spend and the caps."],
] as const)("words the month's end for %o", async (overrides, sentence) => {
  pinClock(Date.UTC(2026, 10, 11));
  await openSpending(spend(overrides));
  expect(screen.getByText(sentence)).toBeInTheDocument();
});

test("says nothing of the month's end on its first day, or of another month", async () => {
  pinClock(Date.UTC(2026, 10, 1, 9));
  await openSpending(spend({ spent_usd: "1.000000" }));
  expect(screen.queryByText(/At this rate/)).not.toBeInTheDocument();
});

test("a spend that cannot be read is asked for again", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/settings/spend": [
        { status: 503, body: { detail: "The hub is busy." } },
        { body: spend() },
      ],
    }),
  );
  window.history.replaceState(null, "", "/settings/spending");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Spending" });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub is busy.",
  );
  press("Try again");
  await screen.findByText("Spent this month");
  expect(fetched.to("GET /api/settings/spend")).toHaveLength(2);
});

test("says when no cap is set", async () => {
  await openSpending();
  expect(screen.getByText("No cap set").parentElement?.className).toBe("chip");
  expect(screen.queryByText(/ of \$/)).not.toBeInTheDocument();
  expect(screen.getByLabelText("Monthly cap in dollars")).toHaveValue("");
  expect(screen.getByLabelText("Monthly cap in tokens")).toHaveValue("");
  expect(
    screen.getByText(
      "From 0.01 to 100000, in US dollars over the calendar month (UTC).",
    ),
  ).toBeInTheDocument();
  expect(screen.getByText("From 1000 to 10000000000.")).toBeInTheDocument();
  expect(
    screen.getByText(/A notice at 80 % and at the cap goes to the channels/),
  ).toHaveTextContent(
    "A notice at 80 % and at the cap goes to the channels that take system notices, in Notifications.",
  );
  expect(
    within(
      screen.getByText(/A notice at 80 % and at the cap goes to the channels/),
    ).getByRole("link", { name: "Notifications" }),
  ).toHaveAttribute("href", "/settings/notifications");
});

test("says a price or a token cap is needed", async () => {
  await openSpending(
    spend({
      priced: false,
      model: model({ preset: "openai", model: "openai-model", priced: false }),
    }),
  );
  expect(
    screen.getByText(
      "This model has no known price, so a cap in dollars needs its price (in Model providers) or a cap in tokens.",
    ),
  ).toBeInTheDocument();
});

test("does not say it when no model is set", async () => {
  await openSpending(
    spend({
      priced: false,
      model: model({
        state: "off",
        reason: "no_provider",
        sentence:
          "No model provider is set up, so Panoptes runs without the model.",
        preset: null,
        model: null,
        priced: false,
      }),
    }),
  );
  expect(screen.queryByText(/no known price/)).not.toBeInTheDocument();
});

test("saves the caps, empty as none, and reads the spend again", async () => {
  const fetched = await openSpending(spend(), {
    "PATCH /api/settings/model": { body: {} },
    "GET /api/settings/spend": [
      { body: spend() },
      { body: spend({ cap_usd: "5.000000", state: "warning" }) },
    ],
  });
  fill("Monthly cap in dollars", "5");
  press("Save");
  expect(await screen.findByText("Near a cap")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    monthly_cap_usd: "5",
  });
  expect(fetched.to("GET /api/settings/spend")).toHaveLength(2);
  expect(saveSentence()).toBe("Saved.");
});

test("sends a token cap as a number", async () => {
  const fetched = await openSpending(spend(), {
    "PATCH /api/settings/model": { body: {} },
  });
  fill("Monthly cap in tokens", "20000");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    monthly_token_cap: 20000,
  });
});

test("shows the hub's refusal beside the field", async () => {
  await openSpending(spend(), {
    "PATCH /api/settings/model": {
      status: 422,
      body: {
        detail: "Those settings are not valid.",
        fields: { monthly_cap_usd: "Must be an amount of dollars." },
      },
    },
  });
  fill("Monthly cap in dollars", "lots");
  press("Save");
  expect(
    await screen.findByText("Must be an amount of dollars."),
  ).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Those settings are not valid.",
  );
  // Nothing was saved, so the change is still the owner's to save.
  expect(saveSentence()).toBe("Changes are not saved yet");
});

test("shows the gate's reason", async () => {
  await openSpending(
    spend({
      cap_usd: "0.01",
      state: "capped",
      gate: "capped",
      model: model({
        state: "off",
        reason: "capped",
        sentence:
          "This month's cap is reached, so Panoptes runs without the model until the month ends or the cap is raised.",
      }),
    }),
  );
  expect(
    screen.getByText(/This month's cap is reached, so Panoptes runs/),
  ).toBeInTheDocument();
});

test("shows the caps without the zeros past the cents", async () => {
  await openSpending(spend({ cap_usd: "0.500000", token_cap: 15000 }));
  expect(screen.getByLabelText("Monthly cap in dollars")).toHaveValue("0.5");
});

test("shows a whole cap without its decimals", async () => {
  await openSpending(spend({ cap_usd: "5.000000" }));
  expect(screen.getByLabelText("Monthly cap in dollars")).toHaveValue("5");
});

test("keeps saying the caps are saved when the spend cannot be read again", async () => {
  await openSpending(spend(), {
    "PATCH /api/settings/model": { body: {} },
    "GET /api/settings/spend": [
      { body: spend() },
      { status: 503, body: { detail: "The hub is busy." } },
    ],
  });
  fill("Monthly cap in tokens", "20000");
  press("Save");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub is busy.",
  );
  expect(saveSentence()).toBe("Saved.");
});

test("the save bar says whether the caps have changed", async () => {
  await openSpending(spend(), {
    "PATCH /api/settings/model": { body: {} },
    "GET /api/settings/spend": [
      { body: spend() },
      { body: spend({ token_cap: 20000 }) },
    ],
  });
  expect(saveSentence()).toBe("");
  fill("Monthly cap in tokens", "20000");
  expect(saveSentence()).toBe("Changes are not saved yet");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  fill("Monthly cap in dollars", "5");
  expect(saveSentence()).toBe("Changes are not saved yet");
});

test("on a phone the month's bars are drawn at a phone's width", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: query === "(max-width: 560px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
  await openSpending(
    spend({
      days: [
        {
          day: "2026-11-02",
          month: "2026-11",
          cost_usd: "0.10",
          cost_known: true,
          tokens: 10,
        },
      ],
    }),
  );
  expect(screen.getByRole("img", { name: /^Cost by day/ })).toHaveAttribute(
    "viewBox",
    "0 0 300 86",
  );
});

test("Discard puts the caps back", async () => {
  await openSpending(spend({ cap_usd: "5.000000" }));
  fill("Monthly cap in dollars", "7");
  fill("Monthly cap in tokens", "20000");
  press("Discard");
  expect(screen.getByLabelText("Monthly cap in dollars")).toHaveValue("5");
  expect(screen.getByLabelText("Monthly cap in tokens")).toHaveValue("");
  expect(saveSentence()).toBe("");
});

test("the month's figures are chips in the month's panel, the caps a panel of their own", async () => {
  await openSpending(spend({ cap_usd: "5.000000" }));
  const month = screen.getByRole("region", { name: "This month" });
  expect(month).toHaveClass("panel");
  expect(within(month).getByText("Spent this month").parentElement).toHaveClass(
    "chip",
  );
  expect(screen.getByRole("region", { name: "Caps" })).toHaveClass("panel");
});

test("says when some of the month's calls have no known cost", async () => {
  await openSpending(
    spend({ spent_known: false, cap_usd: "5.000000", state: "ok" }),
  );
  expect(
    screen.getByText("cost unknown for some calls ($0.0042 known)"),
  ).toBeInTheDocument();
  expect(screen.getByText("$0.0042 known of $5.00")).toBeInTheDocument();
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "At least $0.0042 spent of $5.00 this month.",
    }),
  ).toBeInTheDocument();
});

test("lists the earlier months the hub kept, newest first", async () => {
  await openSpending(
    spend({
      months: [
        {
          month: "2026-10",
          cost_usd: "1.250000",
          cost_known: true,
          tokens: 900,
        },
        {
          month: "2026-01",
          cost_usd: "0.003000",
          cost_known: false,
          tokens: 220,
        },
      ],
    }),
  );
  const table = screen.getByRole("table", { name: "Earlier months" });
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.map((row) => row.textContent)).toEqual([
    "October 2026$1.25",
    "January 2026cost unknown for some calls ($0.0030 known)",
  ]);
});

test("shows no earlier months when there are none", async () => {
  await openSpending();
  expect(screen.queryByText("Earlier months")).not.toBeInTheDocument();
});

test("draws the spend this session last read while it reads again", async () => {
  keep("/api/settings/spend", spend());
  // The page's own read never answers, so what it shows was kept.
  await openSpending(spend(), { "GET /api/settings/spend": { hang: true } });
  expect(screen.getByText("Spent this month")).toBeInTheDocument();
});

test("a cap nobody touched follows the hub's fresh answer, and one being edited is left", async () => {
  keep("/api/settings/spend", spend({ cap_usd: "5.000000" }));
  const late = held({
    body: spend({ cap_usd: "8.000000", token_cap: 30000 }),
  });
  await openSpending(spend(), { "GET /api/settings/spend": late.reply });
  fill("Monthly cap in tokens", "20000");
  late.release();
  await waitFor(() => {
    expect(screen.getByLabelText("Monthly cap in dollars")).toHaveValue("8");
  });
  expect(screen.getByLabelText("Monthly cap in tokens")).toHaveValue("20000");
  press("Discard");
  expect(screen.getByLabelText("Monthly cap in tokens")).toHaveValue("30000");
});

test("a saved cap lets go of the model's settings, which hold it too", async () => {
  await openSpending(spend(), { "PATCH /api/settings/model": { body: {} } });
  keep("/api/settings/model", { monthly_token_cap: null });
  fill("Monthly cap in tokens", "20000");
  press("Save");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(kept("/api/settings/model")).toBeUndefined();
});

test("a cap emptied is sent as none, and the other is not sent", async () => {
  const fetched = await openSpending(
    spend({ cap_usd: "5.000000", token_cap: 30000 }),
    { "PATCH /api/settings/model": { body: {} } },
  );
  fill("Monthly cap in dollars", "");
  press("Save");
  await waitFor(() => {
    expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
      monthly_cap_usd: null,
    });
  });
});

test("a cap saved on an earlier visit is not undone by one saved after it, though the page could not be read again", async () => {
  const first = held({ body: {} });
  const fetched = await openSpending(spend(), {
    "PATCH /api/settings/model": [first.reply, { body: {} }],
    "GET /api/settings/spend": [
      { body: spend() },
      { body: spend() },
      { status: 500, body: { detail: "The hub is busy." } },
    ],
  });
  fill("Monthly cap in dollars", "5");
  press("Save");
  cleanup();
  render(<App />);
  await screen.findByText("Spent this month");
  fill("Monthly cap in tokens", "20000");
  press("Save");
  first.release();
  await waitFor(() => {
    expect(
      fetched.to("PATCH /api/settings/model").map((call) => call.body),
    ).toEqual([{ monthly_cap_usd: "5" }, { monthly_token_cap: 20000 }]);
  });
});

test("a cap the hub is found to have by its turn is not sent again", async () => {
  const first = held({ body: {} });
  const fetched = await openSpending(spend(), {
    "PATCH /api/settings/model": first.reply,
    "GET /api/settings/spend": [
      { body: spend() },
      { body: spend() },
      { body: spend({ token_cap: 20000 }) },
    ],
  });
  fill("Monthly cap in tokens", "20000");
  press("Save");
  cleanup();
  render(<App />);
  await screen.findByText("Spent this month");
  fill("Monthly cap in tokens", "20000");
  press("Save");
  first.release();
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/model")).toHaveLength(1);
});

function pass(ms: number) {
  return act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test("a cap the hub never answered can be put back while what it has is not known", async () => {
  const fetched = await openSpending(spend({ cap_usd: "5.000000" }), {
    "GET /api/settings/spend": [
      { body: spend({ cap_usd: "5.000000", token_cap: 2000 }) },
      { hang: true },
      { body: spend({ cap_usd: "5.000000", token_cap: 2000 }) },
    ],
    "PATCH /api/settings/model": [{ hang: true }, { body: {} }],
  });
  vi.useFakeTimers();
  fill("Monthly cap in dollars", "50");
  press("Save");
  await pass(60_001);
  fill("Monthly cap in dollars", "5");
  press("Save");
  await pass(1);
  // Not the other cap, which was never in doubt.
  expect(
    fetched.to("PATCH /api/settings/model").map((call) => call.body),
  ).toEqual([{ monthly_cap_usd: "50" }, { monthly_cap_usd: "5" }]);
  expect(saveSentence()).toBe("Saved.");
});
