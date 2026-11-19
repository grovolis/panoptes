import { render, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import {
  fill,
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
  await screen.findByRole("heading", { level: 1, name: "Spending" });
  await screen.findByText("Spent this month");
  return fetched;
}

test("shows the month's spend and state from the hub", async () => {
  await openSpending(
    spend({ cap_usd: "5.000000", token_cap: 15000, state: "warning" }),
  );
  expect(screen.getByText("November 2026")).toBeInTheDocument();
  expect(screen.getByText("$0.0042")).toBeInTheDocument();
  expect(screen.getByText("12,345")).toBeInTheDocument();
  expect(screen.getByText("Near a cap")).toHaveClass("state", "new");
  expect(screen.getByText("$0.0042 of $5.00")).toBeInTheDocument();
  expect(screen.getByText("12,345 of 15,000 tokens")).toBeInTheDocument();
});

test.each([
  ["ok", "Within the caps", "quiet"],
  ["capped", "Cap reached", "new"],
] as const)("words the %s state", async (state, word, mark) => {
  await openSpending(spend({ cap_usd: "5", state }));
  expect(screen.getByText(word)).toHaveClass("state", mark);
});

test("says when no cap is set", async () => {
  await openSpending();
  expect(screen.getByText("No cap set")).toHaveClass("state", "quiet");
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
  press("Save changes");
  expect(await screen.findByText("Near a cap")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    monthly_cap_usd: "5",
    monthly_token_cap: null,
  });
  expect(fetched.to("GET /api/settings/spend")).toHaveLength(2);
  expect(saveSentence()).toBe("Saved.");
});

test("sends a token cap as a number", async () => {
  const fetched = await openSpending(spend(), {
    "PATCH /api/settings/model": { body: {} },
  });
  fill("Monthly cap in tokens", "20000");
  press("Save changes");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  expect(fetched.to("PATCH /api/settings/model")[0]?.body).toEqual({
    monthly_cap_usd: null,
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
  press("Save changes");
  expect(
    await screen.findByText("Must be an amount of dollars."),
  ).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Those settings are not valid.",
  );
  // Nothing was saved, so the change is still the owner's to save.
  expect(saveSentence()).toBe("You have unsaved changes.");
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
  press("Save changes");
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
  expect(saveSentence()).toBe("Nothing has changed yet.");
  fill("Monthly cap in tokens", "20000");
  expect(saveSentence()).toBe("You have unsaved changes.");
  press("Save changes");
  await waitFor(() => {
    expect(saveSentence()).toBe("Saved.");
  });
  fill("Monthly cap in dollars", "5");
  expect(saveSentence()).toBe("You have unsaved changes.");
});

test("says when some of the month's calls have no known cost", async () => {
  await openSpending(
    spend({ spent_known: false, cap_usd: "5.000000", state: "ok" }),
  );
  expect(
    screen.getByText("cost unknown for some calls ($0.0042 known)"),
  ).toBeInTheDocument();
  expect(screen.getByText("$0.0042 known of $5.00")).toBeInTheDocument();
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
