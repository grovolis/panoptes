import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { forgetKept, kept } from "../kept";
import { clock } from "../format";
import {
  held as holding,
  pickerSources,
  pinClock,
  ruleFor,
  rules,
  rulesMatching,
  signedInRoutes,
  stubApi,
  type Call,
  type Reply,
  perIssue,
} from "../test-helpers";
import style from "../style.css?raw";
import type { IssueDetail } from "./issue";
import { marksOf } from "./issue-pane";

const MIN = 60_000;
const H = 60 * MIN;

type Body = Record<string, unknown>;

// The pane shows times to the minute and dates without the year, which the
// tests build from the clock before the page reads it. On a moving clock a
// minute could turn between the two, and a new year would add the year.
beforeEach(() => {
  pinClock();
});

function row(overrides: Body = {}): Body {
  const now = Date.now();
  return {
    id: 42,
    title: "Device not responding",
    kind: "log",
    status: "worse",
    hard_rule: false,
    level: 40,
    count: 41,
    first_seen_ms: new Date(2026, 10, 3, 9, 12).getTime(),
    last_seen_ms: now - 3 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "alert",
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    baseline: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    bucket: "needs",
    last_day: Array.from({ length: 24 }, () => 0),
    present: null,
    action: null,
    action_reason: null,
    story: null,
    maintenance: null,
    ...overrides,
  };
}

const NEWEST = new Date(2026, 10, 11, 14, 2, 17).getTime();

function detail(overrides: Body = {}): Body {
  const now = Date.now();
  const hour = now - (now % H);
  return {
    ...row(),
    samples: [
      {
        at_ms: new Date(2026, 10, 3, 9, 12, 41).getTime(),
        slot: "first",
        text: "error: publish to 'hallway' failed",
      },
      {
        at_ms: NEWEST,
        slot: "recent",
        text: "info: publish to the bridge, token [redacted] sent\n  retrying",
      },
      { at_ms: NEWEST + 1_000, slot: "recent", text: "info: retrying" },
    ],
    hours: Array.from({ length: 24 }, (_, i) => ({
      hour_ms: hour - (23 - i) * H,
      count: i === 23 ? 5 : i === 22 ? 3 : 0,
    })),
    baseline_per_hour: 2,
    events: [
      { at_ms: Date.now() - 50 * MIN, type: "escalated", detail: {} },
      {
        at_ms: new Date(2026, 10, 3, 9, 12).getTime(),
        type: "created",
        detail: {},
      },
    ],
    changes: [
      {
        at_ms: Date.now() - 2 * H,
        kind: "image_changed",
        detail: { image: "example/app:2", container_id: "c2" },
      },
      {
        at_ms: Date.now() - 30 * H,
        kind: "updated",
        detail: { from: "2026.1.2", to: "<b>2026.2.0</b>" },
      },
    ],
    first_logged_ms: new Date(2026, 10, 3, 9, 12, 41).getTime(),
    last_logged_ms: NEWEST + 1_000,
    assessment: null,
    source_first_read_ms: null,
    agent_details: null,
    related_issues: [],
    ...overrides,
  };
}

const VERDICT = {
  summary: "The hallway sensor stopped answering.",
  cause: "Its battery is probably flat.",
  next_step: "Replace the battery.",
  by: "model",
  model: "example-model",
  note: null,
  at_ms: new Date(2026, 10, 11, 14, 5).getTime(),
  model_severity: "alert",
  base: "alert",
  action: null,
  action_reason: null,
};

function problemOf(lead: Body, extra: Body = {}): Body {
  return {
    lead,
    ids: [lead.id],
    members: 1,
    patterns: [
      { id: lead.id, title: lead.title, count: lead.count, level: lead.level },
    ],
    count: lead.count,
    last_day: lead.last_day,
    baseline_per_hour: null,
    first_seen_ms: lead.first_seen_ms,
    last_seen_ms: lead.last_seen_ms,
    ...extra,
  };
}

function open(
  body: Body | Reply | Reply[],
  extra: Parameters<typeof stubApi>[0] = {},
  path = "/issues/42?tab=needs",
) {
  const issue: Reply | Reply[] = Array.isArray(body)
    ? body
    : typeof body.status === "number" || "body" in body
      ? body
      : { body };
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/issues/problems": {
        body: {
          problems: [problemOf(row())],
          total: 1,
          offset: 0,
          tab: "needs",
          tabs: { needs: 1, ongoing: 0, quiet: 0, aside: 0, resolved: 0 },
          now_ms: Date.now(),
        },
      },
      "GET /api/issues": {
        body: { issues: [], next: null, cursor: null, totals: null },
      },
      "GET /api/issues/trouble": { body: { issues: [] } },
      "GET /api/issues/hours": {
        body: { first_hour_ms: 0, hours: 720, issues: [] },
      },
      "GET /api/issues/42": issue,
      ...extra,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function pane(): HTMLElement {
  return screen.getByRole("complementary", { name: "The chosen issue" });
}

// The pane once its issue is read: the row's head is drawn before.
async function shown(name = "Device not responding"): Promise<HTMLElement> {
  await screen.findByRole("heading", { level: 2, name });
  await waitFor(() => {
    expect(pane().querySelector(".iss-wait")).toBeNull();
  });
  return pane();
}

function part(name: string): HTMLElement {
  return within(pane()).getByRole("region", { name });
}

// A request on many is told as the action on each issue it named, in its
// order, so that a test says what was acted on; `bulks` says how it was sent.
function posts(fetched: { calls: Call[] }): string[] {
  return fetched.calls
    .filter((c) => c.method === "POST" || c.method === "DELETE")
    .flatMap((c) => perIssue(c));
}

function toast(): HTMLElement {
  return document.querySelector(".toaster") as HTMLElement;
}

async function idle(): Promise<void> {
  await waitFor(() => {
    expect(document.querySelector(".issues")).not.toHaveAttribute("aria-busy");
  });
}

function button(name: string | RegExp): HTMLElement {
  return within(pane()).getByRole("button", { name });
}

// One of the actions More holds, which is pressed first where they wait.
function rarer(name: string | RegExp): HTMLElement {
  const more = button("More actions");
  if (more.getAttribute("aria-expanded") === "false") fireEvent.click(more);
  return button(name);
}

const EVIDENCE = {
  issue_id: 42,
  matters: false,
  always_raised: false,
  outages: null,
  beside: null,
  alerts: null,
  alerts_30d: 0,
  worse: null,
  fix_noted: false,
  will_fix: false,
  days_seen: 0,
  returns: 0,
  kept_days: null,
  windows: [],
  questions_left: 0,
  questions: 12,
};

test("the pane's head is the state, the name, where it is and since when, and what can be done", async () => {
  open(detail());
  const here = await shown();
  expect(document.title).toBe("Device not responding · Panoptes");
  const head = here.querySelector("header") as HTMLElement;
  expect(head).toHaveTextContent(/^Device not respondingapp on nas$/);
  const facts = here.querySelector(".iss-facts") as HTMLElement;
  expect(facts.querySelector(".state")).toHaveTextContent("Worse");
  expect(facts.querySelector(".state")).toHaveClass("s-needs");
  expect([...facts.children].map((li) => li.textContent)).toEqual([
    "Worse",
    "Error",
    "First seen 3 Nov 09:12",
    "41 times since",
  ]);
  expect(
    within(head)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label")),
  ).toEqual(["Close"]);
  expect(
    within(within(here).getByRole("group", { name: "Actions" }))
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent),
  ).toEqual(["Resolve E", "Mute for a day M", "More actions"]);
  expect(
    within(here).getByRole("link", { name: "Surrounding logs" }),
  ).toHaveAttribute(
    "href",
    `/logs?stream=11&from=${String(NEWEST + 1_000 - 5 * MIN)}&to=${String(NEWEST + 1_000 + 5 * MIN)}`,
  );
  expect(
    within(here)
      .getAllByRole("region")
      .map((r) => r.querySelector("h3")?.textContent),
  ).toEqual([
    "Assessment",
    "Seen, last 24 hours",
    "Conversation",
    "Lines, redacted on the hub",
    "History",
    "Details",
    "Changes to this service",
  ]);
});

test("what else is true of the issue is a row of facts", async () => {
  open(
    detail({
      hard_rule: true,
      topic: "Hallway sensor",
      muted: true,
      muted_until_ms: new Date(2026, 11, 3, 18, 0).getTime(),
      pin: "digest",
      flapping: true,
      baseline: true,
      alert_sent_ms: new Date(2026, 11, 3, 13, 12).getTime(),
    }),
  );
  const here = await shown("Hallway sensor");
  const state = here.querySelector(".iss-facts .state");
  expect(state).toHaveTextContent("Serious");
  expect(state).toHaveClass("s-serious");
  expect(
    [...here.querySelectorAll(".iss-facts li")].map((li) => li.textContent),
  ).toEqual([
    "Serious",
    "Error",
    "First seen 3 Nov 09:12",
    "41 times since",
    "Muted until 18:00",
    "Pinned to Digest only",
    "Keeps coming back",
    "Alert sent 13:12",
    "There when Panoptes started",
  ]);
});

test("a backlog says when it was first logged, and an issue of a maintenance window says after what", async () => {
  open(
    detail({
      first_logged_ms: new Date(2026, 10, 2, 22, 0).getTime(),
      maintenance: { id: 7, words: "the Docker upgrade on nas" },
    }),
  );
  const here = await shown();
  const facts = here.querySelector(".iss-facts");
  expect(facts).toHaveTextContent("First logged 2 Nov 22:00");
  expect(facts).toHaveTextContent("41 times since");
  expect(here).toHaveTextContent("After the Docker upgrade on nas.");
  expect(
    within(here).getByRole("link", { name: "Show its issues" }),
  ).toHaveAttribute("href", "/issues?maintenance=7");
});

test("an observation has no pattern to ignore and no bars, and says the hours it held", async () => {
  open(
    detail({
      kind: "observation",
      level: null,
      stream: null,
      samples: [],
      hours: [],
      present: Array.from({ length: 24 }, (_, i) => i >= 21),
    }),
  );
  const here = await shown();
  expect(here.querySelector("header")).toHaveTextContent(/nas$/);
  expect(here.querySelector(".iss-facts")).toHaveTextContent(
    /^WorseObservationFirst seen/,
  );
  fireEvent.click(button("More actions"));
  expect(
    within(here).queryByRole("button", { name: /Ignore/ }),
  ).not.toBeInTheDocument();
  expect(
    within(here).queryByRole("link", { name: "Surrounding logs" }),
  ).toBeNull();
  expect(here.querySelector(".iss-hours")).toBeNull();
  expect(
    within(part("Seen, last 24 hours")).getByRole("img", {
      name: "Last 24 hours: it held in 3 of them",
    }),
  ).toBeInTheDocument();
  expect(within(here).queryByRole("region", { name: /^Changes/ })).toBeNull();
  expect(within(part("Details")).queryByLabelText(/everything on/)).toBeNull();
});

test("Mute for a day asks the hub at once, says so and can be undone", async () => {
  const until = Date.now() + 24 * H;
  const fetched = open(
    [
      { body: detail() },
      { body: detail({ muted: true, muted_until_ms: until }) },
      { body: detail() },
    ],
    {
      "POST /api/issues/42/mute": {
        body: row({ muted: true, muted_until_ms: until }),
      },
      "POST /api/issues/42/unmute": { body: row() },
    },
  );
  await shown();
  fireEvent.click(button(/^Mute for a day/));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted for a day.");
  });
  expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
    for_minutes: 1440,
  });
  // The pane reads the issue again, and Unmute takes Mute's place.
  expect(
    await within(pane()).findByRole("button", { name: "Unmute" }),
  ).toBeInTheDocument();
  expect(pane()).toHaveTextContent(`Muted until ${clock(until)}`);
  await idle();
  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Undone.");
  });
  expect(posts(fetched)).toEqual([
    "POST /api/issues/42/mute",
    "POST /api/issues/42/unmute",
  ]);
});

test("the mute menu offers every length and takes a reason", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/mute": { body: row({ muted: true }) },
  });
  await shown();
  const more = rarer("Mute for another length…");
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  const menu = within(pane()).getByRole("group", { name: "Mute for" });
  expect(more).toHaveAttribute("aria-controls", menu.id);
  expect(
    within(menu)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual([
    "1 hour",
    "1 day",
    "1 week",
    "Until I unmute",
    // Then why, at one tap.
    "Expected",
    "Noise",
    "I know, will fix",
    "Not mine to fix",
  ]);
  // The focus goes into the menu, and Escape gives it back and closes only
  // the menu.
  expect(document.activeElement).toHaveTextContent("1 hour");
  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  expect(within(pane()).queryByRole("group", { name: "Mute for" })).toBeNull();
  expect(document.activeElement).toBe(more);
  expect(window.location.pathname).toBe("/issues/42");
  fireEvent.click(more);
  fireEvent.input(within(pane()).getByLabelText("Reason (optional)"), {
    target: { value: " Known flaky sensor " },
  });
  fireEvent.click(
    within(pane()).getByRole("button", { name: "Until I unmute" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted until you unmute.");
  });
  expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
    for_minutes: null,
    reason: "Known flaky sensor",
  });
});

test("muted with no end says until you unmute, and Unmute posts", async () => {
  const fetched = open(detail({ muted: true, muted_until_ms: null }), {
    "POST /api/issues/42/unmute": { body: row() },
  });
  const here = await shown();
  expect(here).toHaveTextContent("Muted until you unmute");
  expect(within(here).queryByRole("button", { name: /^Mute/ })).toBeNull();
  fireEvent.click(button("Unmute"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Unmuted.");
  });
  expect(posts(fetched)).toEqual(["POST /api/issues/42/unmute"]);
});

test("Ignore this pattern asks first, takes a reason, posts and says what it did", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/ignore": {
      body: { ...row({ status: "resolved" }), rule_id: 5 },
    },
  });
  await shown();
  const ignore = rarer("Ignore this pattern…");
  fireEvent.click(ignore);
  expect(ignore).toHaveAttribute("aria-expanded", "true");
  const ask = within(pane()).getByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(ask).toHaveTextContent(
    "Panoptes stops raising this pattern on app and resolves this issue. The rule can be removed in Ignore rules, under Tuning.",
  );
  expect(document.activeElement).toHaveTextContent("Ignore this pattern?");
  expect(
    within(ask).getByRole("link", { name: "Ignore rules" }),
  ).toHaveAttribute("href", "/tuning/rules");
  expect(posts(fetched)).toEqual([]);
  // Escape takes the question back, leaves the focus on its button and the
  // pane open.
  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  expect(within(pane()).queryByRole("group", { name: /Ignore/ })).toBeNull();
  expect(document.activeElement).toBe(ignore);
  expect(window.location.pathname).toBe("/issues/42");
  fireEvent.click(ignore);
  fireEvent.input(within(pane()).getByLabelText("Reason (optional)"), {
    target: { value: "Harmless" },
  });
  fireEvent.click(button("Ignore the pattern"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "The pattern is ignored from now on, and its issue is resolved.",
    );
  });
  expect(fetched.to("POST /api/issues/42/ignore")[0]?.body).toEqual({
    reason: "Harmless",
  });
});

test("Resolve posts, says so, and its toast offers Undo and a reason", async () => {
  const fetched = open(
    [
      { body: detail() },
      { body: detail({ status: "resolved", bucket: null }) },
    ],
    {
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
      "PUT /api/issues/42/fix": { body: {} },
      "POST /api/issues/42/reopen": { body: row() },
    },
  );
  await shown();
  fireEvent.click(button(/^Resolve/));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved.");
  });
  // Once resolved, the pane offers Reopen and nothing else to do to it.
  expect(
    await within(pane()).findByRole("button", { name: "Reopen" }),
  ).toBeInTheDocument();
  expect(pane().querySelector(".state")).toHaveTextContent("Resolved");
  expect(within(pane()).queryByRole("button", { name: /^Mute/ })).toBeNull();
  expect(within(pane()).queryByRole("button", { name: /Ignore/ })).toBeNull();
  fireEvent.click(
    within(toast()).getByRole("button", { name: "What fixed it?" }),
  );
  fireEvent.input(
    within(toast()).getByRole("textbox", { name: "What fixed it" }),
    {
      target: { value: "New battery" },
    },
  );
  fireEvent.click(within(toast()).getByRole("button", { name: "Keep note" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Note kept.");
  });
  expect(fetched.to("PUT /api/issues/42/fix")[0]?.body).toEqual({
    text: "New battery",
  });
});

const FIX = {
  resolved_ms: new Date(2026, 10, 8, 9, 0).getTime(),
  at_ms: new Date(2026, 10, 8, 9, 5).getTime(),
  text: "<b>Replaced</b> the disk.",
  returned_ms: null,
};
const RESOLVED = { status: "resolved", bucket: null, can_say_fix: true };

test("an issue you resolved asks what fixed it, and keeps it", async () => {
  const fetched = open(
    [{ body: detail(RESOLVED) }, { body: detail({ ...RESOLVED, fix: FIX }) }],
    { "PUT /api/issues/42/fix": { body: row() } },
  );
  await shown();
  const field = within(part("What fixed it")).getByRole("textbox");
  // Nothing is sent of an empty field.
  fireEvent.click(button("Keep note"));
  fireEvent.input(field, { target: { value: " New disk. " } });
  fireEvent.click(button("Keep note"));
  await waitFor(() => {
    expect(part("What fixed it").querySelector("q")).toHaveTextContent(
      "<b>Replaced</b> the disk.",
    );
  });
  expect(toast()).toHaveTextContent("Note kept.");
  expect(fetched.to("PUT /api/issues/42/fix").map((c) => c.body)).toEqual([
    { text: "New disk." },
  ]);
});

test("what fixed it can be changed and removed", async () => {
  const fetched = open(detail({ ...RESOLVED, fix: FIX }), {
    "PUT /api/issues/42/fix": { body: row() },
    "DELETE /api/issues/42/fix": { body: row() },
  });
  await shown();
  fireEvent.click(button("Change"));
  const field = within(part("What fixed it")).getByRole("textbox");
  expect(field).toHaveValue("<b>Replaced</b> the disk.");
  expect(field).toHaveFocus();
  fireEvent.click(button("Cancel"));
  fireEvent.click(button("Remove"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Note removed.");
  });
  expect(fetched.to("DELETE /api/issues/42/fix")).toHaveLength(1);
  expect(fetched.to("PUT /api/issues/42/fix")).toHaveLength(0);
});

test("an issue you resolved says whether it held", async () => {
  open(
    detail({
      ...RESOLVED,
      hold: {
        state: "holding",
        on: "logged",
        since_ms: Date.now() - 12 * H,
        read_ms: Date.now(),
        routine: null,
        runs: 0,
      },
    }),
  );
  await shown();
  expect(part("Did it hold")).toHaveTextContent(
    "Holding. Not seen for 12 hours, and app has logged since.",
  );
});

test("an issue the hub resolved does not ask", async () => {
  open(detail({ ...RESOLVED, can_say_fix: false }));
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "What fixed it" }),
  ).toBeNull();
});

test.each([
  [true, "Last time, 8 Nov."],
  [false, "On 8 Nov."],
])(
  "an issue that is back opens with what fixed it (last time: %s)",
  async (last_time, words) => {
    open(
      detail({
        assessment: VERDICT,
        last_fix: {
          ...FIX,
          returned_ms: FIX.resolved_ms + 23 * 24 * H + 5 * H,
          last_time,
        },
      }),
    );
    await shown();
    const note = pane().querySelector(".body > .iss-note") as HTMLElement;
    expect(note).toHaveTextContent(
      `${words} You wrote: <b>Replaced</b> the disk. It stayed away for 23 days.`,
    );
    // Before the assessment, which was made without it.
    expect(
      note.compareDocumentPosition(part("Assessment")) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  },
);

test("a resolved issue can be reopened from its pane", async () => {
  const fetched = open(detail({ status: "resolved", bucket: null }), {
    "POST /api/issues/42/reopen": { body: row() },
  });
  await shown();
  fireEvent.click(button("Reopen"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Reopened.");
  });
  expect(posts(fetched)).toEqual(["POST /api/issues/42/reopen"]);
});

test("an action the hub refuses says the hub's sentence and leaves the issue as it was", async () => {
  open(detail(), {
    "POST /api/issues/42/resolve": {
      status: 409,
      body: { detail: "The hub is restoring a copy." },
    },
  });
  await shown();
  fireEvent.click(button(/^Resolve/));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("1 failed: The hub is restoring a copy.");
  });
  expect(within(toast()).queryByRole("button", { name: "Undo" })).toBeNull();
  expect(button(/^Resolve/)).toBeInTheDocument();
});

test("once the button that was pressed has gone, the focus rests on the one in its place", async () => {
  open(
    [
      { body: detail() },
      { body: detail({ muted: true }) },
      { body: detail({ muted: true, status: "resolved", bucket: null }) },
    ],
    {
      "POST /api/issues/42/mute": { body: row({ muted: true }) },
      "POST /api/issues/42/resolve": {
        body: row({ muted: true, status: "resolved" }),
      },
    },
  );
  await shown();
  const mute = button(/^Mute for a day/);
  mute.focus();
  fireEvent.click(mute);
  // The focus is looked for once the page has painted what came back.
  await waitFor(() => {
    expect(document.activeElement).toBe(button("Unmute"));
  });
  await idle();
  // A refusal, or an action whose button stays, leaves the focus where it is.
  const resolve = button(/^Resolve/);
  resolve.focus();
  fireEvent.click(resolve);
  await idle();
  expect(document.activeElement).toBe(button("Reopen"));
});

test("the keys act on the pane's issue when no row holds the focus", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
  });
  await shown();
  await screen.findByRole("link", { name: "Device not responding" });
  fireEvent.keyDown(document.body, { key: "e" });
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/42/resolve"]);
  });
});

test("the assessment says what happened, the likely cause and the next step, then who assessed it", async () => {
  open(detail({ assessment: VERDICT }));
  await shown();
  const assessment = part("Assessment");
  expect(assessment.querySelector(".iss-h")).toHaveTextContent(
    "AssessmentAlert",
  );
  expect(
    [...assessment.querySelectorAll("dt")].map((dt) => dt.textContent),
  ).toEqual(["What happened", "Likely cause", "Next step"]);
  expect(assessment).toHaveTextContent("The hallway sensor stopped answering.");
  expect(assessment.querySelector("dd strong")).toHaveTextContent(
    "Replace the battery.",
  );
  expect(assessment.querySelector(".iss-who")).toHaveTextContent(
    "Assessed by example-model 11 Nov 14:05.",
  );
  expect(
    within(assessment).getByRole("button", { name: "Assess again" }),
  ).toBeInTheDocument();
});

test.each([
  [
    { ...VERDICT, by: "template" },
    "Written by Panoptes from a fixed template, since the model was not asked. 11 Nov 14:05.",
  ],
  [
    { ...VERDICT, by: "rule", note: "Health checks always alert." },
    "Decided by a rule. Health checks always alert.",
  ],
  [{ ...VERDICT, by: "owner" }, "Decided by your pin. 11 Nov 14:05."],
  [
    { ...VERDICT, by: "reused", note: "Ignored note." },
    "As example-model judged it the last two times. 11 Nov 14:05.",
  ],
  [
    { ...VERDICT, by: "fallback", note: null },
    "The assessment failed, so this was put in the digest.",
  ],
  [
    { ...VERDICT, note: "The model was asked twice." },
    "Assessed by example-model 11 Nov 14:05.The model was asked twice.",
  ],
  [{ ...VERDICT, model: null, at_ms: null }, "Assessed by the model."],
  [
    { ...VERDICT, given: { episodes: 3, facts: 1 } },
    "Assessed by example-model 11 Nov 14:05, with 3 earlier times and 1 fact to go by.",
  ],
  [
    { ...VERDICT, given: { episodes: 1, facts: 0 } },
    "Assessed by example-model 11 Nov 14:05, with 1 earlier time to go by.",
  ],
  [
    { ...VERDICT, at_ms: null, given: { episodes: 0, facts: 2 } },
    "Assessed by example-model, with 2 facts to go by.",
  ],
  [
    { ...VERDICT, given: { episodes: 0, facts: 0 } },
    "Assessed by example-model 11 Nov 14:05.",
  ],
  [{ ...VERDICT, given: null }, "Assessed by example-model 11 Nov 14:05."],
  // Only a model is given anything to go by.
  [
    { ...VERDICT, by: "owner", given: { episodes: 3, facts: 1 } },
    "Decided by your pin. 11 Nov 14:05.",
  ],
])("who decided it is said in the page's own words", async (verdict, words) => {
  open(detail({ assessment: verdict }));
  await shown();
  expect(part("Assessment").querySelector(".iss-who")).toHaveTextContent(words);
});

test("a verdict with no next step shows none, and a digest or noise verdict is named as the severities are", async () => {
  open(
    detail({
      severity: "ignore",
      assessment: { ...VERDICT, next_step: "   ", cause: "" },
    }),
  );
  await shown();
  const assessment = part("Assessment");
  expect(
    [...assessment.querySelectorAll("dt")].map((dt) => dt.textContent),
  ).toEqual(["What happened"]);
  expect(assessment.querySelector(".iss-h")).toHaveTextContent(
    "AssessmentNoise",
  );
});

test("an issue that changed since its assessment says so", async () => {
  open(detail({ severity: null, assessment: VERDICT }));
  await shown();
  expect(part("Assessment")).toHaveTextContent(
    "It changed since this assessment, which the next run will make again.",
  );
});

test("an issue not assessed yet says so and leads to the model's settings", async () => {
  open(detail({ severity: null }));
  await shown();
  const assessment = part("Assessment");
  expect(assessment).toHaveTextContent(
    "Not assessed yet. It is assessed when a run uses the model. See Model providers.",
  );
  expect(
    within(assessment).getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
  expect(
    within(assessment).getByRole("button", { name: "Assess now" }),
  ).toBeInTheDocument();
});

test("an unassessed issue its host's first read found says it is told in the first look", async () => {
  open(detail({ severity: null, baseline: true }));
  await shown();
  const assessment = part("Assessment");
  expect(assessment).toHaveTextContent(
    "Not assessed yet. It was there when Panoptes started watching, so it is told in the first look and never alerts unless it gets worse or comes back. It is assessed when a run uses the model. See Model providers.",
  );
  expect(
    within(assessment).getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
});

test("Assess now asks the hub, says it is assessing and shows what comes back", async () => {
  let answer: (reply: unknown) => void = () => {};
  const fetched = open(detail({ severity: null }), {
    "POST /api/issues/42/assess": {
      after: new Promise((resolve) => {
        answer = resolve;
      }),
      body: detail({ assessment: VERDICT }),
    },
  });
  await shown();
  fireEvent.click(button("Assess now"));
  expect(
    await within(pane()).findByRole("button", { name: "Assessing…" }),
  ).toHaveAttribute("aria-disabled", "true");
  answer(null);
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Assessed.");
  });
  expect(part("Assessment")).toHaveTextContent(
    "The hallway sensor stopped answering.",
  );
  expect(posts(fetched)).toEqual(["POST /api/issues/42/assess"]);
});

test("an assessment the hub refuses shows its sentence beside the button and keeps what was there", async () => {
  open(detail({ assessment: VERDICT }), {
    "POST /api/issues/42/assess": {
      status: 409,
      body: { detail: "The month's cap is spent." },
    },
  });
  await shown();
  fireEvent.click(button("Assess again"));
  expect(
    await within(part("Assessment")).findByRole("alert"),
  ).toHaveTextContent("The month's cap is spent.");
  expect(part("Assessment")).toHaveTextContent(
    "The hallway sensor stopped answering.",
  );
});

const MODEL_OFF = {
  state: "off",
  reason: "no_key",
  sentence: "The model is off: no API key is stored.",
  preset: null,
  model: null,
  priced: true,
  last_error: null,
};

test("without the model the button is disabled and says why, and under a dry run that nothing is sent", async () => {
  const fetched = open(detail({ severity: null, model: MODEL_OFF }), {
    "GET /api/issues/43": {
      body: detail({
        id: 43,
        severity: null,
        model: { ...MODEL_OFF, state: "dry_run", reason: "dry_run" },
      }),
    },
  });
  await shown();
  const assess = button("Assess now");
  expect(assess).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(assess);
  expect(part("Assessment")).toHaveTextContent(
    "The model is off: no API key is stored. Model providers",
  );
  window.history.replaceState(null, "", "/issues/43?tab=needs");
  window.dispatchEvent(new PopStateEvent("popstate"));
  await waitFor(() => {
    expect(part("Assessment")).toHaveTextContent(
      "Dry run is on, so Assess now sends nothing to the model. See Dry run.",
    );
  });
  expect(
    within(part("Assessment")).getByRole("link", { name: "Dry run" }),
  ).toHaveAttribute("href", "/settings/dry-run");
  expect(posts(fetched)).toEqual([]);
});

test("the suggestion is a button in the page's own words, with the model's reason", async () => {
  const fetched = open(
    detail({
      assessment: {
        ...VERDICT,
        action: "mute_week",
        action_reason: "It has gone on for days.",
      },
    }),
    { "POST /api/issues/42/mute": { body: row({ muted: true }) } },
  );
  await shown();
  const assessment = part("Assessment");
  expect(assessment).toHaveTextContent("Panoptes suggests");
  expect(assessment).toHaveTextContent("It has gone on for days.");
  fireEvent.click(
    within(assessment).getByRole("button", { name: /^Mute for a week/ }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted for a week.");
  });
  expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
    for_minutes: 10080,
  });
});

test("a suggestion to ignore asks the Ignore button's own question", async () => {
  const fetched = open(
    detail({ assessment: { ...VERDICT, action: "ignore_pattern" } }),
  );
  await shown();
  fireEvent.click(
    within(part("Assessment")).getByRole("button", {
      name: /^Ignore this pattern/,
    }),
  );
  expect(
    await within(pane()).findByRole("group", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
  expect(posts(fetched)).toEqual([]);
});

test("a fix offers the details for your agent, to copy or to read", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  open(
    detail({
      assessment: { ...VERDICT, action: "fix" },
      agent_details: "Issue: Device not responding\nHost: nas",
    }),
  );
  await shown();
  const assessment = part("Assessment");
  expect(assessment).toHaveTextContent(
    "Holds this issue's host and container names and sample log lines. It leaves Panoptes only when you paste it somewhere.",
  );
  expect(
    within(assessment).getByRole("textbox", { name: "Details for your agent" }),
  ).toHaveValue("Issue: Device not responding\nHost: nas");
  fireEvent.click(
    within(assessment).getByRole("button", {
      name: "Copy details for your agent",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Copied the details for your agent.");
  });
  expect(writeText).toHaveBeenCalledWith(
    "Issue: Device not responding\nHost: nas",
  );
});

test("a fix with no details has nothing to copy", async () => {
  open(detail({ assessment: { ...VERDICT, action: "fix" } }));
  await shown();
  expect(
    within(pane()).queryByRole("button", {
      name: "Copy details for your agent",
    }),
  ).toBeNull();
  expect(within(pane()).queryByRole("textbox", { name: /agent/ })).toBeNull();
});

test("the day is told against the usual rate, with what happened in it, and the month as cells", async () => {
  const now = Date.now();
  const hour = now - (now % H);
  const fetched = open(
    detail({
      alert_sent_ms: Date.now() - 50 * MIN,
      events: [
        { at_ms: Date.now() - 50 * MIN, type: "alert_sent", detail: {} },
        { at_ms: Date.now() - 4 * H, type: "muted", detail: {} },
      ],
    }),
    {
      "GET /api/issues/hours": {
        body: {
          first_hour_ms: hour - 700 * H,
          hours: 701,
          issues: [{ id: 42, seen: [700, 699, 698, 650] }],
        },
      },
    },
  );
  await shown();
  const activity = part("Seen, last 24 hours");
  const chart = within(activity).getByRole("img", {
    name: "Seen over the last 24 hours, by two hours: 8 in all, 5 in the last hour",
  });
  expect(chart.querySelectorAll("i.hot")).toHaveLength(1);
  const at = (ago: number) => {
    const time = new Date(now - ago);
    return `${String(time.getHours()).padStart(2, "0")}:00`;
  };
  expect(activity).toHaveTextContent(
    `5 in the last hour, against a usual about 2 an hour. Muted in the hour from ${at(4 * H)}. Image changed in the hour from ${at(2 * H)}. Alert sent in the hour from ${at(50 * MIN)}.`,
  );
  const month = await within(activity).findByRole("img", {
    name: "Last 30 days: seen on 2 of them",
  });
  expect(month.querySelectorAll("i")).toHaveLength(30);
  const read = fetched.calls.find((c) =>
    c.path.startsWith("/api/issues/hours"),
  );
  expect(read?.path).toMatch(/^\/api\/issues\/hours\?ids=42&hours=\d+$/);
});

test("without a usual rate it says so, and what is not a need stays on the ramp", async () => {
  open(detail({ baseline_per_hour: null, status: "open", bucket: "live" }));
  await shown();
  const activity = part("Seen, last 24 hours");
  expect(activity.querySelectorAll(".iss-hours .seen")).toHaveLength(1);
  expect(activity.querySelector(".hot, .red")).toBeNull();
  expect(activity).toHaveTextContent(
    "5 in the last hour. No usual rate is known yet.",
  );
});

test("the marks are the changes, the alert and what the owner did within the chart's hours, the latest four", () => {
  const first = new Date(2026, 11, 2, 16, 0).getTime();
  const issue = {
    hours: Array.from({ length: 24 }, (_, i) => ({
      hour_ms: first + i * H,
      count: 0,
    })),
    alert_sent_ms: first + 5 * H,
    changes: [
      { at_ms: first - H, kind: "updated", detail: {} },
      { at_ms: first + H, kind: "created", detail: {} },
      { at_ms: first + 2 * H + 1, kind: "updated", detail: {} },
    ],
    events: [
      { at_ms: first + 3 * H, type: "escalated", detail: {} },
      { at_ms: first + 6 * H, type: "resolved", detail: { by: "owner" } },
      { at_ms: first + 7 * H, type: "resolved", detail: { by: "pass" } },
      { at_ms: first + 8 * H, type: "pinned", detail: { pin: "digest" } },
      { at_ms: first + 23 * H + 59 * MIN, type: "unmuted", detail: {} },
      { at_ms: first + 24 * H, type: "muted", detail: {} },
    ],
  } as unknown as IssueDetail;
  expect(marksOf(issue)).toEqual([
    { at: 5, words: "Alert sent" },
    { at: 6, words: "Resolved" },
    { at: 8, words: "Severity set" },
    { at: 23, words: "Unmuted" },
  ]);
});

test("the lines are the samples kept, each with when and why, redactions marked, and can be copied", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  open(detail());
  await shown();
  const lines = part("Lines, redacted on the hub");
  expect(lines.querySelector(".iss-h")).toHaveTextContent("3 of 41 kept");
  expect(
    [...lines.querySelectorAll(".iss-lines > div > p")].map(
      (p) => p.textContent,
    ),
  ).toEqual([
    "3 Nov 09:12 First seen",
    "11 Nov 14:02 Recent",
    "11 Nov 14:02 Most recent",
  ]);
  expect(lines.querySelectorAll("pre")[1]).toHaveTextContent(
    "info: publish to the bridge, token [redacted] sent retrying",
  );
  expect(lines.querySelectorAll(".iss-redacted")).toHaveLength(1);
  expect(
    within(lines).getByRole("link", {
      name: "Read around these lines in Logs",
    }),
  ).toHaveAttribute("href", expect.stringMatching(/^\/logs\?stream=11&from=/));
  fireEvent.click(within(lines).getByRole("button", { name: "Copy" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Copied 4 sample lines");
  });
  expect(writeText).toHaveBeenCalledWith(
    "error: publish to 'hallway' failed\ninfo: publish to the bridge, token [redacted] sent\n  retrying\ninfo: retrying",
  );
});

test("a page that cannot copy says so, and one line is not plural", async () => {
  vi.stubGlobal("navigator", {
    clipboard: { writeText: () => Promise.reject(new Error("denied")) },
  });
  open(detail());
  await shown();
  fireEvent.click(
    within(part("Lines, redacted on the hub")).getByRole("button", {
      name: "Copy",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "This page cannot copy. Select the text and copy it yourself.",
    );
  });
});

test("the lines kept as it began are shown for each beginning, the line it began with marked", async () => {
  const began = new Date(2026, 10, 11, 14, 2).getTime();
  const earlier = new Date(2026, 10, 9, 8, 30).getTime();
  open(
    detail({
      windows: [
        {
          onset_ms: began,
          trigger: 1,
          lines: [
            { at_ms: began - 1_000, text: "info: pool full, token [redacted]" },
            { at_ms: began, text: "error: <b>db</b> down" },
            { at_ms: began + 1_000, text: "info: exit" },
          ],
        },
        {
          onset_ms: earlier,
          trigger: 0,
          lines: [{ at_ms: earlier, text: "error: db down" }],
        },
      ],
    }),
  );
  await shown();
  const kept = part("Lines kept as it began");
  const summaries = Array.from(kept.querySelectorAll("summary")).map(
    (s) => s.textContent,
  );
  expect(summaries).toEqual([
    `Began ${clock(began)}, 3 lines`,
    `Began ${clock(earlier)}, 1 line`,
  ]);
  const first = kept.querySelector("details");
  expect(first?.open).toBe(true);
  expect(kept.querySelectorAll("details")[1]?.open).toBe(false);
  // Log text is text, and the line it began with is marked.
  const marked = within(kept).getByText("error: <b>db</b> down");
  expect(marked.closest("[data-began]")).not.toBeNull();
  expect(kept.querySelector("b")).toBeNull();
  expect(within(kept).getByText("[redacted]")).toHaveClass("iss-redacted");
});

test("an issue with nothing kept as it began has no such section", async () => {
  open(detail());
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Lines kept as it began" }),
  ).toBeNull();
});

test("what changed just before it began is listed, the most likely first, in plain words", async () => {
  const began = new Date(2026, 10, 11, 14, 2).getTime();
  open(
    detail({
      linked_changes: [
        {
          at_ms: began - 40 * MIN,
          before_ms: 40 * MIN,
          kind: "image_changed",
          relation: "stream",
          host: { id: 1, name: "nas" },
          stream: { id: 11, name: "app" },
          detail: { image: "example/<b>app</b>:2" },
        },
        {
          at_ms: began - 12 * MIN,
          before_ms: 12 * MIN,
          kind: "created",
          relation: "host",
          host: { id: 1, name: "nas" },
          stream: { id: 12, name: "db" },
          detail: {},
        },
        {
          at_ms: began - 3 * MIN,
          before_ms: 3 * MIN,
          kind: "host_back",
          relation: "named",
          host: { id: 3, name: "gateway" },
          stream: null,
          detail: { minutes_out: "25" },
        },
      ],
    }),
  );
  await shown();
  const linked = part("Changed before this began");
  const items = Array.from(linked.querySelectorAll("li")).map(
    (li) => li.textContent,
  );
  expect(items).toEqual([
    "40 min before, this serviceImage changedexample/<b>app</b>:2",
    "12 min before, db on this hostStarted as a new container",
    "3 min before, gateway, which its lines nameBack after 25 min out of reach",
  ]);
  expect(linked.querySelector("b")).toBeNull();
});

test("an issue with nothing changed before it has no such section", async () => {
  open(detail());
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Changed before this began" }),
  ).toBeNull();
});

test("an issue that began during a spike says how far beyond usual and what grew, as text", async () => {
  const start = new Date(2026, 10, 11, 13, 0).getTime();
  open(
    detail({
      spike: {
        start_ms: start,
        end_ms: null,
        lines: 4000,
        usual: 40,
        times_usual: 100,
        top: [
          { count: 3500, times_usual: 90, example: "warn: <b>retry</b>" },
          { count: 400, times_usual: null, example: "error: new thing" },
        ],
      },
    }),
  );
  await shown();
  const spike = part("Began during a spike");
  expect(spike).toHaveTextContent(
    `app was logging 100 times its usual hour: 4,000 lines against about 40, from ${clock(start)}, and still is.`,
  );
  const rows = Array.from(spike.querySelectorAll("li")).map(
    (li) => li.textContent,
  );
  expect(rows).toEqual([
    "3,500, 90 times its usualwarn: <b>retry</b>",
    "400, newerror: new thing",
  ]);
  expect(spike.querySelector("b")).toBeNull();
});

test("an issue that began outside a spike has no such section", async () => {
  open(detail({ spike: null }));
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Began during a spike" }),
  ).toBeNull();
});

test("an issue with no samples says none were kept and offers nothing to copy", async () => {
  open(detail({ samples: [] }));
  await shown();
  const lines = part("Lines, redacted on the hub");
  expect(lines).toHaveTextContent("No lines were kept.");
  expect(within(lines).queryByRole("button", { name: "Copy" })).toBeNull();
  expect(
    within(pane()).queryByRole("link", { name: "Surrounding logs" }),
  ).toBeNull();
});

test("the history says what happened in the page's words, with the owner's reason and an assistant's note as text", async () => {
  open(
    detail({
      events: [
        {
          at_ms: new Date(2026, 11, 3, 14, 0).getTime(),
          type: "acknowledged",
          detail: { name: "<b>desk</b>" },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 50).getTime(),
          type: "noted",
          detail: { name: "", text: "<i>Checked the radio</i>" },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 40).getTime(),
          type: "resolved",
          detail: { by: "owner", reason: "<u>New battery</u>" },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 30).getTime(),
          type: "muted",
          detail: { until_ms: new Date(2026, 11, 3, 18, 0).getTime() },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 20).getTime(),
          type: "muted",
          detail: { until_ms: Number.MAX_SAFE_INTEGER },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 10).getTime(),
          type: "pinned",
          detail: { pin: "ignore" },
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 5).getTime(),
          type: "pinned",
          detail: {},
        },
        {
          at_ms: new Date(2026, 11, 3, 13, 0).getTime(),
          type: "alert_sent",
          detail: {},
        },
        {
          at_ms: new Date(2026, 11, 3, 12, 0).getTime(),
          type: "resolved",
          detail: {},
        },
      ],
    }),
  );
  await shown();
  expect(
    within(part("History"))
      .getAllByRole("listitem")
      .map((li) => li.textContent),
  ).toEqual([
    "14:00Acknowledged through <b>desk</b>",
    "13:50Noted through an assistant<i>Checked the radio</i>",
    "13:40Marked resolved<u>New battery</u>",
    "13:30Muted until 18:00",
    "13:20Muted until you unmute",
    "13:10Pinned to Noise",
    "13:05Unpinned",
    "13:00Alert sent",
    "12:00Resolved",
  ]);
  expect(part("History").querySelector("b, i, u")).toBeNull();
});

test("an issue nothing has happened to says so", async () => {
  open(detail({ events: [] }));
  await shown();
  expect(part("History")).toHaveTextContent(
    "Nothing has happened to this issue yet.",
  );
});

test("the details name the host and the service, and say every figure", async () => {
  open(detail());
  await shown();
  const details = part("Details");
  expect(within(details).getByRole("link", { name: "nas" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );
  expect(within(details).getByRole("link", { name: "app" })).toHaveAttribute(
    "href",
    "/hosts/1/services/11",
  );
  const said = [...details.querySelectorAll("dt")].map((dt, at) => [
    dt.textContent,
    details.querySelectorAll("dd")[at]?.textContent,
  ]);
  expect(said.slice(0, 11)).toEqual([
    ["Host", "nas"],
    ["Service", "app"],
    ["Status", "Worse"],
    ["Kind", "Log pattern"],
    ["Level", "Error"],
    ["Occurrences", "41"],
    ["Usual rate", "about 2 an hour"],
    ["First logged", "3 Nov 09:12"],
    ["Last logged", "11 Nov 14:02"],
    ["First seen", "3 Nov 09:12"],
    ["Last seen", clock(Date.now() - 3 * MIN)],
  ]);
});

test("an observation counts its episodes and says how long they held", async () => {
  open(
    detail({
      kind: "observation",
      level: null,
      stream: null,
      count: 9,
      samples: [{ at_ms: Date.now() - MIN, slot: "first", text: "Offline." }],
      hours: [],
      episodes: {
        day: {
          times: 9,
          longest_ms: 40 * MIN,
          held_ms: 130 * MIN,
          ongoing: true,
        },
        week: { times: 0, longest_ms: 0, held_ms: 0, ongoing: false },
      },
    }),
  );
  const here = await shown();
  expect(here).toHaveTextContent("9 episodes in all");
  expect(part("Lines, redacted on the hub")).toHaveTextContent("1 kept");
  const details = part("Details");
  const said = [...details.querySelectorAll("dt")].map((dt, at) => [
    dt.textContent,
    details.querySelectorAll("dd")[at]?.textContent,
  ]);
  expect(said).toContainEqual(["Episodes", "9"]);
  expect(said).toContainEqual([
    "Last 24 hours",
    "9 times, the longest 40 min, 2 h in all, going on now",
  ]);
  expect(said).toContainEqual(["Last 7 days", "None"]);
  expect(said.map(([dt]) => dt)).not.toContain("Occurrences");
});

test("a quieter severity shows what is known first, and Cancel puts the choice back", async () => {
  const fetched = open(detail(), {
    "GET /api/issues/42/evidence": {
      body: { ...EVIDENCE, alerts: { times: 3, latest_ms: Date.now() } },
    },
  });
  await shown();
  const own = within(pane()).getByLabelText<HTMLSelectElement>(
    "Severity for this issue",
  );
  own.focus();
  fireEvent.change(own, { target: { value: "digest" } });
  const question = screen.getByRole("group", {
    name: "Pin this issue to Digest only?",
  });
  expect(
    await within(question).findByText(/^It alerted 3 times, last on/),
  ).toBeInTheDocument();
  expect(own.value).toBe("digest");
  fireEvent.click(within(question).getByRole("button", { name: "Cancel" }));
  expect(own.value).toBe("");
  expect(own).toHaveFocus();
  // Choosing what is already in force takes the question back too.
  fireEvent.change(own, { target: { value: "ignore" } });
  fireEvent.change(own, { target: { value: "" } });
  expect(screen.queryByRole("group", { name: /^Pin this issue/ })).toBeNull();
  expect(posts(fetched)).toEqual([]);
});

test("the ignore question shows what is known, and what it asks the model is in the conversation below", async () => {
  const thread = {
    id: 1,
    model: "synthetic-model",
    privacy: "standard",
    member_ids: [42],
    created_ms: Date.now(),
    updated_ms: Date.now(),
    closed_ms: null,
    questions_used: 1,
    questions_left: 11,
    cost_micro: 0,
    sent: "{}",
    turns: [
      { id: 1, role: "owner", text: "Asked.", at_ms: Date.now() },
      { id: 2, role: "model", text: "The pool is full.", at_ms: Date.now() },
    ],
  };
  const answered = { ...CONVERSATION, thread };
  open(detail(), {
    "GET /api/issues/42/evidence": {
      body: { ...EVIDENCE, fix_noted: true, questions_left: 12 },
    },
    "GET /api/issues/42/conversation": [
      { body: CONVERSATION },
      { body: answered },
    ],
    "POST /api/issues/42/conversation": { body: { ...answered, logs: "sent" } },
  });
  await shown();
  fireEvent.click(rarer(/^Ignore this pattern/));
  const question = screen.getByRole("group", { name: "Ignore this pattern?" });
  expect(
    await within(question).findByText("You wrote down what fixed it before."),
  ).toBeInTheDocument();
  fireEvent.click(
    within(question).getByRole("button", { name: /^Ask the model/ }),
  );
  expect(
    await within(question).findByText("The pool is full."),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(within(pane()).getAllByText("The pool is full.")).toHaveLength(2);
  });
});

test("the two severity choices say what each applies to, and each asks the hub and says so", async () => {
  // The issue as the hub reads it back, once the first choice is in.
  const fetched = open(
    [{ body: detail() }, { body: detail({ pin: "alert" }) }],
    {
      "POST /api/issues/42/pin": { body: row({ pin: "alert" }) },
      "POST /api/streams/11/pin": { body: {} },
    },
  );
  await shown();
  const own = within(pane()).getByLabelText("Severity for this issue");
  const stream = within(pane()).getByLabelText(
    "Severity for everything on app",
  );
  expect(
    within(own)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["As assessed", "Always alert", "Digest only", "Noise"]);
  expect(stream).toHaveAccessibleDescription(
    "The issue's own choice wins over the service's.",
  );
  fireEvent.change(own, { target: { value: "alert" } });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Always alert.");
  });
  expect(fetched.to("POST /api/issues/42/pin")[0]?.body).toEqual({
    pin: "alert",
  });
  await idle();
  fireEvent.change(stream, { target: { value: "ignore" } });
  // A choice that tells the owner less is asked about first.
  expect(fetched.to("POST /api/streams/11/pin")).toHaveLength(0);
  fireEvent.click(button("Pin it"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pinned to Noise.");
  });
  expect(fetched.to("POST /api/streams/11/pin")[0]?.body).toEqual({
    pin: "ignore",
  });
  await idle();
  fireEvent.change(own, { target: { value: "" } });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Pin removed.");
  });
  expect(fetched.to("POST /api/issues/42/pin")[1]?.body).toEqual({ pin: null });
});

test("a stream's severity set from a suggestion says so, and one the model suggests is marked", async () => {
  open(
    detail({
      stream_pin: "digest",
      stream_pin_origin: "suggestion",
      assessment: { ...VERDICT, action: "pin_digest" },
    }),
  );
  await shown();
  expect(
    within(pane()).getByLabelText("Severity for everything on app"),
  ).toHaveAccessibleDescription(
    "The issue's own choice wins over the service's. Set from a suggestion you accepted. It applies to log issues only: container and host problems keep their own severity.",
  );
  expect(
    within(pane()).getByLabelText("Severity for this issue"),
  ).toHaveAccessibleDescription("Panoptes suggests a choice here.");
});

test("a severity the hub refuses goes back and says why", async () => {
  const refused = holding({
    status: 422,
    body: { detail: "A hard rule cannot be set to Noise." },
  });
  const fetched = open(detail(), { "POST /api/issues/42/pin": refused.reply });
  await shown();
  const own = within(pane()).getByLabelText<HTMLSelectElement>(
    "Severity for this issue",
  );
  fireEvent.change(own, { target: { value: "ignore" } });
  fireEvent.click(button("Pin it"));
  expect(own.value).toBe("ignore");
  refused.release();
  await waitFor(() => {
    expect(toast()).toHaveTextContent("A hard rule cannot be set to Noise.");
  });
  expect(own.value).toBe("");
  expect(fetched.to("POST /api/issues/42/pin")).toHaveLength(1);
});

const OTHERS = [1, 2, 3, 4, 5, 6].map((n) =>
  row({
    id: 100 + n,
    title: `other pattern ${String(n)}`,
    summary: n === 1 ? null : `Another sensor, number ${String(n)}`,
    topic: "Sensors offline",
    status: "open",
    bucket: "live",
    source: { id: n === 1 ? 1 : 2, name: n === 1 ? "nas" : "attic" },
    stream: { id: 30 + n, name: `svc-${String(n)}` },
    count: n,
  }),
);

test("an issue with a topic lists the others that share it, five of them, and leads to the rest", async () => {
  open(
    detail({ topic: "Sensors offline", related: 6, related_issues: OTHERS }),
  );
  await shown("Sensors offline");
  const related = part("Related issues");
  expect(related.querySelector(".iss-h")).toHaveTextContent(
    "Related issuesSensors offline",
  );
  const links = within(related).getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual([
    "other pattern 1",
    "Another sensor, number 2",
    "Another sensor, number 3",
    "Another sensor, number 4",
    "Another sensor, number 5",
    "Show all 6",
  ]);
  expect(links[1]).toHaveAttribute("href", "/issues/102?tab=needs");
  expect(links[5]).toHaveAttribute("href", "/issues?topic=Sensors+offline");
  expect(related.querySelector("li")).toHaveTextContent(
    "other pattern 1Ongoing svc-1 on nas",
  );
  expect(within(related).queryByRole("group")).toBeNull();
  // Where the list does not hold the problem, its patterns are the related
  // issues on its own host.
  expect(
    within(part("Patterns in this problem"))
      .getAllByRole("link")
      .map((a) => a.textContent),
  ).toEqual(["Device not responding", "other pattern 1"]);
});

test("a resolved issue offers to resolve its related ones too, and does only when asked", async () => {
  const two = OTHERS.slice(0, 2);
  const fetched = open(
    detail({
      status: "resolved",
      bucket: null,
      topic: "Sensors offline",
      related: 2,
      related_issues: two,
    }),
    {
      "POST /api/issues/101/resolve": {
        body: { ...two[0], status: "resolved" },
      },
      "POST /api/issues/102/resolve": {
        body: { ...two[1], status: "resolved" },
      },
    },
  );
  await shown("Sensors offline");
  const offer = within(part("Related issues")).getByRole("group", {
    name: "Related issues still open",
  });
  expect(offer).toHaveTextContent("2 related issues are still open.");
  expect(
    within(offer).getByRole("link", { name: "Show them" }),
  ).toHaveAttribute("href", "/issues?topic=Sensors+offline");
  expect(posts(fetched)).toEqual([]);
  fireEvent.click(
    within(offer).getByRole("button", { name: "Resolve them too" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 2.");
  });
  expect(posts(fetched)).toEqual([
    "POST /api/issues/101/resolve",
    "POST /api/issues/102/resolve",
  ]);
});

test("an issue with no topic has no related issues and no patterns", async () => {
  open(detail());
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Related issues" }),
  ).toBeNull();
  expect(
    within(pane()).queryByRole("region", { name: "Patterns in this problem" }),
  ).toBeNull();
});

const BACKUP = row({
  id: 43,
  title: "backup failed",
  topic: "The nightly backup failed",
  status: "new",
  stream: { id: 12, name: "backup" },
  first_seen_ms: new Date(2026, 11, 3, 14, 52).getTime(),
  last_day: Array.from({ length: 24 }, (_, i) => (i > 21 ? 3 : 0)),
});

function story(): Body {
  const first = row({
    story: { id: 5, shown: 2, title: "The sensor and its backup" },
  });
  return {
    id: 5,
    title: "The sensor went and the backup failed",
    hub_title: "2 issues began together on nas",
    cause: "The backup waits for the sensor.",
    began_ms: new Date(2026, 11, 3, 14, 50).getTime(),
    group: "needs",
    hosts: ["nas"],
    rule: {
      together: 2,
      together_ids: [42, 43],
      within_ms: 2 * MIN,
      began_ms: new Date(2026, 11, 3, 14, 50).getTime(),
      hosts: ["nas"],
      named: null,
      late: [],
    },
    resolved_ms: null,
    members: [
      { issue_id: 42, shown: true, issue: first },
      { issue_id: 43, shown: true, issue: BACKUP },
      { issue_id: 44, shown: false, issue: row({ id: 44, bucket: "aside" }) },
    ],
  };
}

test("an issue that began with others says so, with the story's words and each of them", async () => {
  const fetched = open(
    detail({ story: { id: 5, shown: 2, title: "The sensor and its backup" } }),
    {
      "GET /api/stories/5": { body: story() },
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
      "POST /api/issues/43/resolve": {
        body: { ...BACKUP, status: "resolved" },
      },
    },
  );
  await shown();
  const together = await within(pane()).findByRole("region", {
    name: "Began together",
  });
  expect(together).toHaveTextContent(
    "The sensor went and the backup failed. These two began within 2 minutes of each other today at 14:50, on nas. The backup waits for the sensor.",
  );
  const members = within(together).getAllByRole("link");
  expect(members.map((a) => a.textContent)).toEqual([
    "Device not respondingapp on nas, since 3 Nov 09:12",
    "The nightly backup failedbackup on nas, since 14:52",
  ]);
  expect(members[0]).toHaveAttribute("aria-current", "true");
  expect(members[1]).toHaveAttribute("href", "/issues/43?tab=needs");
  expect(
    within(together).getByRole("img", {
      name: "The nightly backup failed, last 12 hours",
    }),
  ).toBeInTheDocument();
  fireEvent.click(
    within(together).getByRole("button", { name: "Resolve all 2" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 2.");
  });
  expect(posts(fetched)).toEqual([
    "POST /api/issues/42/resolve",
    "POST /api/issues/43/resolve",
  ]);
});

test("the assessment comes before the story the issue is part of", async () => {
  open(detail({ story: { id: 5, shown: 2, title: "The sensor" } }), {
    "GET /api/stories/5": { body: story() },
  });
  await shown();
  await within(pane()).findByRole("region", { name: "Began together" });
  const names = within(pane())
    .getAllByRole("heading", { level: 3 })
    .map((heading) => heading.textContent);
  expect(names.slice(0, 3)).toEqual([
    "Assessment",
    "Seen, last 24 hours",
    "Began together",
  ]);
});

test("a story whose issues only began together claims no cause", async () => {
  open(
    detail({ story: { id: 5, shown: 2, title: "The sensor and its backup" } }),
    {
      "GET /api/stories/5": {
        body: {
          ...story(),
          title: "The sensor and the backup on nas",
          cause: null,
          link: "related",
          evidence: null,
        },
      },
    },
  );
  await shown();
  const together = await within(pane()).findByRole("region", {
    name: "Began together",
  });
  expect(together).toHaveTextContent(
    "The sensor and the backup on nas. These two began within 2 minutes of each other today at 14:50, on nas. Nothing shows that one caused another.",
  );
});

test("the issue's parts wait for its story, and are drawn together once it lands", async () => {
  let land: (value: unknown) => void = () => undefined;
  const late = new Promise((resolve) => {
    land = resolve;
  });
  open(
    detail({ story: { id: 5, shown: 2, title: "The sensor and its backup" } }),
    { "GET /api/stories/5": { body: story(), after: late } },
  );
  await screen.findByRole("heading", {
    level: 2,
    name: "Device not responding",
  });
  // The issue is read, but the story that is drawn above its activity is
  // not: nothing is drawn that it would push down.
  await waitFor(() => {
    expect(
      within(pane()).queryByRole("region", { name: "Seen, last 24 hours" }),
    ).toBeNull();
  });
  expect(pane().querySelector(".iss-wait")).not.toBeNull();
  land(undefined);
  await shown();
  expect(part("Began together")).toBeInTheDocument();
  expect(part("Seen, last 24 hours")).toBeInTheDocument();
});

test("the member a story most likely began with comes first, saying why to look there", async () => {
  open(
    detail({ story: { id: 5, shown: 2, title: "The sensor and its backup" } }),
    {
      "GET /api/stories/5": {
        body: { ...story(), cause_issue_id: 43, cause_by: "depended_on" },
      },
    },
  );
  await shown();
  const together = await within(pane()).findByRole("region", {
    name: "Began together",
  });
  const members = within(together).getAllByRole("link");
  expect(members.map((a) => a.textContent)).toEqual([
    "The nightly backup failedbackup on nas, since 14:52",
    "Device not respondingapp on nas, since 3 Nov 09:12",
  ]);
  expect(together).toHaveTextContent(
    "Look here first: the other hosts depend on this one.",
  );
});

test("an unknown issue says there is none, and Close goes to the list", async () => {
  open({ status: 404, body: { detail: "No such issue." } });
  expect(
    await screen.findByRole("heading", { level: 2, name: "No such issue" }),
  ).toBeInTheDocument();
  expect(pane()).toHaveTextContent("There is no issue at this address.");
  fireEvent.click(button(/^Close/));
  await waitFor(() => {
    expect(window.location.pathname + window.location.search).toBe(
      "/issues?tab=needs",
    );
  });
});

test("an issue the hub cannot read says so and can be read again", async () => {
  open([
    { status: 500, body: { detail: "The database is busy." } },
    { body: detail() },
  ]);
  await screen.findByRole("heading", { level: 2, name: "Issue" });
  expect(await within(pane()).findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  fireEvent.click(button("Try again"));
  await shown();
});

test("hostile text from the hub is shown as text", async () => {
  open(
    detail({
      title: "<img src=x onerror=alert(1)>",
      topic: "<b>bold</b>",
      source: { id: 1, name: "<u>nas</u>" },
      stream: { id: 11, name: "<s>app</s>" },
      samples: [{ at_ms: NEWEST, slot: "recent", text: "<script>x</script>" }],
      assessment: {
        ...VERDICT,
        summary: "<i>summary</i>",
        cause: "<em>cause</em>",
        next_step: "<a href=x>next</a>",
        action: "mute_day",
        action_reason: "<b>why</b>",
      },
    }),
  );
  const here = await shown("<b>bold</b>");
  expect(here).toHaveTextContent("<s>app</s> on <u>nas</u>");
  expect(here).toHaveTextContent("<i>summary</i>");
  expect(here).toHaveTextContent("<script>x</script>");
  expect(here).toHaveTextContent("Updated from 2026.1.2 to <b>2026.2.0</b>");
  expect(
    here.querySelector("img, script, u, s, em, dd i, .iss-assess a, p b, h2 b"),
  ).toBeNull();
});

test("the pane carries no class of the pages before it", async () => {
  open(detail({ assessment: VERDICT }));
  const here = await shown();
  const old =
    /^(il|it|lrow|lopen|review)-|^(menu|confirm|surface|page-head|pill|fact|code|facts|history|changes|related|assess|field|hint|error)$/;
  const carried = [...here.querySelectorAll("[class]")].flatMap((el) =>
    [...el.classList].filter((name) => old.test(name)),
  );
  expect(carried).toEqual([]);
});

const DAY = 24 * H;

function earlierTime(at: number, overrides: Body = {}): Body {
  return {
    began_ms: at,
    ended_ms: at + 3 * H + 40 * MIN,
    alerted: true,
    muted: true,
    ignored: false,
    by_owner: false,
    ...overrides,
  };
}

function before(overrides: Body = {}): Body {
  const first = new Date(2026, 10, 1, 8, 0).getTime();
  return {
    episodes: 3,
    alerted: 3,
    muted: 3,
    ignored: 0,
    resolved_by_owner: 0,
    cleared_alone: 3,
    usual_minutes: 340,
    this_time_minutes: 20,
    latest: [
      earlierTime(first),
      earlierTime(first + 3 * DAY, { ended_ms: first + 3 * DAY + 50 * MIN }),
      earlierTime(first + 5 * DAY),
    ],
    ...overrides,
  };
}

test("an earlier time tells what fixed it then", async () => {
  const at = new Date(2026, 10, 1, 8, 0).getTime();
  open(
    detail({
      before: before({
        latest: [
          earlierTime(at),
          earlierTime(at + DAY, { by_owner: true, fix: "New disk." }),
        ],
      }),
    }),
  );
  await shown();
  const items = within(part("Seen before")).getAllByRole("listitem");
  expect(items.map((li) => li.querySelector("q")?.textContent)).toEqual([
    undefined,
    "New disk.",
  ]);
});

test("an issue seen once has no section for earlier times", async () => {
  open(detail({ assessment: VERDICT, before: null }));
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Seen before" }),
  ).toBeNull();
});

test("a hub from before earlier times were read shows none", async () => {
  open(detail({ assessment: VERDICT }));
  await shown();
  expect(
    within(pane()).queryByRole("region", { name: "Seen before" }),
  ).toBeNull();
});

test("the earlier times are listed with what happened each time, after the assessment", async () => {
  open(detail({ assessment: VERDICT, before: before() }));
  await shown();
  const seen = part("Seen before");
  expect(seen.querySelector(".iss-h")).toHaveTextContent(
    "Seen before3 times, usually for 5 h",
  );
  expect(
    [...seen.querySelectorAll("li")].map((item) => item.textContent),
  ).toEqual([
    "1 NovAlerted. You muted it. Stopped by itself after 3 h.",
    "4 NovAlerted. You muted it. Stopped by itself after 50 min.",
    "6 NovAlerted. You muted it. Stopped by itself after 3 h.",
  ]);
  const regions = within(pane())
    .getAllByRole("region")
    .map((region) => region.getAttribute("aria-labelledby"))
    .map((id) => (id === null ? "" : document.getElementById(id)?.textContent));
  expect(regions.slice(0, 3)).toEqual([
    "Assessment",
    "Seen, last 24 hours",
    "Seen before",
  ]);
});

test.each([
  [
    { alerted: false, muted: false },
    "Not alerted. Stopped by itself after 3 h.",
  ],
  [{ muted: false, by_owner: true }, "Alerted. You resolved it after 3 h."],
  [{ muted: false, ignored: true }, "Alerted. You ignored it after 3 h."],
  [
    { muted: true, ignored: true },
    "Alerted. You muted it. You ignored it after 3 h.",
  ],
  [
    { alerted: false, muted: true, by_owner: true },
    "Not alerted. You muted it. You resolved it after 3 h.",
  ],
])("an earlier time says what happened in it", async (flags, words) => {
  const at = new Date(2026, 10, 1, 8, 0).getTime();
  open(
    detail({
      before: before({ episodes: 1, latest: [earlierTime(at, flags)] }),
    }),
  );
  await shown();
  expect(part("Seen before").querySelector("li div")).toHaveTextContent(words);
});

test("one earlier time is said as once, and more than are listed says so", async () => {
  const at = new Date(2026, 10, 1, 8, 0).getTime();
  open(
    detail({
      before: before({
        episodes: 1,
        usual_minutes: 50,
        latest: [earlierTime(at)],
      }),
    }),
  );
  await shown();
  expect(part("Seen before").querySelector(".iss-h")).toHaveTextContent(
    "Seen beforeonce, for 50 min",
  );
  expect(part("Seen before")).not.toHaveTextContent("are listed");
  cleanup();
  // Another session, whose pane does not draw the answer kept by this one.
  forgetKept();
  open(detail({ before: before({ episodes: 12 }) }));
  await shown();
  expect(part("Seen before")).toHaveTextContent(
    "The latest 3 of 12 are listed.",
  );
});

test.each([
  [
    { ...VERDICT, given: { episodes: 3, facts: 0 } },
    "The model was given the counts of 3 earlier times when it assessed this.",
  ],
  [
    { ...VERDICT, given: { episodes: 1, facts: 0 } },
    "The model was given the counts of 1 earlier time when it assessed this.",
  ],
  [
    { ...VERDICT, given: { episodes: 0, facts: 2 } },
    "The model had no earlier time to go by when it assessed this. It is given them the next time.",
  ],
  [
    VERDICT,
    "The model had no earlier time to go by when it assessed this. It is given them the next time.",
  ],
])(
  "says whether the model was given the earlier times",
  async (verdict, words) => {
    open(detail({ assessment: verdict, before: before() }));
    await shown();
    expect(part("Seen before").querySelector(".iss-w")).toHaveTextContent(
      words,
    );
  },
);

test("says nothing of the model where no model assessed the issue", async () => {
  open(
    detail({ assessment: { ...VERDICT, by: "template" }, before: before() }),
  );
  await shown();
  expect(part("Seen before")).not.toHaveTextContent("The model");
  cleanup();
  open(detail({ assessment: null, before: before() }));
  await shown();
  expect(part("Seen before")).not.toHaveTextContent("The model");
});

test("a stream's severity that Panoptes set on trial says so and where to keep or undo it", async () => {
  open(detail({ stream_pin: "digest", stream_pin_origin: "trial" }));
  await shown();
  expect(
    within(pane()).getByLabelText("Severity for everything on app"),
  ).toHaveAccessibleDescription(
    "The issue's own choice wins over the service's. Set by Panoptes on trial: it applies to log issues only, lets go of one that gets worse, and is taken back if the service does. You can keep or undo it under Tuning.",
  );
});

// A window as narrow as a phone's.
function onPhone() {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 820px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
}

test("on a phone too the rarer actions wait behind More, over the bar", async () => {
  onPhone();
  open(detail());
  await shown();
  expect(
    within(pane()).queryByRole("button", { name: /^Ignore this pattern/ }),
  ).not.toBeInTheDocument();
  const sheet = rarer(/^Ignore this pattern/).closest("[role=group]");
  expect(sheet).toHaveAccessibleName("More actions");
  expect(sheet?.previousElementSibling).toHaveClass("actionbar");
  fireEvent.click(button("More actions"));
  expect(
    within(pane()).queryByRole("group", { name: "More actions" }),
  ).toBeNull();
});

test("Check now asks for a pass and says what it found of the issue, on a phone too", async () => {
  onPhone();
  let count = 41;
  let ended: number | null = null;
  const fetched = open(detail(), {
    "GET /api/issues/42/check": () => {
      const body = {
        state: ended === null ? "waiting" : "seen",
        ended_ms: ended,
        count,
      };
      return { body };
    },
    "POST /api/passes": () => {
      count = 44;
      ended = Date.now();
      return { status: 202, body: { at_ms: 1234 } };
    },
  });
  await shown();
  const before = fetched.to("GET /api/issues/42").length;
  fireEvent.click(rarer("Check now"));
  expect(button("Checking…")).toHaveAttribute("aria-disabled", "true");
  await waitFor(
    () => {
      expect(pane().querySelector(".iss-checked")).toHaveTextContent(
        /^Checked at \d\d:\d\d\. Seen 3 more times since the last read\.$/,
      );
    },
    { timeout: 4_000 },
  );
  expect(button("Check now")).toBeInTheDocument();
  expect(button("More actions")).toBeInTheDocument();
  expect(fetched.to("GET /api/issues/42").length).toBeGreaterThan(before);
  expect(fetched.to("GET /api/issues/42/check?since_ms=1234")).toHaveLength(1);
});

test("a check the hub refuses says why beside the button", async () => {
  open(detail({ status: "resolved", bucket: null }), {
    "GET /api/issues/42/check": {
      body: { state: "seen", ended_ms: 1, count: 41 },
    },
    "POST /api/passes": {
      status: 409,
      body: { detail: "Try again in a minute." },
    },
  });
  await shown();
  fireEvent.click(rarer("Check now"));
  await waitFor(() => {
    expect(pane().querySelector(".iss-checked")).toHaveTextContent(
      "Try again in a minute.",
    );
  });
  expect(button("Check now")).toBeInTheDocument();
});

test("a mute takes a why at one tap, which a second tap takes back", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/mute": { body: row({ muted: true }) },
  });
  await shown();
  fireEvent.click(rarer("Mute for another length…"));
  const why = within(pane()).getByRole("group", { name: "Why" });
  const noise = within(why).getByRole("button", { name: "Noise" });
  const fix = within(why).getByRole("button", { name: "I know, will fix" });
  expect(noise).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(noise);
  expect(noise).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(noise);
  expect(noise).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(noise);
  fireEvent.click(fix);
  expect(noise).toHaveAttribute("aria-pressed", "false");
  expect(fix).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(pane()).getByRole("button", { name: "1 week" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
      for_minutes: 10080,
      why: "will_fix",
    });
  });
});

test("a mute with no why sends none, and one with words too sends both", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/mute": [
      { body: row({ muted: false }) },
      { body: row({ muted: true }) },
    ],
  });
  await shown();
  fireEvent.click(rarer("Mute for another length…"));
  fireEvent.click(within(pane()).getByRole("button", { name: "1 hour" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/mute")[0]?.body).toEqual({
      for_minutes: 60,
    });
  });
  await waitFor(() => {
    expect(rarer("Mute for another length…")).not.toHaveAttribute(
      "aria-disabled",
    );
  });
  fireEvent.click(rarer("Mute for another length…"));
  fireEvent.click(within(pane()).getByRole("button", { name: "Expected" }));
  fireEvent.input(within(pane()).getByLabelText("Reason (optional)"), {
    target: { value: "Planned work" },
  });
  fireEvent.click(within(pane()).getByRole("button", { name: "1 day" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/mute")[1]?.body).toEqual({
      for_minutes: 1440,
      reason: "Planned work",
      why: "expected",
    });
  });
});

test("an ignore takes a why too", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/ignore": {
      body: { ...row({ status: "resolved" }), rule_id: 7 },
    },
  });
  await shown();
  fireEvent.click(rarer("Ignore this pattern…"));
  fireEvent.click(within(pane()).getByRole("button", { name: "Noise" }));
  fireEvent.click(
    within(pane()).getByRole("button", { name: "Ignore the pattern" }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/42/ignore")[0]?.body).toEqual({
      why: "noise",
    });
  });
});

const OFFER = {
  id: 9,
  revision: 0,
  title: "Send the log issues of app to the digest only",
  why: "3 alerts in 30 days; after 3 of them you muted the issue.",
  stream: { id: 11, name: "app" },
};

test("the hub's offer after a mute is asked in the pane, and Yes accepts its suggestion", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/mute": {
      body: { ...row({ muted: true }), offer: OFFER },
    },
    "POST /api/suggestions/9/accept": { body: {} },
  });
  await shown();
  expect(
    within(pane()).queryByRole("button", { name: "Yes, digest only" }),
  ).toBeNull();
  fireEvent.click(button("Mute for a day"));
  const yes = await within(pane()).findByRole("button", {
    name: "Yes, digest only",
  });
  const asked = within(pane()).getByRole("group", {
    name: "Send the log issues of app to the digest only?",
  });
  expect(asked).toHaveTextContent(
    "3 alerts in 30 days; after 3 of them you muted the issue. Crashes, running out of memory, failing health checks and losing contact still alert at once.",
  );
  await waitFor(() => {
    expect(yes).not.toHaveAttribute("aria-disabled");
  });
  fireEvent.click(yes);
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/9/accept")[0]?.body).toEqual({
      revision: 0,
    });
  });
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "Log issues from app go to the digest from now on. You can change it under Tuning.",
    );
  });
  expect(
    within(pane()).queryByRole("button", { name: "Yes, digest only" }),
  ).toBeNull();
});

test("Just this once dismisses the offer, which the hub remembers", async () => {
  const fetched = open(detail(), {
    "POST /api/issues/42/mute": {
      body: { ...row({ muted: true }), offer: OFFER },
    },
    "POST /api/suggestions/9/dismiss": { body: {} },
  });
  await shown();
  fireEvent.click(button("Mute for a day"));
  const once = await within(pane()).findByRole("button", {
    name: "Just this once",
  });
  await waitFor(() => {
    expect(once).not.toHaveAttribute("aria-disabled");
  });
  fireEvent.click(once);
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/9/dismiss")[0]?.body).toEqual({
      revision: 0,
    });
  });
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "Left as it is. Panoptes will not ask this again for 90 days.",
    );
  });
  expect(fetched.to("POST /api/suggestions/9/accept")).toHaveLength(0);
});

test("an action the hub asks nothing in return for shows no offer", async () => {
  open(detail(), {
    "POST /api/issues/42/mute": { body: row({ muted: true }) },
  });
  await shown();
  fireEvent.click(button("Mute for a day"));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted for a day.");
  });
  expect(
    within(pane()).queryByRole("button", { name: "Just this once" }),
  ).toBeNull();
});

test("the history says why, where the owner said so at one tap", async () => {
  open(
    detail({
      events: [
        {
          at_ms: Date.now() - 10 * MIN,
          type: "muted",
          detail: { by: "owner", until_ms: Date.now() + H, why: "will_fix" },
        },
        {
          at_ms: Date.now() - 20 * MIN,
          type: "resolved",
          detail: { by: "owner", why: "something_new" },
        },
      ],
    }),
  );
  await shown();
  const history = part("History");
  expect(history).toHaveTextContent("You said you know, and will fix it.");
  expect(history.querySelectorAll("li p")).toHaveLength(1);
});

// The pane drawn at once: from the row it was opened by, or from its last
// answer, with every read it needs started at the click.

function listOf(lead: Body): Parameters<typeof stubApi>[0] {
  return {
    "GET /api/issues/problems": {
      body: {
        problems: [problemOf(lead)],
        total: 1,
        offset: 0,
        tab: "needs",
        tabs: { needs: 1, ongoing: 0, quiet: 0, aside: 0, resolved: 0 },
        now_ms: Date.now(),
      },
    },
  };
}

function held(): { after: Promise<void>; land: () => void } {
  let land: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    land = resolve;
  });
  return { after, land };
}

function gets(fetched: { calls: Call[] }): string[] {
  return fetched.calls
    .filter((c) => c.method === "GET")
    .map((c) => c.path.split("?")[0] ?? c.path);
}

function waiting(): Element[] {
  return Array.from(pane().querySelectorAll(".iss-wait"));
}

const CONVERSATION = {
  thread: null,
  earlier: [],
  limits: { questions: 12, question_chars: 2000, calls_per_hour: 30 },
};

test("a row clicked draws its pane from the row at once, and starts every read the pane needs", async () => {
  const lead = row({
    topic: "Sensor trouble",
    story: { id: 5, shown: 2, title: "The sensor and its backup" },
  });
  const detailHeld = held();
  const fetched = open(
    {
      body: detail({
        topic: "Sensor trouble",
        story: { id: 5, shown: 2, title: "The sensor and its backup" },
      }),
      after: detailHeld.after,
    },
    {
      ...listOf(lead),
      "GET /api/issues/42/conversation": { body: CONVERSATION },
      "GET /api/issues/42/group": { status: 404, body: {} },
      "GET /api/stories/5": { body: story() },
    },
    "/issues?tab=needs",
  );
  const link = await screen.findByRole("link", { name: "Sensor trouble" });
  const before = fetched.calls.length;
  fireEvent.click(link);
  const heading = await screen.findByRole("heading", { level: 2 });
  // The head is the row's, with what can be done to it, before the issue is read.
  expect(heading).toHaveTextContent("Sensor trouble");
  const head = pane().querySelector("header") as HTMLElement;
  expect(head).toHaveTextContent("app on nas");
  expect(pane().querySelector(".iss-facts")).toHaveTextContent(/^WorseError/);
  expect(button(/^Resolve/)).toBeEnabled();
  // What waits for the issue holds its place.
  expect(waiting().length).toBeGreaterThan(0);
  expect(within(pane()).getByRole("status")).toHaveTextContent(
    "Reading the issue.",
  );
  // Every read began at the click, none waiting for another to land.
  const began = gets({ calls: fetched.calls.slice(before) });
  expect(began).toEqual(
    expect.arrayContaining([
      "/api/issues/42",
      "/api/issues/42/conversation",
      "/api/issues/hours",
      "/api/issues/42/group",
      "/api/stories/5",
    ]),
  );
  detailHeld.land();
  await within(pane()).findByRole("region", {
    name: "Lines, redacted on the hub",
  });
  expect(waiting()).toEqual([]);
  await within(pane()).findByRole("region", { name: "Began together" });
  // And none was read twice.
  const all = gets({ calls: fetched.calls.slice(before) });
  expect(all.filter((path) => path !== "/api/issues/problems")).toEqual(
    Array.from(new Set(all.filter((path) => path !== "/api/issues/problems"))),
  );
});

test("an issue opened by its address holds the pane's places until it is read", async () => {
  const detailHeld = held();
  open({ body: detail(), after: detailHeld.after });
  await waitFor(() => {
    expect(waiting().length).toBeGreaterThan(0);
  });
  expect(within(pane()).getByRole("status")).toHaveTextContent(
    "Reading the issue.",
  );
  detailHeld.land();
  await shown();
  await waitFor(() => {
    expect(waiting()).toEqual([]);
  });
});

test("an issue opened again draws what was read of it at once", async () => {
  const fetched = open(detail(), {}, "/issues/42?tab=needs");
  const here = await shown();
  await within(here).findByRole("region", {
    name: "Lines, redacted on the hub",
  });
  fireEvent.click(within(here).getByRole("button", { name: /Close/ }));
  await waitFor(() => {
    expect(screen.queryByRole("complementary")).toBeNull();
  });
  const reads = fetched.to("GET /api/issues/42").length;
  fireEvent.click(screen.getByRole("link", { name: "Device not responding" }));
  const again = await screen.findByRole("complementary", {
    name: "The chosen issue",
  });
  // Drawn whole from the last answer, with nothing held in its place.
  expect(
    within(again).getByRole("region", { name: "Lines, redacted on the hub" }),
  ).toBeInTheDocument();
  expect(
    within(again).getByRole("link", { name: "Surrounding logs" }),
  ).toBeInTheDocument();
  expect(waiting()).toEqual([]);
  // Read moments ago, it is not read again.
  expect(fetched.to("GET /api/issues/42")).toHaveLength(reads);
});

test("what the page changed is read again without the pane going back to waiting", async () => {
  const again = held();
  const fetched = open(
    [
      { body: detail() },
      {
        body: detail({ status: "resolved", bucket: null }),
        after: again.after,
      },
    ],
    {
      "POST /api/issues/42/resolve": { body: row({ status: "resolved" }) },
    },
  );
  await shown();
  fireEvent.click(button(/^Resolve/));
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42")).toHaveLength(2);
  });
  // While the issue is read again the pane stays as it was.
  expect(waiting()).toEqual([]);
  expect(within(pane()).queryByRole("status")).toBeNull();
  expect(
    within(pane()).getByRole("region", { name: "Lines, redacted on the hub" }),
  ).toBeInTheDocument();
  again.land();
  await waitFor(() => {
    expect(pane().querySelector(".state")).toHaveTextContent("Resolved");
  });
});

test("an answer read in the session before is not drawn", async () => {
  const detailHeld = held();
  const fetched = open([
    { body: detail({ title: "Read before" }), after: detailHeld.after },
    { body: detail({ title: "Read since" }) },
  ]);
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42")).toHaveLength(1);
  });
  forgetKept();
  detailHeld.land();
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(
    screen.queryByRole("heading", { level: 2, name: "Read before" }),
  ).toBeNull();
  expect(kept<{ title: string }>("/api/issues/42")?.title).not.toBe(
    "Read before",
  );
});

test("moving to an issue read before names the page after it at once", async () => {
  const other = detail({ id: 43, title: "The nightly backup failed" });
  open(detail(), { "GET /api/issues/43": { body: other } });
  await shown();
  // Read once, so that it is kept.
  window.history.pushState(null, "", "/issues/43?tab=needs");
  window.dispatchEvent(new PopStateEvent("popstate"));
  await shown("The nightly backup failed");
  window.history.pushState(null, "", "/issues/42?tab=needs");
  window.dispatchEvent(new PopStateEvent("popstate"));
  await shown();
  window.history.pushState(null, "", "/issues/43?tab=needs");
  window.dispatchEvent(new PopStateEvent("popstate"));
  await shown("The nightly backup failed");
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(document.title).toBe("The nightly backup failed · Panoptes");
});

test("Assess now shows at once that it is under way, in the assessment's place, and leaves the pane's other actions free", async () => {
  const assess = holding({ body: detail({ assessment: VERDICT }) });
  const resolve = holding({ body: row({ status: "resolved", bucket: null }) });
  const fetched = open(detail({ severity: null }), {
    "POST /api/issues/42/assess": assess.reply,
    "POST /api/issues/42/resolve": resolve.reply,
  });
  await shown();
  fireEvent.click(button("Assess now"));
  // In the same frame as the click.
  const assessment = part("Assessment");
  expect(
    within(assessment).getByRole("button", { name: "Assessing…" }),
  ).toHaveAttribute("aria-disabled", "true");
  expect(assessment.querySelector(".iss-wait-assessment")).not.toBeNull();
  expect(within(assessment).getByRole("status")).toHaveTextContent(
    "Assessing the issue.",
  );
  expect(document.querySelector(".issues")).not.toHaveAttribute("aria-busy");
  const resolveButton = button(/^Resolve/);
  expect(resolveButton).not.toHaveAttribute("aria-disabled");
  fireEvent.click(resolveButton);
  expect(button("Reopen")).toBeInTheDocument();
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/42/assess",
      "POST /api/issues/42/resolve",
    ]);
  });
  resolve.release();
  assess.release();
  await waitFor(() => {
    expect(part("Assessment")).toHaveTextContent(
      "The hallway sensor stopped answering.",
    );
  });
  expect(part("Assessment").querySelector(".iss-wait-assessment")).toBeNull();
});

test("a severity chosen shows at once, before the hub answers, and leaves the pane's actions free", async () => {
  const pin = holding({ body: row({ pin: "alert" }) });
  const stream = holding({ body: {} });
  const fetched = open(detail(), {
    "POST /api/issues/42/pin": pin.reply,
    "POST /api/streams/11/pin": stream.reply,
  });
  await shown();
  const own = within(pane()).getByLabelText<HTMLSelectElement>(
    "Severity for this issue",
  );
  const streamPin = within(pane()).getByLabelText<HTMLSelectElement>(
    "Severity for everything on app",
  );
  fireEvent.change(own, { target: { value: "alert" } });
  expect(own.value).toBe("alert");
  expect(own).not.toHaveAttribute("aria-disabled");
  expect(toast()).toHaveTextContent("Pinned to Always alert.");
  fireEvent.change(streamPin, { target: { value: "ignore" } });
  fireEvent.click(button("Pin it"));
  expect(streamPin.value).toBe("ignore");
  expect(button(/^Resolve/)).not.toHaveAttribute("aria-disabled");
  pin.release();
  stream.release();
  await waitFor(() => {
    expect(
      posts(fetched).filter((path) => path !== "POST /api/evidence"),
    ).toEqual(["POST /api/issues/42/pin", "POST /api/streams/11/pin"]);
  });
  expect(fetched.to("POST /api/streams/11/pin")[0]?.body).toEqual({
    pin: "ignore",
  });
});

test("an offer taken in the conversation shows on the pane's head at once", async () => {
  const resolve = holding({ body: row({ status: "resolved", bucket: null }) });
  open(detail(), {
    "GET /api/issues/42/conversation": {
      body: {
        ...CONVERSATION,
        thread: {
          id: 1,
          model: "synthetic-model",
          privacy: "standard",
          member_ids: [42],
          created_ms: Date.now() - MIN,
          updated_ms: Date.now() - MIN,
          closed_ms: null,
          questions_used: 1,
          questions_left: 11,
          cost_micro: 0,
          sent: "{}",
          turns: [
            {
              id: 2,
              role: "model",
              text: "It stopped.",
              at_ms: Date.now() - MIN,
              offer: {
                kind: "action",
                action: "resolve",
                issue_ids: [42],
                why: "It stopped.",
                state: "open",
                stale: null,
              },
            },
          ],
        },
      },
    },
    "POST /api/issues/42/resolve": resolve.reply,
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  await shown();
  const offer = await within(pane()).findByRole("group", { name: "Offered" });
  fireEvent.click(within(offer).getByRole("button", { name: "Resolve" }));
  expect(button("Reopen")).toBeInTheDocument();
  expect(part("Conversation")).toHaveTextContent(
    "Offered: Resolve. You took it.",
  );
  resolve.release();
});

const WATCH_OPTIONS = {
  options: [
    { scope: "issue", title: "Device not responding" },
    {
      scope: "topic_host",
      title: "Backup warnings",
      matched: 6,
      alerted_anyway: 2,
    },
    { scope: "topic", title: "Backup warnings" },
    { scope: "stream", title: "app" },
  ],
  watches: [],
};

function made(overrides: Body = {}): Body {
  return {
    id: 7,
    scope: "topic_host",
    title: "Backup warnings",
    host: { id: 1, name: "nas" },
    service: null,
    topic: "Backup warnings",
    loud: "alert",
    cadence: "again",
    every_minutes: 360,
    through_quiet: true,
    reason: "Copies matter.",
    origin: "owner",
    from_issue_id: 42,
    created_ms: Date.now(),
    changed_ms: Date.now(),
    ...overrides,
  };
}

test("Watch this asks how loud, how wide and how often, says what will happen and makes the watch", async () => {
  const quiet = detail();
  const fetched = open([{ body: quiet }, { body: quiet }], {
    "GET /api/issues/42/watch": { body: WATCH_OPTIONS },
    "POST /api/watches": { status: 201, body: made() },
  });
  await shown();
  fireEvent.click(rarer("Watch this…"));
  const sheet = await screen.findByRole("group", { name: "Watch this" });
  expect(sheet).not.toHaveTextContent("This would have matched");
  await within(sheet).findByRole("radio", { name: /This issue/ });
  expect(
    within(sheet).getByRole("radio", { name: /This issue/ }),
  ).toBeChecked();
  expect(sheet).toHaveTextContent(
    "From now on, this issue alerts you when it begins or comes back.",
  );
  fireEvent.click(
    within(sheet).getByRole("radio", { name: /“Backup warnings” on nas/ }),
  );
  fireEvent.change(within(sheet).getByRole("combobox", { name: "How often" }), {
    target: { value: "again" },
  });
  expect(
    within(sheet).getByRole("combobox", { name: "Every" }),
  ).toHaveDisplayValue("6 hours");
  fireEvent.click(
    within(sheet).getByRole("checkbox", { name: "Even during quiet hours" }),
  );
  fireEvent.input(
    within(sheet).getByRole("textbox", { name: "Why it matters (optional)" }),
    { target: { value: "  Copies matter.  " } },
  );
  expect(sheet).toHaveTextContent(
    "From now on, anything about “Backup warnings” on nas alerts you, and again every 6 hours while it goes on, quiet hours included.",
  );
  fireEvent.click(within(sheet).getByRole("button", { name: "Watch" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Watching it.");
  });
  expect(fetched.to("POST /api/watches")[0]?.body).toEqual({
    issue_id: 42,
    scope: "topic_host",
    loud: "alert",
    cadence: "again",
    every_minutes: 360,
    through_quiet: true,
    reason: "Copies matter.",
  });
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Watch this" })).toBeNull();
  });
  // What More holds is put away with it, and the focus is on More.
  expect(screen.queryByRole("group", { name: "More actions" })).toBeNull();
  expect(button("More actions")).toHaveFocus();
  // The pane reads the issue again, which the watch may have raised.
  await waitFor(() => {
    expect(fetched.to("GET /api/issues/42").length).toBe(2);
  });
});

test("a way to watch says what it would have matched, as it is chosen", async () => {
  open(detail(), { "GET /api/issues/42/watch": { body: WATCH_OPTIONS } });
  await shown();
  fireEvent.click(rarer("Watch this…"));
  const sheet = await screen.findByRole("group", { name: "Watch this" });
  fireEvent.click((await within(sheet).findAllByRole("radio"))[1] as Element);
  expect(sheet).toHaveTextContent(
    "This would have matched 6 issues in 30 days; 2 of them alerted anyway.",
  );
});

test("a watch to the digest offers only what needs no alert, and Escape takes the sheet back", async () => {
  open(detail(), {
    "GET /api/issues/42/watch": {
      body: {
        ...WATCH_OPTIONS,
        watches: [made({ loud: "digest", cadence: "once" })],
      },
    },
  });
  await shown();
  fireEvent.click(rarer("Watch this…"));
  const sheet = await screen.findByRole("group", { name: "Watch this" });
  expect(
    await within(sheet).findByText(
      /Already watched: Anything about “Backup warnings” on nas/,
    ),
  ).toBeInTheDocument();
  fireEvent.click(within(sheet).getByRole("button", { name: "Digest" }));
  expect(
    within(within(sheet).getByRole("combobox", { name: "How often" }))
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual([
    "When it begins or comes back",
    "Every time, even if it keeps coming and going",
  ]);
  expect(within(sheet).queryByRole("checkbox")).toBeNull();
  expect(sheet).toHaveTextContent(
    "From now on, this issue goes in your digest.",
  );
  fireEvent.keyDown(sheet, { key: "Escape" });
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Watch this" })).toBeNull();
  });
  expect(rarer("Watch this…")).toHaveFocus();
});

test("a refusal is said in the sheet, which stays open", async () => {
  open(detail(), {
    "GET /api/issues/42/watch": { body: WATCH_OPTIONS },
    "POST /api/watches": {
      status: 422,
      body: { detail: "A reason can be at most 500 characters." },
    },
  });
  await shown();
  fireEvent.click(rarer("Watch this…"));
  const sheet = await screen.findByRole("group", { name: "Watch this" });
  await within(sheet).findByRole("radio", { name: /This issue/ });
  fireEvent.click(within(sheet).getByRole("button", { name: "Watch" }));
  expect(
    await within(sheet).findByText("A reason can be at most 500 characters."),
  ).toBeInTheDocument();
});

const LONG =
  `Upstream ${"timeouts to the billing API and everything behind it ".repeat(6)}`.trim();

test("an issue named at great length is cut in its row and whole in its pane", async () => {
  const long = { topic: LONG };
  open(detail(long), {
    "GET /api/issues/problems": {
      body: {
        problems: [problemOf(row(long))],
        total: 1,
        offset: 0,
        tab: "needs",
        tabs: { needs: 1, ongoing: 0, quiet: 0, aside: 0, resolved: 0 },
        now_ms: Date.now(),
      },
    },
  });
  await shown(LONG);
  const link = within(await screen.findByRole("table")).getByRole("link", {
    name: LONG,
  });
  expect(link).toHaveClass("iss-cut");
  expect(ruleFor(".iss-cut")).toMatch(/text-overflow: ellipsis;/);
  expect(within(pane()).getByRole("heading", { level: 2 }).textContent).toBe(
    LONG,
  );
});

test("on a phone an issue's actions wait in a bar at the foot of the screen", async () => {
  onPhone();
  open(detail());
  await shown();
  const bar = within(pane()).getByRole("group", { name: "Actions" });
  expect(bar).toHaveClass("actionbar", "glass");
  expect(
    within(bar).getByRole("button", { name: "Resolve" }),
  ).toBeInTheDocument();
  expect(
    within(bar).getByRole("button", { name: "Mute for a day" }),
  ).toBeInTheDocument();
  expect(ruleFor(".actionbar")).toMatch(/position: fixed;/);
  expect(ruleFor(".actionbar")).toMatch(
    /bottom: calc\(18px \+ env\(safe-area-inset-bottom, 0px\)\);/,
  );
});

test("on a wide window the actions are in the pane, and More holds the rarer ones until it is pressed", async () => {
  open(detail());
  await shown();
  const acts = within(pane()).getByRole("group", { name: "Actions" });
  expect(acts).not.toHaveClass("actionbar");
  const more = within(acts).getByRole("button", { name: "More actions" });
  expect(more).toHaveClass("round");
  expect(more).toHaveAttribute("aria-expanded", "false");
  expect(within(pane()).queryByRole("button", { name: /^Ignore/ })).toBeNull();
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  const rarer = within(pane()).getByRole("group", { name: "More actions" });
  expect(more).toHaveAttribute("aria-controls", rarer.id);
  expect(
    within(rarer)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual([
    "Mute for another length…",
    "Check now",
    "Ignore this pattern…",
    "Watch this…",
  ]);
  // Escape puts them away and stays in the pane.
  fireEvent.keyDown(within(rarer).getByRole("button", { name: "Check now" }), {
    key: "Escape",
  });
  expect(within(pane()).queryByRole("group", { name: "More actions" })).toBe(
    null,
  );
  expect(more).toHaveFocus();
});

test("the day is twelve columns of two hours, each its hour, its bar and its count", async () => {
  open(detail());
  await shown();
  const seen = part("Seen, last 24 hours");
  const chart = within(seen).getByRole("img", {
    name: /^Seen over the last 24 hours, by two hours: 8 in all, 5 in the last hour/,
  });
  const columns = [...chart.children];
  expect(columns).toHaveLength(12);
  expect(columns.at(-1)).toHaveClass("seen");
  expect(columns.at(-1)).toHaveTextContent(/^\d\d8$/);
  expect(columns[0]).not.toHaveClass("seen");
  expect(columns[0]).toHaveTextContent(/^\d\d0$/);
});

test("the pane of what needs the owner has an amber emblem", async () => {
  open(detail());
  await shown();
  expect(pane().querySelector(".pane-bar > .emblem")).toHaveClass("amber");
});

test("the pane of what does not need the owner has a plain emblem", async () => {
  open(detail({ status: "open", bucket: "live" }));
  await shown();
  expect(pane().querySelector(".pane-bar > .emblem")).not.toHaveClass("amber");
});

test("of the issues that began together, the one that needs the owner stands out and says so", async () => {
  open(detail({ story: { id: 5, shown: 2, title: "The sensor" } }), {
    "GET /api/stories/5": {
      body: {
        ...story(),
        members: [
          { issue_id: 42, shown: true, issue: row() },
          {
            issue_id: 43,
            shown: true,
            issue: { ...BACKUP, status: "open", bucket: "live" },
          },
        ],
      },
    },
  });
  await shown();
  const [first, second] = within(part("Began together")).getAllByRole(
    "listitem",
  );
  expect(first).toHaveClass("needs");
  expect(first?.querySelector(".chip.amber")).toHaveTextContent("Needs you");
  expect(second).not.toHaveClass("needs");
  expect(second?.querySelector(".chip")).toHaveTextContent("Ongoing");
  expect(ruleFor(".iss-members li.needs")).toMatch(
    /background: var\(--amber-wash-2\);/,
  );
});

test("a serious issue is red and never amber, in its emblem and among what began with it", async () => {
  const serious = {
    ...BACKUP,
    status: "new",
    bucket: "needs",
    hard_rule: true,
  };
  open(
    detail({
      hard_rule: true,
      story: { id: 5, shown: 2, title: "The sensor" },
    }),
    {
      "GET /api/stories/5": {
        body: {
          ...story(),
          members: [
            { issue_id: 42, shown: true, issue: row({ hard_rule: true }) },
            { issue_id: 43, shown: true, issue: serious },
          ],
        },
      },
    },
  );
  await shown();
  const emblem = pane().querySelector(".pane-bar > .emblem");
  expect(emblem).toHaveClass("red");
  expect(emblem).not.toHaveClass("amber");
  const other = within(part("Began together")).getAllByRole("listitem")[1];
  expect(other).toHaveClass("serious");
  expect(other).not.toHaveClass("needs");
  expect(other?.querySelector(".chip.red")).toHaveTextContent("Serious");
});

test("what Check now found is a live region that is there before it speaks", async () => {
  open(detail());
  await shown();
  expect(pane().querySelector(".iss-checked")).toHaveAttribute(
    "aria-live",
    "polite",
  );
  for (const { body } of rulesMatching(/\.iss-checked/)) {
    expect(body).not.toMatch(/display: none|visibility: hidden/);
  }
});

test("on a phone each issue that began together keeps its strip", () => {
  const strips = rulesMatching(/^\.iss-members .*cellstrip/);
  expect(strips.length).toBeGreaterThan(0);
  for (const { body } of strips) expect(body).not.toMatch(/display: none/);
});

test("on a touch screen a row's name and the conversation's Send are 44 px targets", () => {
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  const coarse = css.split("@media (pointer: coarse) {").slice(1).join(" ");
  expect(coarse).toMatch(
    /\.chat-compose \.chat-row \.btn[^{}]*\{ min-height: 44px; \}/,
  );
  for (const selector of [".chat-scope button", ".chat-link"]) {
    expect(
      rules(coarse)
        .filter((rule) => rule.selectors.includes(selector))
        .map((rule) => rule.body)
        .join(" "),
      selector,
    ).toMatch(/min-height: 44px;/);
  }
  // The room is taken from around the name, so that the row stays as tall.
  expect(coarse).toMatch(
    /a\.iss-t \{ box-sizing: border-box; min-height: 44px; margin-block: -12px; padding-block: 12px; \}/,
  );
});

test("Ask about this runs across the pane and goes to the conversation's box", async () => {
  open(detail(), {
    "GET /api/issues/42/conversation": { body: CONVERSATION },
  });
  await shown();
  const ask = button("Ask about this");
  expect(ask).toHaveClass("iss-dash");
  expect(ruleFor(".iss-dash")).toMatch(
    /border: 1\.5px dashed var\(--line-2\);/,
  );
  fireEvent.click(ask);
  await waitFor(() => {
    expect(
      screen.getByRole("textbox", { name: "Your question" }),
    ).toHaveFocus();
  });
});
