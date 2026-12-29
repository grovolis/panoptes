import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { clock } from "../format";
import { deletedClassesIn, pinClock, type Reply } from "../test-helpers";
import { HOUR, openAt, toast } from "./test-kit";

type Body = Record<string, unknown>;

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

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning", routes);
}

async function panel(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Suggestions" });
}

async function card(title: string): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", { name: title });
  return heading.closest("li") as HTMLElement;
}

test("lists open suggestions with where each came from, why, and its two buttons", async () => {
  // Suggested an hour ago, which must be today for the time alone to be
  // shown: in the first hour after midnight it is not.
  pinClock();
  open({ "GET /api/suggestions": listing() });
  const rows = await within(await panel()).findAllByRole("listitem");
  expect(rows).toHaveLength(2);
  const first = rows[0] as HTMLElement;
  expect(
    within(first).getByRole("heading", {
      level: 2,
      name: "Ignore WARN cache miss on app",
    }),
  ).toBeVisible();
  expect(
    [...first.querySelectorAll(".chip")].map((c) => c.textContent),
  ).toEqual([
    "From Panoptes",
    "app on nas",
    expect.stringMatching(/^Suggested \d\d:\d\d$/),
  ]);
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
  expect(deletedClassesIn()).toEqual([]);
});

test("a suggestion says where it is from, its scope and when in chips", async () => {
  pinClock();
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "ignore_topic",
          title: "Ignore “Integration retries” on Home Assistant",
          created_ms: new Date(Date.now()).setHours(3, 30, 0, 0),
          source: { id: 5, name: "Home Assistant" },
          stream: null,
          evidence: { patterns: [], per_day: 2, looked: 4 },
        }),
      ],
    }),
  });
  const shown = await screen.findByRole("article", {
    name: /Integration retries/,
  });
  expect(shown).toHaveClass("panel");
  for (const words of [
    "From noise set aside",
    "Home Assistant",
    "Suggested 03:30",
  ]) {
    expect(within(shown).getByText(words).closest(".chip")).not.toBeNull();
  }
  // What it was drawn from stands in a well, its figures as chips.
  const figures = [...shown.querySelectorAll(".tu-ev.well .chip")];
  expect(figures.map((c) => c.textContent)).toEqual([
    "Lines a day about 2",
    "Alerts none",
    "Assessed 4 times",
  ]);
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
  const shown = await panel();
  expect(
    within(shown).queryByRole("heading", {
      name: "Ignore WARN cache miss on app",
    }),
  ).toBeNull();
  expect(
    within(shown).getByRole("button", {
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
    await screen.findByRole("heading", {
      name: "Ignore WARN cache miss on app",
    }),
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

test("deciding the last one moves the focus to the sentence that nothing is left", async () => {
  open({
    "GET /api/suggestions": [
      listing({ open: [suggestion()] }),
      listing({ open: [] }),
    ],
    "POST /api/suggestions/1/dismiss": {
      body: suggestion({ status: "dismissed", revision: 1 }),
    },
  });
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Dismiss Ignore WARN cache miss on app",
    }),
  );
  const nothing = await screen.findByText("Nothing to decide.");
  await waitFor(() => {
    expect(nothing.closest("p")).toHaveFocus();
  });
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
  await waitFor(() => {
    expect(screen.queryByText("Quieten the db stream")).toBeNull();
  });
  expect(within(await panel()).getAllByRole("listitem")).toHaveLength(1);
});

test("shows how many more wait", async () => {
  const twenty = Array.from({ length: 20 }, (_, i) =>
    suggestion({ id: i + 1, title: `Suggestion ${String(i + 1)}` }),
  );
  open({
    "GET /api/suggestions": listing({ open: twenty, open_total: 23 }),
  });
  const shown = await panel();
  await waitFor(() => {
    // The cards alone: the tab's two parts have headings of their own.
    expect(
      within(shown).getAllByRole("heading", { level: 2, name: /^Suggestion / }),
    ).toHaveLength(20);
  });
  expect(shown).toHaveTextContent(
    "and 3 more waiting; they show as you decide these.",
  );
});

test("says there is nothing to decide, and what would bring something", async () => {
  open({ "GET /api/suggestions": listing({ open: [] }) });
  const sentence = await screen.findByText(
    "Each night Panoptes looks over what it saw and what you did, and suggests a change when the evidence is there.",
  );
  const shown = await panel();
  expect(shown).toContainElement(sentence);
  expect(shown).toHaveTextContent("Nothing to decide.");
  expect(within(shown).queryByRole("listitem")).toBeNull();
});

test("shows the producers' notes under the list, and that nothing is applied unasked", async () => {
  open({
    "GET /api/suggestions": listing({
      notes: ["Noise suggestions wait until a week has been seen."],
    }),
  });
  const shown = await panel();
  await waitFor(() => {
    expect(shown).toHaveTextContent(
      "Noise suggestions wait until a week has been seen.",
    );
  });
  expect(shown).toHaveTextContent(
    "Nothing in this list is applied until you accept it.",
  );
});

test("renders a title with markup as text", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [suggestion({ title: "<b>x</b>", why: "<i>because</i>" })],
    }),
  });
  const shown = await card("<b>x</b>");
  expect(within(shown).getByText("<i>because</i>")).toBeInTheDocument();
  expect(shown.querySelector("b")).toBeNull();
  // The marks of a drawing are the only i there may be.
  expect(shown.querySelector("h2 i, p i")).toBeNull();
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
  const quote = await screen.findByText("“<b>x</b>”");
  expect(quote.tagName).toBe("BLOCKQUOTE");
  expect(document.querySelector("main blockquote b")).toBeNull();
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
  const reason = screen.getByText("The model’s reason: “<b>x</b>”");
  expect(reason.querySelector("b")).toBeNull();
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

test("a fact from the owner's reasons says each thing once and takes the card's width", async () => {
  const created = Date.now() - HOUR;
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "fact",
          title: "Remember a fact about backup",
          why: "Suggested by the model from 14 reasons you gave on nas when you resolved, muted, ignored or watched an issue.",
          proposal: {
            text: "Backups run nightly.",
            source_id: 1,
            stream_id: 11,
          },
          evidence: { event_ids: [1, 2, 3] },
          created_ms: created,
          stream: { id: 11, name: "backup" },
        }),
      ],
    }),
  });
  const shown = await card("Remember a fact about backup");
  // Where it is from, the scope and when, in the card's chips.
  expect(
    [...shown.querySelectorAll(".chip")].map((c) => c.textContent),
  ).toEqual([
    "From your reasons",
    "backup on nas",
    `Suggested ${clock(created)}`,
  ]);
  const text = shown.textContent;
  for (const once of [
    "resolved, muted or ignored",
    "Triage is given",
    "triage can be told",
    "It would be about",
  ]) {
    expect(text.split(once).length - 1).toBeLessThanOrEqual(1);
  }
  expect(text).toContain("14 reasons");
  expect(
    within(shown).getByText("If you accept.").closest("p"),
  ).toHaveTextContent(
    "Triage is given this fact with every problem it assesses on backup on nas.",
  );
  // Nothing is left to stand beside it.
  expect(shown.querySelector(".tu-ev")).toBeNull();
});

test("a card keeps its side column for figures the text does not give", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "calibration",
          title: "Send the log issues of app to the digest only",
          why: "6 alerts in 30 days; after 5 of them you muted or ignored the issue.",
          proposal: { pin: "digest" },
          evidence: { alerts: 6, muted: 4, ignored: 1 },
        }),
      ],
    }),
  });
  const shown = await card("Send the log issues of app to the digest only");
  expect(shown.querySelector(".tu-ev.well figure")).not.toBeNull();
});

test("a text its title already quotes whole is not quoted again", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "stale_fact",
          title: "Forget “Runs on the old disk.”",
          proposal: {
            delete_facts: [4],
            texts: { 4: "Runs on the old disk." },
          },
        }),
        suggestion({
          id: 2,
          kind: "reflection",
          title: "Forget “Restarts nightly.”",
          proposal: { action: "remove", text: "Restarts nightly." },
        }),
        suggestion({
          id: 3,
          kind: "upgrade",
          title: "Forget “Answers on port 80.”",
          proposal: { action: "remove", text: "Answers on port 80." },
        }),
      ],
    }),
    "GET /api/ignore-rules": { body: { rules: [] } },
  });
  for (const [title, said] of [
    ["Forget “Runs on the old disk.”", "Runs on the old disk."],
    ["Forget “Restarts nightly.”", "Restarts nightly."],
    ["Forget “Answers on port 80.”", "Answers on port 80."],
  ] as const) {
    const shown = await card(title);
    expect(shown.querySelector("blockquote")).toBeNull();
    expect(shown.textContent.split(said).length - 1).toBe(1);
  }
});

test("words that only happen to occur in a title are still quoted", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        // An assistant's pattern is what accepting applies: the owner reads
        // it whole, whatever the title's own words are.
        suggestion({
          kind: "mcp_ignore_rule",
          title: "Ignore lines matching a pattern on redis on web-1",
          proposal: { pattern: "on" },
          proposed_by: { name: "Laptop", reason: null },
        }),
        suggestion({
          id: 2,
          kind: "mcp_fact",
          title: "Remember a fact about redis",
          proposal: { text: "Remember a fact about redis" },
          proposed_by: { name: "Laptop", reason: null },
        }),
        suggestion({
          id: 3,
          kind: "fact",
          title: "Remember a fact about app",
          proposal: { text: "app" },
        }),
      ],
    }),
    "GET /api/ignore-rules": { body: { rules: [] } },
  });
  for (const [title, said] of [
    // A pattern is set as it is written, since a quote could be part of it.
    ["Ignore lines matching a pattern on redis on web-1", "on"],
    ["Remember a fact about redis", "“Remember a fact about redis”"],
    ["Remember a fact about app", "“app”"],
  ] as const) {
    const quote = (await card(title)).querySelector("blockquote");
    expect(quote?.textContent).toBe(said);
    expect(quote).toHaveClass("well");
    expect(quote?.classList.contains("mono")).toBe(said === "on");
  }
});

test("says what accepting will do, for the kinds it knows", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [
        suggestion({
          kind: "quiet_hours",
          title: "Quiet hours for app, every day 02:55–03:10",
          proposal: { weekdays: 127, start_minute: 175, minutes: 15 },
        }),
        suggestion({
          id: 2,
          kind: "calibration",
          title: "Send the log issues of app to the digest only",
          proposal: { pin: "digest" },
        }),
        suggestion({
          id: 3,
          kind: "calibration",
          title: "Alert on every log issue from app",
          proposal: { pin: "alert" },
        }),
        suggestion({
          id: 4,
          kind: "routine",
          title: "Learn Backup as a routine, every evening at about 19:10",
        }),
        suggestion({
          id: 5,
          kind: "fact",
          title: "Remember a fact about app",
          proposal: { text: "Restarts nightly." },
        }),
        suggestion({
          id: 6,
          kind: "stale_rule",
          title: "Remove a rule that no longer matches",
          proposal: { delete_rules: [3] },
        }),
        suggestion({
          id: 7,
          kind: "stale_fact",
          title: "Forget “Runs on the old disk.”",
          proposal: {
            delete_facts: [4],
            texts: { 4: "Runs on the old disk." },
          },
        }),
        suggestion({ id: 8, kind: "mcp_settle", title: "Resolve issue 4" }),
        suggestion({ id: 9, kind: "watch", title: "Watch app on nas" }),
      ],
    }),
    "GET /api/ignore-rules": { body: { rules: [] } },
  });
  const effects: [string, string | null][] = [
    [
      "Quiet hours for app, every day 02:55–03:10",
      "If you accept. Alerts from app in these hours wait until they end, and a problem not seen in their last quarter of an hour is resolved without one if its logs can be read then. Crashes, running out of memory, failing health checks and losing contact still alert at once.",
    ],
    [
      "Send the log issues of app to the digest only",
      "If you accept. Log issues from app go to the digest and no longer alert. Crashes, running out of memory, failing health checks and losing contact still alert at once. You can change it under Severity.",
    ],
    [
      "Alert on every log issue from app",
      "If you accept. Every log issue from app alerts. You can change it under Severity.",
    ],
    [
      "Learn Backup as a routine, every evening at about 19:10",
      "If you accept. Panoptes expects each run. One that does not come is told in the digest, which you can change to an alert under Routines, and one that runs far longer than usual is looked at like any other issue.",
    ],
    [
      "Remember a fact about app",
      "If you accept. Triage is given this fact with every problem it assesses on app on nas.",
    ],
    [
      "Remove a rule that no longer matches",
      "If you accept. The rule is removed. What it ignored can raise issues again from the next read.",
    ],
    [
      "Forget “Runs on the old disk.”",
      "If you accept. The fact is removed, and triage is no longer given it.",
    ],
    [
      "Watch app on nas",
      "If you accept. Issues from app still go to the digest, and one still open after 2 hours alerts. Crashes, running out of memory, failing health checks and losing contact still alert at once. You can change or remove it under Watches.",
    ],
    // An assistant's proposal says it in the hub's own sentence.
    ["Resolve issue 4", null],
  ];
  for (const [title, words] of effects) {
    const shown = await card(title);
    const said = within(shown).queryByText("If you accept.");
    if (words === null) expect(said).toBeNull();
    else expect(said?.closest("p")).toHaveTextContent(words);
  }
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
    await screen.findByRole("button", {
      name: "Accept Ignore WARN cache miss on app",
    }),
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
    await screen.findByRole("heading", {
      name: "Ignore WARN cache miss on app",
    }),
  ).toBeInTheDocument();
});

test("the page tells the shell and its own tab how many are open", async () => {
  open({
    "GET /api/suggestions": [listing(), listing({ open: [] })],
    "POST /api/suggestions/1/dismiss": {
      body: suggestion({ status: "dismissed" }),
    },
  });
  const nav = await screen.findByRole("navigation", { name: "Pages" });
  expect(
    await within(nav).findByRole("link", { name: "Tuning 2 suggestions" }),
  ).toBeInTheDocument();
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    within(tabs).getByRole("link", { name: /^Suggestions\s*2$/ }),
  ).toHaveAttribute("aria-current", "page");
  fireEvent.click(
    screen.getByRole("button", {
      name: "Dismiss Ignore WARN cache miss on app",
    }),
  );
  expect(
    await within(nav).findByRole("link", { name: "Tuning" }),
  ).toBeInTheDocument();
  expect(
    within(tabs).getByRole("link", { name: /^Suggestions\s*0$/ }),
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
  const shown = await card("Resolve issue 4 on app on nas");
  for (const words of ["From an assistant", "app on nas"]) {
    expect(within(shown).getByText(words).closest(".chip")).not.toBeNull();
  }
  expect(
    within(shown).getByText("Proposed by <b>Laptop</b> agent"),
  ).toBeVisible();
  expect(
    within(shown).getByText("Its reason: “<img src=x>The disk was replaced.”"),
  ).toBeVisible();
  expect(shown.querySelector("b, img")).toBeNull();
  // The issue it would settle, to open, named once: beside the card, not quoted in it.
  expect(within(shown).queryByText("“ERROR <b>disk</b> full”")).toBeNull();
  expect(
    within(shown).getByRole("link", { name: "ERROR <b>disk</b> full" }),
  ).toHaveAttribute("href", "/issues/4");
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
  const shown = await card("Remember a fact about the hub");
  expect(within(shown).getByText("Proposed by an assistant")).toBeVisible();
  expect(within(shown).queryByText(/Its reason/)).toBeNull();
  const undone = screen
    .getByText("Mute issue 4 for 1 hour")
    .closest("li") as HTMLElement;
  expect(undone).toHaveTextContent("Undone 1 h ago");
  expect(undone).toHaveTextContent("Proposed by Laptop agent");
  expect(within(undone).queryByRole("button")).toBeNull();
  fireEvent.click(
    within(shown).getByRole("button", {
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

test("reads the list again when the window comes back, but not under a decision", async () => {
  let answer: (() => void) | undefined;
  const fetched = open({
    "GET /api/suggestions": listing(),
    "POST /api/suggestions/1/accept": {
      after: new Promise<void>((resolve) => {
        answer = resolve;
      }),
      body: suggestion({ status: "accepted", revision: 1 }),
    },
  });
  await card("Ignore WARN cache miss on app");
  expect(fetched.to("GET /api/suggestions")).toHaveLength(1);
  fireEvent.focus(window);
  await waitFor(() => {
    expect(fetched.to("GET /api/suggestions")).toHaveLength(2);
  });
  fireEvent.click(
    screen.getByRole("button", {
      name: "Accept Ignore WARN cache miss on app",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/1/accept")).toHaveLength(1);
  });
  fireEvent.focus(window);
  await Promise.resolve();
  expect(fetched.to("GET /api/suggestions")).toHaveLength(2);
  answer?.();
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Accepted.");
  });
});
