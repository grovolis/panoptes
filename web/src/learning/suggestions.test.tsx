import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { signedInRoutes, stubApi, type Reply } from "../test-helpers";

type Body = Record<string, unknown>;

const HOUR = 3_600_000;

function suggestion(overrides: Body = {}): Body {
  const status = overrides.status ?? "open";
  return {
    undoable: status === "accepted" || status === "dismissed",
    id: 1,
    kind: "ignore_pattern",
    status: "open",
    title: "Ignore WARN cache miss on app",
    why: "Seen 400 times in a week and never assessed as worth your attention.",
    proposal: {},
    evidence: {},
    created_ms: Date.now() - HOUR,
    decided_ms: null,
    revision: 0,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    ...overrides,
  };
}

function listing(overrides: Body = {}): Reply {
  const open = (overrides.open as Body[] | undefined) ?? [
    suggestion(),
    suggestion({
      id: 2,
      title: "Quieten the db stream",
      why: "Its warnings never became issues.",
    }),
  ];
  return {
    body: {
      open,
      open_total: open.length,
      recent: [],
      notes: [],
      ...overrides,
    },
  };
}

const EMPTY_REVIEW: Reply = {
  body: {
    sources: [],
    patterns: [],
    total: 0,
    triage_estimate: {
      groups: 0,
      requests: 0,
      cost_usd: null,
      cost_unknown: null,
    },
  },
};

function open(routes: Parameters<typeof stubApi>[0]) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
      "GET /api/learning": EMPTY_REVIEW,
      ...routes,
    }),
  );
  window.history.replaceState(null, "", "/learning");
  render(<App />);
  return fetched;
}

function toast(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".toaster .toast");
  if (found === null) throw new Error("No toast is shown");
  return found;
}

function follows(first: Element, second: Element): boolean {
  return Boolean(
    first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING,
  );
}

test("lists open suggestions with their reasons", async () => {
  open({ "GET /api/suggestions": listing() });
  const panel = await screen.findByRole("region", {
    name: "Suggestions (2)",
  });
  const rows = within(panel).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  const first = rows[0] as HTMLElement;
  expect(
    within(first).getByRole("heading", {
      name: "Ignore WARN cache miss on app",
    }),
  ).toBeVisible();
  expect(first).toHaveTextContent(
    "Seen 400 times in a week and never assessed as worth your attention.",
  );
  expect(
    within(first).getByRole("button", {
      name: "Accept Ignore WARN cache miss on app",
    }),
  ).toBeVisible();
  expect(
    within(first).getByRole("button", {
      name: "Dismiss Ignore WARN cache miss on app",
    }),
  ).toBeVisible();
});

test("accepting removes the row and offers Undo, which posts /undo", async () => {
  const accepted = suggestion({
    status: "accepted",
    decided_ms: Date.now(),
    revision: 1,
  });
  const fetched = open({
    "GET /api/suggestions": [
      listing(),
      listing({
        open: [suggestion({ id: 2, title: "Quieten the db stream" })],
        recent: [accepted],
      }),
      listing(),
    ],
    "POST /api/suggestions/1/accept": { body: accepted },
    "POST /api/suggestions/1/undo": { body: suggestion() },
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Accept Ignore WARN cache miss on app",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Accepted.");
  });
  expect(fetched.to("POST /api/suggestions/1/accept")).toHaveLength(1);
  expect(fetched.to("POST /api/suggestions/1/accept")[0]?.body).toEqual({
    revision: 0,
  });
  const panel = screen.getByRole("region", { name: "Suggestions (1)" });
  expect(
    within(panel).queryByRole("heading", {
      name: "Ignore WARN cache miss on app",
    }),
  ).toBeNull();
  expect(
    within(panel).getByRole("button", {
      name: "Accept Quieten the db stream",
    }),
  ).toHaveFocus();

  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/1/undo")).toHaveLength(1);
  });
  // The revision the acceptance answered with, not the one shown before it.
  expect(fetched.to("POST /api/suggestions/1/undo")[0]?.body).toEqual({
    revision: 1,
  });
  expect(
    await screen.findByRole("region", { name: "Suggestions (2)" }),
  ).toBeInTheDocument();
  expect(toast()).toHaveTextContent("Undone.");
});

test("dismissing removes the row and says so", async () => {
  const fetched = open({
    "GET /api/suggestions": [
      listing({
        open: [
          suggestion(),
          suggestion({ id: 2, title: "Quieten the db stream", revision: 4 }),
        ],
      }),
      listing({ open: [] }),
    ],
    "POST /api/suggestions/2/dismiss": {
      body: suggestion({ id: 2, status: "dismissed", revision: 5 }),
    },
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Dismiss Quieten the db stream",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Dismissed.");
  });
  expect(fetched.to("POST /api/suggestions/2/dismiss")).toHaveLength(1);
  expect(fetched.to("POST /api/suggestions/2/dismiss")[0]?.body).toEqual({
    revision: 4,
  });
  expect(screen.queryByText("Quieten the db stream")).toBeNull();
});

test("a refusal shows the hub's sentence and reads the list again", async () => {
  const fetched = open({
    "GET /api/suggestions": [listing(), listing({ open: [suggestion()] })],
    "POST /api/suggestions/2/accept": {
      status: 409,
      body: { detail: "This suggestion has already been decided." },
    },
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Accept Quieten the db stream",
    }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This suggestion has already been decided.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/suggestions")).toHaveLength(2);
  });
  expect(
    await screen.findByRole("region", { name: "Suggestions (1)" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("Quieten the db stream")).toBeNull();
});

test("shows how many more wait", async () => {
  const twenty = Array.from({ length: 20 }, (_, i) =>
    suggestion({ id: i + 1, title: `Suggestion ${String(i + 1)}` }),
  );
  open({
    "GET /api/suggestions": listing({ open: twenty, open_total: 23 }),
  });
  const panel = await screen.findByRole("region", {
    name: "Suggestions (23)",
  });
  expect(within(panel).getAllByRole("listitem")).toHaveLength(20);
  expect(panel).toHaveTextContent(
    "and 3 more waiting; they show as you decide these.",
  );
});

test("says there is nothing to suggest yet", async () => {
  open({ "GET /api/suggestions": listing({ open: [] }) });
  const sentence = await screen.findByText(
    "Nothing to suggest yet. Each night Panoptes looks over what it has seen and suggests changes here.",
  );
  const panel = screen.getByRole("region", { name: "Suggestions" });
  expect(panel).toContainElement(sentence);
  expect(within(panel).queryByRole("listitem")).toBeNull();
});

test("shows the producers' notes under the list", async () => {
  open({
    "GET /api/suggestions": listing({
      notes: ["Noise suggestions wait until a week has been seen."],
    }),
  });
  const panel = await screen.findByRole("region", {
    name: "Suggestions (2)",
  });
  expect(panel).toHaveTextContent(
    "Noise suggestions wait until a week has been seen.",
  );
});

test("renders a title with markup as text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [suggestion({ title: "<b>x</b>", why: "<i>because</i>" })],
    }),
  });
  expect(
    await screen.findByRole("heading", { name: "<b>x</b>" }),
  ).toBeInTheDocument();
  expect(screen.getByText("<i>because</i>")).toBeInTheDocument();
  expect(document.querySelector("main b")).toBeNull();
  expect(document.querySelector("main i")).toBeNull();
});

test("shows an upgrade suggestion's text in quotes, as text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "upgrade",
          title: "Add a fact about web",
          proposal: { action: "add", text: "<b>x</b>" },
        }),
      ],
    }),
  });
  expect(await screen.findByText("“<b>x</b>”")).toBeInTheDocument();
  expect(document.querySelector("main b")).toBeNull();
});

test("shows a reflection's fact in quotes, and the model's reason as text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "reflection",
          title: "Add a fact about web",
          proposal: {
            action: "add",
            text: "Restarts nightly.",
            reason: "<b>x</b>",
          },
        }),
        suggestion({
          id: 2,
          kind: "reflection",
          title: "Forget a fact about db",
          proposal: { action: "remove", text: "Runs on the old disk." },
        }),
      ],
    }),
  });
  expect(await screen.findByText("“Restarts nightly.”")).toBeInTheDocument();
  expect(screen.getByText("“Runs on the old disk.”")).toBeInTheDocument();
  expect(
    screen.getByText("The model’s reason: “<b>x</b>”"),
  ).toBeInTheDocument();
  expect(document.querySelector("main b")).toBeNull();
  expect(screen.getAllByText(/The model’s reason/)).toHaveLength(1);
});

test("a reflection's pin shows the reason but no quoted text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "reflection",
          title: "Send web's problems to the digest",
          why: "You muted 2 of its 3 alerts.",
          proposal: {
            action: "pin",
            pin: "digest",
            text: "stray",
            reason: "Muted twice.",
          },
        }),
      ],
    }),
  });
  expect(
    await screen.findByText("The model’s reason: “Muted twice.”"),
  ).toBeInTheDocument();
  expect(screen.queryByText("“stray”")).toBeNull();
});

test("a fact card with a stray reason shows no model's reason", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "fact",
          title: "Add a fact about web",
          proposal: { text: "Restarts nightly.", reason: "Because." },
        }),
      ],
    }),
  });
  expect(await screen.findByText("“Restarts nightly.”")).toBeInTheDocument();
  expect(screen.queryByText(/The model’s reason/)).toBeNull();
});

test("keeps the first-days review below the suggestions", async () => {
  open({
    "GET /api/suggestions": listing({
      recent: [suggestion({ id: 9, status: "expired", decided_ms: 1 })],
    }),
  });
  const suggestions = await screen.findByRole("region", {
    name: "Suggestions (2)",
  });
  const firstDays = screen.getByRole("heading", {
    level: 2,
    name: "First days",
  });
  const what = screen.getByRole("region", { name: "What learning does" });
  const hosts = await screen.findByRole("region", { name: "Hosts" });
  const patterns = screen.getByRole("region", {
    name: "Patterns seen while learning",
  });
  const decided = screen.getByText("Decided recently");
  expect(follows(screen.getByRole("heading", { level: 1 }), suggestions)).toBe(
    true,
  );
  expect(follows(suggestions, firstDays)).toBe(true);
  expect(follows(firstDays, what)).toBe(true);
  expect(follows(what, hosts)).toBe(true);
  expect(follows(patterns, decided)).toBe(true);
});

test("decided recently is folded and offers Undo", async () => {
  const now = Date.now();
  const fetched = open({
    "GET /api/suggestions": [
      listing({
        open: [],
        recent: [
          suggestion({
            id: 5,
            status: "accepted",
            title: "Ignore WARN slow disk",
            decided_ms: now - 2 * HOUR,
            revision: 3,
          }),
          suggestion({
            id: 6,
            status: "dismissed",
            title: "Quieten the db stream",
            decided_ms: now - 3 * HOUR,
          }),
          suggestion({
            id: 7,
            status: "expired",
            title: "Mute the backup job",
            decided_ms: now - 4 * HOUR,
          }),
        ],
      }),
      listing({ open: [suggestion({ id: 5 })] }),
    ],
    "POST /api/suggestions/5/undo": { body: suggestion({ id: 5 }) },
  });
  const summary = await screen.findByText("Decided recently");
  const details = summary.closest("details");
  expect(details).not.toBeNull();
  expect(details).not.toHaveAttribute("open");
  const rows = within(details as HTMLElement).getAllByRole("listitem");
  expect(rows).toHaveLength(3);
  const [accepted, dismissed, expired] = rows as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(accepted).toHaveTextContent("Ignore WARN slow disk");
  expect(accepted).toHaveTextContent("Accepted 2 h ago");
  expect(dismissed).toHaveTextContent("Dismissed 3 h ago");
  expect(expired).toHaveTextContent("Expired 4 h ago");
  expect(within(expired).queryByRole("button")).toBeNull();
  expect(
    within(dismissed).getByRole("button", {
      name: "Undo Quieten the db stream",
    }),
  ).toBeInTheDocument();

  fireEvent.click(
    within(accepted).getByRole("button", {
      name: "Undo Ignore WARN slow disk",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/5/undo")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/suggestions/5/undo")[0]?.body).toEqual({
    revision: 3,
  });
  expect(
    await screen.findByRole("region", { name: "Suggestions (1)" }),
  ).toBeInTheDocument();
  expect(toast()).toHaveTextContent("Undone.");
});

test("a list that cannot be read says so and offers to try again", async () => {
  open({
    "GET /api/suggestions": [
      { status: 500, body: { detail: "The hub could not read suggestions." } },
      listing(),
    ],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not read suggestions.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("region", { name: "Suggestions (2)" }),
  ).toBeInTheDocument();
});

test("the page tells the shell how many are open", async () => {
  open({
    "GET /api/suggestions": [listing(), listing({ open: [] })],
    "POST /api/suggestions/1/dismiss": {
      body: suggestion({ status: "dismissed" }),
    },
  });
  const nav = await screen.findByRole("navigation", { name: "Main" });
  expect(
    await within(nav).findByRole("link", { name: "Learning 2 suggestions" }),
  ).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", {
      name: "Dismiss Ignore WARN cache miss on app",
    }),
  );
  expect(
    await within(nav).findByRole("link", { name: "Learning" }),
  ).toBeInTheDocument();
});

test("an assistant's proposal names its grant and quotes its reason, as text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "mcp_settle",
          title: "Resolve issue 4 on app on nas",
          why: "Accepting resolves it, as Resolve on its page does.",
          proposal: { issue_id: 4, title: "ERROR <b>disk</b> full" },
          proposed_by: {
            name: "<b>Laptop</b> agent",
            reason: "<img src=x>The disk was replaced.",
          },
        }),
      ],
    }),
  });
  const card = (
    await screen.findByRole("heading", {
      name: "Resolve issue 4 on app on nas",
    })
  ).closest("li") as HTMLElement;
  expect(
    within(card).getByText("Proposed by <b>Laptop</b> agent"),
  ).toBeVisible();
  expect(
    within(card).getByText("Its reason: “<img src=x>The disk was replaced.”"),
  ).toBeVisible();
  expect(within(card).getByText("“ERROR <b>disk</b> full”")).toBeVisible();
  expect(card.querySelector("b, img")).toBeNull();
});

test("a proposal without a kept name is an assistant's, and Undo is offered only where it may be", async () => {
  const fetched = open({
    "GET /api/suggestions": [
      listing({
        open: [
          suggestion({
            kind: "mcp_fact",
            title: "Remember a fact about the hub",
            proposal: { text: "" },
            proposed_by: { name: null, reason: null },
          }),
        ],
        recent: [
          suggestion({
            id: 8,
            kind: "mcp_snooze",
            status: "undone",
            title: "Mute issue 4 for 1 hour",
            decided_ms: Date.now() - HOUR,
            proposed_by: { name: "Laptop agent", reason: "Noisy." },
          }),
        ],
      }),
      listing({ open: [] }),
    ],
    "POST /api/suggestions/1/dismiss": {
      body: suggestion({
        kind: "mcp_fact",
        status: "dismissed",
        undoable: false,
        revision: 1,
      }),
    },
  });
  const card = (
    await screen.findByRole("heading", {
      name: "Remember a fact about the hub",
    })
  ).closest("li") as HTMLElement;
  expect(within(card).getByText("Proposed by an assistant")).toBeVisible();
  expect(within(card).queryByText(/Its reason/)).toBeNull();
  const undone = screen
    .getByText("Mute issue 4 for 1 hour")
    .closest("li") as HTMLElement;
  expect(undone).toHaveTextContent("Undone 1 h ago");
  expect(undone).toHaveTextContent("Proposed by Laptop agent");
  expect(within(undone).queryByRole("button")).toBeNull();
  fireEvent.click(
    within(card).getByRole("button", {
      name: "Dismiss Remember a fact about the hub",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Dismissed.");
  });
  expect(within(toast()).queryByRole("button", { name: "Undo" })).toBeNull();
  expect(fetched.to("POST /api/suggestions/1/dismiss")).toHaveLength(1);
});

test("an Undo the hub says reverted nothing tells the owner so", async () => {
  const accepted = suggestion({
    id: 5,
    kind: "mcp_settle",
    status: "accepted",
    title: "Resolve issue 4",
    decided_ms: Date.now() - HOUR,
    revision: 3,
  });
  open({
    "GET /api/suggestions": [
      listing({ open: [], recent: [accepted] }),
      listing({ open: [] }),
    ],
    "POST /api/suggestions/5/undo": {
      body: suggestion({
        id: 5,
        kind: "mcp_settle",
        status: "undone",
        said: "Nothing of it was left to take back.",
      }),
    },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "Undo Resolve issue 4" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Nothing of it was left to take back.");
  });
});
