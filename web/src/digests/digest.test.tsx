import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { clock, dateOf } from "../format";
import {
  deletedClassesIn,
  signedInRoutes,
  stubApi,
  winning,
} from "../test-helpers";

const DAY = 86_400_000;
const END = new Date(2026, 10, 12, 8, 0).getTime();
const HOSTILE = "<img src=x onerror=alert(1)> **now** @everyone";

type Body = Record<string, unknown>;

function item(overrides: Body = {}): Body {
  return {
    issue_id: 4,
    title: "Database refused the connection",
    source: "nas",
    stream: "web",
    category: "new",
    kind: "log",
    severity: "alert",
    count: 3,
    summary: "The web server cannot reach its database.",
    flapping: false,
    already_there: false,
    ...overrides,
  };
}

function digest(overrides: Body = {}): Body {
  return {
    id: 7,
    period_start_ms: END - DAY,
    period_end_ms: END,
    created_ms: END + 10_000,
    kind: "summary",
    delivered: "sent",
    reason_sentence: null,
    summary: {
      broke: "The web server lost its database.",
      still_broken: "The backup job still fails.",
      can_wait: "A certificate expires next month.",
    },
    items: [item()],
    counts: { nas: { web: { new: 1 }, "": { open: 2 } } },
    muted: 0,
    ignored: 0,
    learning: 0,
    older: null,
    newer: null,
    ...overrides,
  };
}

function open(body: Body | { status: number; body: Body }) {
  const reply = "status" in body ? body : { body };
  const fetched = stubApi(signedInRoutes({ "GET /api/digests/7": reply }));
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  return fetched;
}

test("shows the three paragraphs under their headings", async () => {
  open(digest());
  await screen.findByRole("heading", {
    level: 1,
    name: `Digest for ${dateOf(END)}`,
  });
  expect(document.title).toBe(`Digest for ${dateOf(END)} · Panoptes`);
  const main = screen.getByRole("main");
  expect(
    within(main).getByRole("link", { name: "All digests" }),
  ).toHaveAttribute("href", "/digests");
  expect(
    within(main).getByRole("link", { name: "Back to Today" }),
  ).toHaveAttribute("href", "/");
  expect(
    screen.getByRole("link", { name: "Today", current: "page" }),
  ).toBeInTheDocument();
  const summary = screen.getByRole("region", { name: "Summary" });
  const headings = within(summary)
    .getAllByRole("heading", { level: 2 })
    .map((h) => h.textContent);
  expect(headings).toEqual(["What broke", "Still broken", "Can wait"]);
  expect(summary).toHaveTextContent("The web server lost its database.");
  expect(summary).toHaveTextContent("The backup job still fails.");
  expect(summary).toHaveTextContent("A certificate expires next month.");
  expect(screen.queryByText(/Written without the model/)).toBeNull();
});

test("digest renders model text as text", async () => {
  open(
    digest({
      summary: { broke: HOSTILE, still_broken: "", can_wait: "" },
      items: [item({ title: HOSTILE, summary: HOSTILE })],
      counts: { [HOSTILE]: { [HOSTILE]: { new: 1 } } },
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const summary = screen.getByRole("region", { name: "Summary" });
  expect(summary).toHaveTextContent(HOSTILE);
  expect(document.querySelector("img")).toBeNull();
  expect(document.body.innerHTML).not.toContain("<img");
  // A paragraph with nothing in it says so instead of leaving a heading bare.
  expect(summary).toHaveTextContent("Nothing to say.");
});

test("list digest shows the reason", async () => {
  open(
    digest({
      kind: "list",
      summary: null,
      reason_sentence:
        "No key is stored for the digest's provider, so it was made as a list.",
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const reason = screen.getByRole("region", {
    name: "Written without the model",
  });
  expect(reason).toHaveTextContent(
    "No key is stored for the digest's provider, so it was made as a list.",
  );
  expect(screen.queryByRole("region", { name: "Summary" })).toBeNull();
  expect(screen.getByText("List")).toBeInTheDocument();
});

test("says how often a log item was seen, and how often an observation began and how long it held", async () => {
  const older = item({ issue_id: 8, title: "Older digest item" });
  delete older.kind;
  const observation = (issue_id: number, title: string, more: object) =>
    item({ issue_id, title, kind: "observation", ...more });
  open(
    digest({
      items: [
        item(),
        // Stored before an observation's episodes were.
        observation(9, "Container keeps restarting", { count: 0 }),
        older,
        observation(10, "A device is offline", {
          count: 9,
          longest_ms: 40 * 60_000,
          held_ms: 130 * 60_000,
        }),
        observation(11, "The host cannot be reached", {
          count: 0,
          longest_ms: 5 * 3_600_000,
          held_ms: 5 * 3_600_000,
        }),
        observation(12, "The container ran out of memory", {
          count: 2,
          longest_ms: 0,
          held_ms: 0,
        }),
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const rows = screen
    .getByRole("region", { name: "New" })
    .querySelectorAll("li");
  expect(rows).toHaveLength(6);
  expect(rows[0]).toHaveTextContent("Seen 3 times");
  expect(rows[1]).toHaveTextContent("Container keeps restarting");
  expect(rows[1]).not.toHaveTextContent("Seen");
  expect(rows[2]).toHaveTextContent("Seen 3 times");
  expect(rows[3]).toHaveTextContent(
    "Began 9 times, the longest 40 min, 2 h in all",
  );
  expect(rows[4]).toHaveTextContent("Held 5 h");
  expect(rows[5]).toHaveTextContent("Happened 2 times");
});

test("says how many issues, hosts and streams a problem's line holds", async () => {
  open(
    digest({
      items: [
        item({
          topic: "Camera stream dropped",
          issues: 13,
          hosts: 2,
          streams: 3,
          issue_ids: [4, 5, 6],
        }),
        item({ issue_id: 9, title: "Disk is full", issues: 1, hosts: 1 }),
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const rows = screen
    .getByRole("region", { name: "New" })
    .querySelectorAll("li");
  expect(rows[0]).toHaveTextContent("13 issues on 2 hosts, 3 streams");
  expect(rows[0]).not.toHaveTextContent("web on nas");
  expect(rows[1]).toHaveTextContent("web on nas");
  expect(rows[1]).not.toHaveTextContent("issues");
});

test("groups the items by category, each linking to its issue", async () => {
  open(
    digest({
      items: [
        item(),
        item({
          issue_id: 5,
          title: "Backup failed",
          category: "open",
          stream: null,
          flapping: true,
          already_there: true,
          severity: "digest",
          summary: "",
        }),
        // A digest stored while hosts still had a learning period says it so.
        item({
          issue_id: 6,
          title: "Disk was full",
          category: "fixed",
          already_there: undefined,
          known_since_learning: true,
        }),
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const news = screen.getByRole("region", { name: "New" });
  expect(
    within(news).getByRole("link", {
      name: "Database refused the connection",
    }),
  ).toHaveAttribute("href", "/issues/4");
  expect(news).toHaveTextContent("web on nas");
  expect(news).toHaveTextContent("Seen 3 times");
  expect(news).toHaveTextContent("The web server cannot reach its database.");
  const open_ = screen.getByRole("region", { name: "Still open" });
  expect(
    within(open_).getByRole("link", { name: "Backup failed" }),
  ).toHaveAttribute("href", "/issues/5");
  expect(open_).toHaveTextContent("nas");
  expect(open_).toHaveTextContent("Keeps coming back");
  expect(open_).toHaveTextContent("There when Panoptes started");
  const fixed = screen.getByRole("region", { name: "Fixed" });
  expect(fixed).toHaveTextContent("Disk was full");
  expect(fixed).toHaveTextContent("There when Panoptes started");
  expect(screen.queryByRole("region", { name: "Worse" })).toBeNull();
});

test("each item leads with its state as a mark and a word", async () => {
  open(
    digest({
      items: [
        item(),
        item({ issue_id: 5, title: "Slow", category: "worse" }),
        item({
          issue_id: 6,
          title: "Backup failed",
          category: "open",
          severity: "digest",
        }),
        item({ issue_id: 7, title: "Disk was full", category: "fixed" }),
      ],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const stateIn = (region: string) =>
    screen.getByRole("region", { name: region }).querySelector("li > .state");
  expect(stateIn("New")).toHaveClass("s-needs");
  expect(stateIn("New")).toHaveTextContent("New");
  expect(stateIn("New")?.querySelector(".mark")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(stateIn("Worse")).toHaveClass("s-needs");
  // It waited for the digest, so it never asked for the owner.
  expect(stateIn("Still open")).toHaveClass("s-ongoing");
  expect(stateIn("Still open")).toHaveTextContent("Still open");
  expect(stateIn("Fixed")).toHaveClass("s-resolved");
  expect(deletedClassesIn()).toEqual([]);
});

test("each category says how many it lists, outside its name", async () => {
  open(
    digest({
      items: [item(), item({ issue_id: 5, title: "Slow" })],
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const news = screen.getByRole("region", { name: "New" });
  expect(within(news).getByRole("heading", { level: 2 })).toHaveTextContent(
    /^New\s*2$/,
  );
});

test("the head says the period, the kind and how far it got", async () => {
  open(digest({ delivered: "failed" }));
  const heading = await screen.findByRole("heading", {
    level: 1,
    name: /^Digest for/,
  });
  const facts = heading.nextElementSibling as HTMLElement;
  expect(Array.from(facts.children).map((fact) => fact.textContent)).toEqual([
    `${clock(END - DAY)} to ${clock(END)}`,
    "Summary",
    "Failed",
  ]);
  expect(within(facts).getByText("Failed")).toHaveClass("state", "s-needs");
});

test("previous and next lead to the digests on either side", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/digests/7": {
        body: digest({
          older: { id: 5, period_end_ms: END - DAY },
          newer: { id: 9, period_end_ms: END + DAY },
        }),
      },
      "GET /api/digests/5": {
        body: digest({
          id: 5,
          period_end_ms: END - DAY,
          older: null,
          newer: { id: 7, period_end_ms: END },
        }),
      },
    }),
  );
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const step = screen.getByRole("navigation", {
    name: "The digests before and after",
  });
  expect(
    within(step).getByRole("link", {
      name: `Next, ${dateOf(END + DAY)}`,
    }),
  ).toHaveAttribute("href", "/digests/9");
  fireEvent.click(
    within(step).getByRole("link", {
      name: `Previous, ${dateOf(END - DAY)}`,
    }),
  );
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: `Digest for ${dateOf(END - DAY)}`,
    }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/digests/5");
  expect(fetched.to("GET /api/digests/5")).toHaveLength(1);
  // The oldest has nothing before it: the word stays, and leads nowhere.
  const none = within(
    screen.getByRole("navigation", { name: "The digests before and after" }),
  ).getByRole("link", { name: "Previous" });
  expect(none).toHaveAttribute("aria-disabled", "true");
  expect(none).not.toHaveAttribute("href");
});

test("a digest from a hub that names no neighbours offers neither", async () => {
  const body = digest();
  delete body.older;
  delete body.newer;
  open(body);
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  for (const name of ["Previous", "Next"]) {
    expect(screen.getByRole("link", { name })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  }
});

test("the counts for each source and stream are a table", async () => {
  open(digest({ muted: 2, ignored: 1, learning: 3 }));
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  const counts = screen.getByRole("region", { name: "Counts" });
  const table = within(counts).getByRole("table");
  // Wider than a phone, so it scrolls in a box the keyboard can reach.
  expect(table.parentElement).toHaveAttribute("tabindex", "0");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent),
  ).toEqual(["Host", "Stream", "New", "Worse", "Still open", "Fixed"]);
  const rows = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    );
  expect(rows).toEqual([
    ["nas", "web", "1", "0", "0", "0"],
    ["nas", "The whole host", "0", "0", "2", "0"],
  ]);
  expect(counts).toHaveTextContent(
    "Not listed: 2 muted, 1 ignored and 3 found while learning.",
  );
});

test("an all-clear says there was nothing to report", async () => {
  open(
    digest({
      kind: "all_clear",
      summary: null,
      items: [],
      counts: {},
      learning: 3,
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  expect(
    screen.getByText("Nothing to report for this period."),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Not listed: 3 found while learning."),
  ).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Counts" })).toBeNull();
});

test("an unknown digest shows No such digest", async () => {
  open({ status: 404, body: { detail: "No such digest." } });
  expect(
    await screen.findByRole("heading", { level: 1, name: "No such digest" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Go to the digests" }),
  ).toHaveAttribute("href", "/digests");
  expect(
    screen.getByRole("heading", { level: 1 }).closest(".panel"),
  ).toContainElement(screen.getByRole("link", { name: "Go to the digests" }));
  expect(document.title).toBe("No such digest · Panoptes");
  expect(deletedClassesIn()).toEqual([]);
});

test("says that the digest is being read until it is", async () => {
  stubApi(signedInRoutes({ "GET /api/digests/7": { hang: true } }));
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  expect(await screen.findByText("Reading the digest.")).toHaveAttribute(
    "role",
    "status",
  );
  expect(
    screen.getByRole("heading", { level: 1, name: "Digest" }),
  ).toBeInTheDocument();
});

test("a digest the hub cannot read says so and can be read again", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/digests/7": [
        { status: 500, body: { detail: "The database is busy." } },
        { body: digest() },
      ],
    }),
  );
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: `Digest for ${dateOf(END)}`,
    }),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/digests/7")).toHaveLength(2);
});

test("an item's title shows its varying parts as chips", async () => {
  open(digest({ items: [item({ title: "Retry <n> to <ip> failed" })] }));
  const link = await screen.findByRole("link", {
    name: "Retry n to ip failed",
  });
  expect(
    Array.from(link.querySelectorAll(".tok")).map((c) => c.textContent),
  ).toEqual(["n", "ip"]);
});

test("an item the model named goes by that name, with its pattern under it", async () => {
  open(
    digest({
      items: [
        item({
          title: "Retry <n> to <ip> failed",
          topic: "Retries to the cache",
        }),
        // An observation has no pattern, and an older digest no topic.
        item({ issue_id: 5, title: "Container keeps restarting", topic: "" }),
        item({ issue_id: 6, title: HOSTILE, topic: HOSTILE }),
      ],
    }),
  );
  const link = await screen.findByRole("link", {
    name: "Retries to the cache",
  });
  expect(link).toHaveAttribute("href", "/issues/4");
  expect(link.querySelector(".tok")).toBeNull();
  const row = link.closest("li") as HTMLElement;
  const pattern = within(row).getByText(/^Retry/);
  expect(pattern).toHaveTextContent("Retry n to ip failed");
  expect(
    Array.from(pattern.querySelectorAll(".tok")).map((c) => c.textContent),
  ).toEqual(["n", "ip"]);
  const plain = screen.getByRole("link", {
    name: "Container keeps restarting",
  });
  expect(plain.closest("li")?.querySelector(".dg-pattern")).toBeNull();
  // Named the same as its pattern, it is said once.
  expect(screen.getAllByText(HOSTILE)).toHaveLength(1);
  expect(document.querySelector("img")).toBeNull();
});

const CHECK = {
  id: 1,
  issue_id: 41,
  title: "cache volume nearly full",
  source: "build-1",
  stream: "runner-1",
  answer: null,
  answered_ms: null,
};

function spotChecks(weekStart: number) {
  return {
    body: { week_start_ms: weekStart, checks: [CHECK], checked: 0, missed: 0 },
  };
}

test("a digest of the week shows what was kept from the owner, to be checked", async () => {
  const body = digest();
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/digests/7": { body },
      "GET /api/tuning/spot-checks": spotChecks(END - 1),
      "POST /api/tuning/spot-checks/1": {
        body: { ...CHECK, answer: "right" },
      },
    }),
  );
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  const kept = await screen.findByRole("region", { name: "Kept from you" });
  expect(kept).toHaveTextContent("cache volume nearly full");
  expect(kept).toHaveTextContent("runner-1 on build-1");
  // Its heading is as large as those of the report's own parts.
  const heading = within(kept).getByRole("heading", { level: 2 });
  expect(winning(heading, "font-size")).toBe("17px");
  expect(winning(heading, "letter-spacing")).toBe("-0.025em");
  expect(winning(heading, "margin-bottom")).toBeNull();
  fireEvent.click(
    within(kept).getByRole("button", {
      name: "That was right: cache volume nearly full",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/tuning/spot-checks/1")[0]?.body).toEqual({
      answer: "right",
    });
  });
});

test("an earlier week's digest, and a week with nothing to check, show none", async () => {
  const body = digest();
  stubApi(
    signedInRoutes({
      "GET /api/digests/7": { body },
      "GET /api/tuning/spot-checks": spotChecks(END + 1),
    }),
  );
  window.history.replaceState(null, "", "/digests/7");
  render(<App />);
  await screen.findByRole("heading", { level: 1 });
  await waitFor(() => {
    expect(screen.queryByText("Reading the digest.")).toBeNull();
  });
  expect(screen.queryByRole("region", { name: "Kept from you" })).toBeNull();
});

test("each part of a day is a panel, as Today's are", async () => {
  open(
    digest({
      items: [
        item(),
        item({ issue_id: 7, title: "Disk was full", category: "fixed" }),
      ],
      counts: { nas: { web: { new: 1 } } },
    }),
  );
  await screen.findByRole("heading", { level: 1, name: /^Digest for/ });
  for (const name of ["Summary", "New", "Fixed", "Counts"]) {
    const part = screen.getByRole("region", { name });
    expect(part, name).toHaveClass("panel");
    const heading = within(part).getAllByRole("heading", { level: 2 })[0];
    expect(winning(heading as Element, "font-size"), name).toBe("17px");
  }
});
