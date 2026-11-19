import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { clock } from "../format";
import {
  deletedClassesIn,
  press,
  signedInRoutes,
  stubApi,
  type Reply,
} from "../test-helpers";

type Body = Record<string, unknown>;

const DAY = 86_400_000;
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

function open(routes: Parameters<typeof stubApi>[0]) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
      ...routes,
    }),
  );
  window.history.replaceState(null, "", "/learning");
  render(<App />);
  return fetched;
}

test("shows each source's learning and the patterns by count", async () => {
  open({ "GET /api/learning": review() });
  expect(
    await screen.findByRole("heading", { level: 1, name: "Learning" }),
  ).toBeInTheDocument();
  const sources = await screen.findByRole("table", { name: "Sources" });
  const [nas, pi] = within(sources).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(nas).getByText("Learning")).toHaveClass("state", "quiet");
  expect(within(nas).getByText(`until ${clock(UNTIL)}`)).toBeVisible();
  expect(
    within(nas).getByRole("button", { name: "End learning now for nas" }),
  ).toBeVisible();
  expect(within(pi).getByText("Finished")).toHaveClass("state", "done");
  expect(within(pi).queryByRole("button")).toBeNull();

  const patterns = screen.getByRole("table", {
    name: "Patterns seen while learning",
  });
  const rows = within(patterns).getAllByRole("row").slice(1);
  expect(rows).toHaveLength(2);
  expect(
    within(rows[0] as HTMLElement).getByRole("link", {
      name: "WARN cache miss",
    }),
  ).toHaveAttribute("href", "/issues/42");
  expect(within(rows[0] as HTMLElement).getByText("120")).toBeVisible();
  expect(within(rows[0] as HTMLElement).getByText("Warning")).toBeVisible();
  expect(screen.getByText("2 of 7")).toBeInTheDocument();
  expect(document.querySelector("i")).toBeNull();
  expect(sources).toHaveClass("stack-sm");
  expect(patterns).toHaveClass("stack-sm");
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
    expect(screen.getByRole("status")).toHaveTextContent(
      "nas has stopped learning.",
    );
  });
  expect(fetched.to("POST /api/learning/1/end")).toHaveLength(1);
  expect(
    fetched.to("POST /api/learning/1/end")[0]?.headers.get("X-CSRF-Token"),
  ).toBe("token-session");
  const sources = screen.getByRole("table", { name: "Sources" });
  expect(within(sources).queryByText("Learning")).toBeNull();
  expect(
    screen.queryByRole("button", { name: "End learning now for nas" }),
  ).toBeNull();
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
    expect(screen.getByRole("status")).toHaveTextContent(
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
  expect(screen.getByRole("status")).toHaveTextContent(
    "WARN cache miss is ignored on app from now on.",
  );
  expect(screen.queryByText("Reading what was learned")).toBeNull();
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

test("with nothing learned the review says so", async () => {
  open({
    "GET /api/learning": review({ sources: [], patterns: [], total: 0 }),
  });
  expect(
    await screen.findByText("No patterns were seen while learning."),
  ).toBeInTheDocument();
  expect(screen.getByText("No sources yet.")).toBeInTheDocument();
});

test("learning shows what triaging the rest would cost", async () => {
  open({ "GET /api/learning": review() });
  expect(
    await screen.findByText(
      "Triaging the rest would cost about $0.03 in 2 requests.",
    ),
  ).toBeInTheDocument();
});

test("learning writes a negligible cost as under, without about", async () => {
  open({
    "GET /api/learning": review({
      triage_estimate: {
        groups: 7,
        requests: 2,
        cost_usd: "0.000040",
        cost_unknown: null,
      },
    }),
  });
  expect(
    await screen.findByText(
      "Triaging the rest would cost under $0.0001 in 2 requests.",
    ),
  ).toBeInTheDocument();
});

test("learning says why the cost is unknown", async () => {
  open({
    "GET /api/learning": review({
      triage_estimate: {
        groups: 7,
        requests: 2,
        cost_usd: null,
        cost_unknown: "unpriced",
      },
    }),
  });
  expect(
    await screen.findByText(
      "Triaging the rest: cost unknown, the model has no known price.",
    ),
  ).toBeInTheDocument();
});

test("learning says triage costs nothing with a local model", async () => {
  open({
    "GET /api/learning": review({
      triage_estimate: {
        groups: 7,
        requests: 2,
        cost_usd: "0.000000",
        cost_unknown: null,
      },
    }),
  });
  expect(
    await screen.findByText(
      "Triaging the rest costs nothing with a local model.",
    ),
  ).toBeInTheDocument();
});

test("learning says nothing of cost when nothing is left to triage", async () => {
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
  await screen.findByRole("table", { name: "Sources" });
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

test("shows what each source raised in a panel after the sources", async () => {
  open({
    "GET /api/learning": review(),
    "GET /api/diagnostics/noise": {
      body: {
        days: 30,
        sources: [
          {
            source_id: 1,
            name: "nas",
            kind: "docker_local",
            raised: 9,
            alerted: 1,
            muted: 0,
            ignored: 2,
            pinned_down: 0,
            resolved_untouched: 4,
          },
        ],
      },
    },
  });
  const noise = await screen.findByRole("region", { name: "Noise" });
  const cells = await within(noise).findAllByRole("cell");
  expect(cells.map((c) => c.textContent)).toEqual([
    "docker · nas",
    "9",
    "1",
    "0",
    "2",
    "0",
    "4",
  ]);
  const titles = screen
    .getAllByRole("region")
    .map((r) => r.querySelector("h2")?.textContent);
  expect(titles.indexOf("Noise")).toBe(titles.indexOf("Sources") + 1);
});

test("the page explains what learning does, before the sources", async () => {
  open({ "GET /api/learning": review() });
  const panel = await screen.findByRole("region", {
    name: "What learning does",
  });
  expect(panel).toHaveTextContent("While a source learns");
  expect(panel).toHaveTextContent(
    "Panoptes records every problem a learning source's logs show and lists it on the Issues page, but keeps it off the Overview, does not send it to the model and never alerts on it. Health checks, such as Home Assistant's repairs and offline devices, and crashes, restart loops and running out of memory are reported straight away.",
  );
  expect(panel).toHaveTextContent("When learning ends");
  expect(panel).toHaveTextContent(
    "Problems still open from learning are assessed by the model a few at a time and never alert on their own: they were there before Panoptes was watching. One that gets worse or comes back after learning ends is a real change, and alerts as usual. New problems are assessed as they appear.",
  );
  const sources = await screen.findByRole("region", { name: "Sources" });
  expect(
    panel.compareDocumentPosition(sources) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

test("the explanation shows while the review is still loading", async () => {
  open({ "GET /api/learning": { hang: true } });
  expect(
    await screen.findByRole("region", { name: "What learning does" }),
  ).toBeInTheDocument();
});
