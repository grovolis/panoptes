import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { clock } from "../format";
import { deletedClassesIn, press, type Reply } from "../test-helpers";
import { DAY, openAt, summary } from "./test-kit";

type Body = Record<string, unknown>;

const UNTIL = Date.now() + 3 * DAY;

function entry(overrides: Body = {}): Body {
  return {
    id: 1,
    name: "nas",
    learning: true,
    until_ms: UNTIL,
    started_ms: UNTIL - 7 * DAY,
    ...overrides,
  };
}

function pattern(overrides: Body = {}): Body {
  return {
    issue_id: 42,
    title: "WARN cache miss",
    count: 120,
    level: 30,
    first_seen_ms: Date.now() - DAY,
    last_seen_ms: Date.now() - 60_000,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    ...overrides,
  };
}

function review(overrides: Body = {}): Reply {
  return {
    body: {
      sources: [entry(), entry({ id: 2, name: "pi", learning: false })],
      patterns: [
        pattern(),
        pattern({ issue_id: 43, title: "ERROR <i>retry</i>", count: 3 }),
      ],
      total: 7,
      triage_estimate: {
        groups: 7,
        requests: 2,
        cost_usd: "0.031000",
        cost_unknown: null,
      },
      ...overrides,
    },
  };
}

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning/learning", routes);
}

function result(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".tu-result");
  if (found === null) throw new Error("No result line");
  return found;
}

async function tableIn(name: string): Promise<HTMLElement> {
  return within(await screen.findByRole("region", { name })).findByRole(
    "table",
  );
}

test("shows each host's learning and the patterns by count", async () => {
  open({
    "GET /api/tuning": summary({ learning: 1 }),
    "GET /api/learning": review(),
  });
  const sources = await tableIn("Hosts");
  const [nas, pi] = within(sources).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(nas).getByText("Learning")).toHaveClass("state", "s-ongoing");
  expect(nas).toHaveTextContent(`until ${clock(UNTIL)}`);
  expect(nas).toHaveTextContent(`started ${clock(UNTIL - 7 * DAY)}`);
  expect(
    within(nas).getByRole("button", { name: "End learning now for nas" }),
  ).toBeVisible();
  expect(within(pi).getByText("Finished")).toHaveClass("state", "s-ok");
  expect(pi).toHaveTextContent(`ended ${clock(UNTIL)}`);
  expect(within(pi).queryByRole("button")).toBeNull();

  const patterns = await tableIn("Patterns seen while learning");
  const rows = within(patterns).getAllByRole("row").slice(1);
  expect(rows).toHaveLength(2);
  expect(
    within(rows[0] as HTMLElement).getByRole("link", {
      name: "WARN cache miss",
    }),
  ).toHaveAttribute("href", "/issues/42");
  expect(rows[0]).toHaveTextContent("app on nas");
  expect(within(rows[0] as HTMLElement).getByText("120")).toBeVisible();
  expect(within(rows[0] as HTMLElement).getByText("Warning")).toBeVisible();
  expect(screen.getByText("2 of 7")).toBeInTheDocument();
  // A title from the logs is text.
  expect(patterns.querySelector("i")).toBeNull();
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Learning\s*1$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(deletedClassesIn()).toEqual([]);
});

test("end learning asks to confirm and then posts", async () => {
  const fetched = open({
    "GET /api/learning": [
      review(),
      review({
        sources: [entry({ learning: false, until_ms: Date.now() })],
      }),
    ],
    "POST /api/learning/1/end": {
      body: entry({ learning: false, until_ms: Date.now() }),
    },
  });
  const end = await screen.findByRole("button", {
    name: "End learning now for nas",
  });
  end.focus();
  fireEvent.click(end);
  const heading = screen.getByRole("heading", {
    name: "End learning for nas now?",
  });
  expect(heading).toHaveFocus();
  expect(
    screen.getByText(
      "The patterns learned so far become issues that need your attention. Ignore the noisy ones first.",
    ),
  ).toBeVisible();
  expect(fetched.to("POST /api/learning/1/end")).toHaveLength(0);
  press("Cancel");
  expect(end).toHaveFocus();
  expect(fetched.to("POST /api/learning/1/end")).toHaveLength(0);

  fireEvent.click(end);
  press("End learning");
  await waitFor(() => {
    expect(result()).toHaveTextContent("nas has stopped learning.");
  });
  expect(result()).toHaveAttribute("role", "status");
  expect(fetched.to("POST /api/learning/1/end")).toHaveLength(1);
  expect(
    fetched.to("POST /api/learning/1/end")[0]?.headers.get("X-CSRF-Token"),
  ).toBe("token-session");
  const sources = await tableIn("Hosts");
  expect(within(sources).queryByText("Learning")).toBeNull();
  expect(
    screen.queryByRole("button", { name: "End learning now for nas" }),
  ).toBeNull();
  // The button has gone with the learning, so the focus rests on the name.
  expect(within(sources).getByText("nas")).toHaveFocus();
});

test("ignore from the learning review removes the row", async () => {
  const fetched = open({
    "GET /api/learning": review({ total: 2 }),
    "POST /api/issues/42/ignore": { body: { id: 42 } },
  });
  const button = await screen.findByRole("button", {
    name: "Ignore WARN cache miss",
  });
  fireEvent.click(button);
  await waitFor(() => {
    expect(result()).toHaveTextContent(
      "WARN cache miss is ignored on app from now on.",
    );
  });
  expect(fetched.to("POST /api/issues/42/ignore")).toHaveLength(1);
  expect(screen.queryByRole("link", { name: "WARN cache miss" })).toBeNull();
  expect(screen.getByText("1 of 1")).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Ignore ERROR <i>retry</i>" }),
  ).toHaveFocus();
  // Every pattern learned was shown, so there is nothing to refill the list with.
  expect(fetched.to("GET /api/learning")).toHaveLength(1);
});

test("an ignore with more patterns than shown refills the list", async () => {
  const fetched = open({
    "GET /api/learning": [
      review(),
      review({
        patterns: [
          pattern({ issue_id: 43, title: "ERROR <i>retry</i>", count: 3 }),
          pattern({ issue_id: 44, title: "WARN slow disk", count: 2 }),
        ],
        total: 6,
      }),
    ],
    "POST /api/issues/42/ignore": { body: { id: 42 } },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Ignore WARN cache miss" }),
  );
  expect(
    await screen.findByRole("button", { name: "Ignore WARN slow disk" }),
  ).toBeInTheDocument();
  expect(screen.getByText("2 of 6")).toBeInTheDocument();
  expect(fetched.to("GET /api/learning")).toHaveLength(2);
  // Read again quietly: the page and what it said stay.
  expect(result()).toHaveTextContent(
    "WARN cache miss is ignored on app from now on.",
  );
  expect(screen.queryByText("Reading what was learned.")).toBeNull();
});

test("an ignore the hub refuses keeps the row and says why", async () => {
  open({
    "GET /api/learning": review(),
    "POST /api/issues/42/ignore": {
      status: 409,
      body: {
        detail: "Only a log pattern can be ignored. Mute this issue instead.",
      },
    },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Ignore WARN cache miss" }),
  );
  expect(
    await screen.findByText(
      "Only a log pattern can be ignored. Mute this issue instead.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "WARN cache miss" })).toBeVisible();
});

test("a pattern of a host as a whole is listed without Ignore", async () => {
  open({
    "GET /api/learning": review({
      patterns: [pattern({ stream: null, title: "Host restarted" })],
      total: 1,
    }),
  });
  const patterns = await tableIn("Patterns seen while learning");
  const row = within(patterns).getAllByRole("row")[1] as HTMLElement;
  expect(row).toHaveTextContent("nas");
  expect(within(row).queryByRole("button")).toBeNull();
});

test("with nothing learned the review says so", async () => {
  open({
    "GET /api/learning": review({ sources: [], patterns: [], total: 0 }),
  });
  expect(
    await screen.findByText("No patterns were seen while learning."),
  ).toBeInTheDocument();
  expect(screen.getByText("No hosts yet.")).toBeInTheDocument();
});

test.each([
  ["0.031000", null, "Triaging the rest would cost about $0.03 in 2 requests."],
  // A negligible cost is written as under, without about.
  [
    "0.000040",
    null,
    "Triaging the rest would cost under $0.0001 in 2 requests.",
  ],
  [
    null,
    "unpriced",
    "Triaging the rest: cost unknown, the model has no known price.",
  ],
  // With the model off there is nothing to ask.
  [
    null,
    "no_provider",
    "Triaging the rest: cost unknown, no model provider is set up.",
  ],
  ["0.000000", null, "Triaging the rest costs nothing with a local model."],
])(
  "says what triaging the rest would cost (%s, %s)",
  async (cost, why, said) => {
    open({
      "GET /api/learning": review({
        triage_estimate: {
          groups: 7,
          requests: 2,
          cost_usd: cost,
          cost_unknown: why,
        },
      }),
    });
    expect(await screen.findByText(said)).toBeInTheDocument();
  },
);

test("says nothing of cost when nothing is left to triage", async () => {
  open({
    "GET /api/learning": review({
      triage_estimate: {
        groups: 0,
        requests: 0,
        cost_usd: null,
        cost_unknown: "no_provider",
      },
    }),
  });
  await tableIn("Hosts");
  expect(screen.queryByText(/Triaging the rest/)).not.toBeInTheDocument();
});

test("a pattern's title shows its varying parts as chips", async () => {
  open({
    "GET /api/learning": review({
      patterns: [pattern({ title: "WARN cache miss for <key> after <n> ms" })],
    }),
  });
  const link = await screen.findByRole("link", {
    name: "WARN cache miss for key after n ms",
  });
  expect(
    Array.from(link.querySelectorAll(".tok")).map((c) => c.textContent),
  ).toEqual(["key", "n"]);
});

test("shows what each host raised, for 7, 30 or 90 days", async () => {
  const figures = (raised: number) => ({
    body: {
      days: 30,
      sources: [
        {
          source_id: 1,
          name: "nas",
          kind: "docker_local",
          raised,
          alerted: 1,
          muted: 0,
          ignored: 2,
          pinned_down: 0,
          resolved_untouched: 4,
        },
      ],
    },
  });
  const fetched = open({
    "GET /api/learning": review(),
    "GET /api/diagnostics/noise?days=30": figures(9),
    "GET /api/diagnostics/noise?days=90": figures(31),
  });
  const noise = await screen.findByRole("region", { name: "Noise" });
  expect(
    within(noise).getByRole("heading", { level: 2, name: "Noise" }),
  ).toBeVisible();
  expect(noise).toHaveTextContent(
    "Issues first seen in the period, and what became of them. Resolved untouched means resolved with no action from you.",
  );
  const table = await within(noise).findByRole("table");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual([
    "Host",
    "Raised",
    "Alerted",
    "Muted",
    "Ignored",
    "Pinned down",
    "Resolved untouched",
  ]);
  const row = within(table).getAllByRole("row")[1] as HTMLElement;
  expect(within(row).getByRole("rowheader")).toHaveTextContent("nas");
  expect(
    within(row)
      .getAllByRole("cell")
      .map((c) => c.textContent),
  ).toEqual(["9", "1", "0", "2", "0", "4"]);

  const period = within(noise).getByRole("group", { name: "Period" });
  expect(
    within(period)
      .getAllByRole("button")
      .map((b) => [b.textContent, b.getAttribute("aria-pressed")]),
  ).toEqual([
    ["7 days", "false"],
    ["30 days", "true"],
    ["90 days", "false"],
  ]);
  fireEvent.click(within(period).getByRole("button", { name: "90 days" }));
  expect(await within(noise).findByText("31")).toBeVisible();
  expect(fetched.to("GET /api/diagnostics/noise?days=90")).toHaveLength(1);
});

test("figures that cannot be read say so and can be tried again", async () => {
  const fetched = open({
    "GET /api/learning": review(),
    "GET /api/diagnostics/noise": {
      status: 500,
      body: { detail: "The hub could not read the figures." },
    },
  });
  const noise = await screen.findByRole("region", { name: "Noise" });
  expect(await within(noise).findByRole("alert")).toHaveTextContent(
    "The hub could not read the figures.",
  );
  const before = fetched.to("GET /api/diagnostics/noise").length;
  fireEvent.click(within(noise).getByRole("button", { name: "Try again" }));
  await waitFor(() => {
    expect(fetched.to("GET /api/diagnostics/noise").length).toBe(before + 1);
  });
});

test("explains what learning does, after the hosts and what they learned", async () => {
  open({ "GET /api/learning": review() });
  const panel = await screen.findByRole("region", {
    name: "What learning does",
  });
  expect(panel).toHaveTextContent("While a host learns");
  expect(panel).toHaveTextContent(
    "Panoptes records every problem a learning host's logs show and lists it on the Issues page, but keeps it off Today, does not send it to the model and never alerts on it. Health checks, such as Home Assistant's repairs and offline devices, and crashes, restart loops and running out of memory are reported straight away.",
  );
  expect(panel).toHaveTextContent("When learning ends");
  expect(panel).toHaveTextContent(
    "Problems still open from learning are assessed by the model a few at a time and never alert on their own: they were there before Panoptes was watching. One that gets worse or comes back after learning ends is a real change, and alerts as usual. New problems are assessed as they appear.",
  );
  const order = [
    "Hosts",
    "Patterns seen while learning",
    "What learning does",
    "Noise",
  ];
  await screen.findByRole("region", { name: "Hosts" });
  const found = screen
    .getAllByRole("region")
    .map((region) => region.getAttribute("aria-label") ?? "")
    .filter((name) => order.includes(name));
  expect(found).toEqual(order);
});

test("the explanation shows while the review is still loading, and when it cannot be read", async () => {
  open({
    "GET /api/learning": [
      { status: 500, body: { detail: "The hub could not read the review." } },
      review(),
    ],
  });
  expect(
    await screen.findByRole("region", { name: "What learning does" }),
  ).toBeInTheDocument();
  expect(
    await screen.findByText("The hub could not read the review."),
  ).toBeVisible();
  press("Try again");
  expect(await tableIn("Hosts")).toBeVisible();
});
