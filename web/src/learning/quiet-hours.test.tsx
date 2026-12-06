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

const MON = 1;
const TUE = 2;
const WED = 4;
const THU = 8;
const SUN = 64;

function hours(overrides: Body = {}): Body {
  return {
    id: 1,
    scope: "stream",
    source_id: 1,
    stream_id: 11,
    name: "backup",
    host: "nas",
    weekdays: 127,
    start_minute: 90,
    minutes: 120,
    origin: "owner",
    ...overrides,
  };
}

function listing(rows: Body[], zone = "Europe/London"): Reply {
  return { body: { zone, quiet_hours: rows } };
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

// The panel once it has read the hours.
async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Quiet hours" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the quiet hours.");
  });
  return found;
}

test("lists each row with its days and times under its own heading", async () => {
  open({
    "GET /api/quiet-hours": listing([
      hours(),
      hours({
        id: 2,
        scope: "source",
        stream_id: null,
        name: "pi",
        host: "pi",
        weekdays: SUN,
        start_minute: 23 * 60 + 30,
        minutes: 120,
      }),
      hours({
        id: 3,
        name: "sync",
        weekdays: MON | TUE | THU,
        start_minute: 60,
        minutes: 30,
      }),
      hours({ id: 4, name: "report", weekdays: MON | THU }),
      hours({ id: 5, name: "lone", weekdays: WED, start_minute: 0 }),
    ]),
  });
  const quiet = await panel();
  expect(
    screen.getByRole("heading", {
      level: 2,
      name: "What Panoptes has learned",
    }),
  ).toBeVisible();
  const rows = within(quiet).getAllByRole("listitem");
  expect(rows).toHaveLength(5);
  expect(rows[0]).toHaveTextContent("backup on nas");
  expect(rows[0]).toHaveTextContent("Every day 01:30–03:30");
  expect(rows[1]).toHaveTextContent(/^pi/);
  expect(rows[1]).not.toHaveTextContent("on pi");
  expect(rows[1]).toHaveTextContent("Sundays 23:30–01:30");
  expect(rows[2]).toHaveTextContent(
    "Mondays, Tuesdays and Thursdays 01:00–01:30",
  );
  expect(rows[3]).toHaveTextContent("Mondays and Thursdays 01:30–03:30");
  expect(rows[4]).toHaveTextContent("Wednesdays 00:00–02:00");
  expect(quiet).toHaveTextContent(
    "Times are in the digest's time zone, Europe/London. Alerts in these hours wait until they end; crashes, running out of memory, failing health checks and losing contact alert at once.",
  );
});

test("says where a row came from only when it was suggested", async () => {
  open({
    "GET /api/quiet-hours": listing([
      hours({ origin: "suggestion" }),
      hours({ id: 2, name: "sync" }),
    ]),
  });
  const rows = within(await panel()).getAllByRole("listitem");
  expect(rows[0]).toHaveTextContent("From a suggestion you accepted.");
  expect(rows[1]).not.toHaveTextContent("From a suggestion");
});

test("renders names as text", async () => {
  open({
    "GET /api/quiet-hours": listing([
      hours({ name: "<b>job</b>", host: "<i>box</i>" }),
    ]),
  });
  const quiet = await panel();
  expect(quiet).toHaveTextContent("<b>job</b> on <i>box</i>");
  expect(quiet.querySelector("b")).toBeNull();
  expect(quiet.querySelector("i")).toBeNull();
});

test("says there are none yet", async () => {
  open({ "GET /api/quiet-hours": listing([]) });
  const quiet = await panel();
  expect(
    within(quiet).getByText(
      "No quiet hours yet. Panoptes suggests them when a stream's problems keep to a regular time.",
    ),
  ).toBeVisible();
  expect(within(quiet).queryByRole("listitem")).toBeNull();
  expect(quiet).not.toHaveTextContent("Times are in the digest's time zone");
});

test("Remove deletes the row, says so and offers no Undo", async () => {
  const fetched = open({
    "GET /api/quiet-hours": listing([hours(), hours({ id: 2, name: "sync" })]),
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  fireEvent.click(
    await within(quiet).findByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Quiet hours removed.");
  });
  expect(within(toast()).queryByRole("button")).toBeNull();
  expect(fetched.to("DELETE /api/quiet-hours/1")).toHaveLength(1);
  const rows = within(quiet).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("sync");
  expect(
    within(quiet).getByRole("button", { name: "Remove quiet hours for sync" }),
  ).toHaveFocus();
});

test("removing the last row shows the empty sentence", async () => {
  open({
    "GET /api/quiet-hours": listing([hours()]),
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  fireEvent.click(
    await within(quiet).findByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  expect(await within(quiet).findByText(/^No quiet hours yet\./)).toHaveFocus();
});

test("a refusal shows the hub's sentence, keeps the row and reads the list again", async () => {
  const fetched = open({
    "GET /api/quiet-hours": [listing([hours()]), listing([])],
    "DELETE /api/quiet-hours/1": {
      status: 404,
      body: { detail: "No such quiet hours." },
    },
  });
  const quiet = await panel();
  fireEvent.click(
    await within(quiet).findByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  expect(await within(quiet).findByRole("alert")).toHaveTextContent(
    "No such quiet hours.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/quiet-hours")).toHaveLength(2);
  });
  expect(within(quiet).queryByRole("listitem")).toBeNull();
});

test("a list that cannot be read says so and can be tried again", async () => {
  open({
    "GET /api/quiet-hours": [
      { status: 500, body: { detail: "The hub could not read the hours." } },
      listing([hours()]),
    ],
  });
  const quiet = await panel();
  expect(await within(quiet).findByRole("alert")).toHaveTextContent(
    "The hub could not read the hours.",
  );
  fireEvent.click(within(quiet).getByRole("button", { name: "Try again" }));
  expect(await within(quiet).findByText(/backup on nas/)).toBeVisible();
});

test("an accepted suggestion reads the list again, and so does undoing it", async () => {
  const suggestion = {
    id: 1,
    kind: "quiet_hours",
    status: "open",
    title: "Quieten backup on nas from 01:30 to 03:30",
    why: "Its problems keep to this time.",
    created_ms: Date.now() - 3_600_000,
    decided_ms: null,
    revision: 0,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "backup" },
  };
  const accepted = {
    ...suggestion,
    status: "accepted",
    revision: 1,
    undoable: true,
  };
  const fetched = open({
    "GET /api/suggestions": [
      { body: { open: [suggestion], open_total: 1, recent: [], notes: [] } },
      { body: { open: [], open_total: 0, recent: [accepted], notes: [] } },
      { body: { open: [suggestion], open_total: 1, recent: [], notes: [] } },
    ],
    "POST /api/suggestions/1/accept": { body: accepted },
    "POST /api/suggestions/1/undo": { body: suggestion },
    "GET /api/quiet-hours": [
      listing([]),
      listing([hours({ origin: "suggestion" })]),
      listing([]),
    ],
  });
  const quiet = await panel();
  await within(quiet).findByText(/^No quiet hours yet\./);
  fireEvent.click(
    await screen.findByRole("button", { name: `Accept ${suggestion.title}` }),
  );
  expect(
    await within(quiet).findByText("From a suggestion you accepted."),
  ).toBeVisible();

  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await within(quiet).findByText(/^No quiet hours yet\./);
  expect(fetched.to("GET /api/quiet-hours")).toHaveLength(3);
});

const OFFERED = {
  id: 1,
  kind: "quiet_hours",
  status: "open",
  title: "Quieten sync on nas from 01:30 to 03:30",
  why: "Its problems keep to this time.",
  created_ms: Date.now() - 3_600_000,
  decided_ms: null,
  revision: 0,
  source: { id: 1, name: "nas" },
  stream: { id: 12, name: "sync" },
};
const ACCEPTED = {
  ...OFFERED,
  status: "accepted",
  revision: 1,
  undoable: true,
};
const SUGGESTIONS = {
  "GET /api/suggestions": [
    { body: { open: [OFFERED], open_total: 1, recent: [], notes: [] } },
    { body: { open: [], open_total: 0, recent: [ACCEPTED], notes: [] } },
  ],
  "POST /api/suggestions/1/accept": { body: ACCEPTED },
};

test("a list read before a removal does not bring the row back", async () => {
  let release = () => {};
  const late = new Promise<void>((resolve) => {
    release = resolve;
  });
  const fetched = open({
    ...SUGGESTIONS,
    "GET /api/quiet-hours": [
      listing([hours(), hours({ id: 2, name: "sync" })]),
      { ...listing([hours(), hours({ id: 2, name: "sync" })]), after: late },
    ],
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  await within(quiet).findByText(/backup on nas/);
  fireEvent.click(
    await screen.findByRole("button", { name: `Accept ${OFFERED.title}` }),
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/quiet-hours")).toHaveLength(2);
  });
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Quiet hours removed.");
  });
  release();
  await late;
  await new Promise((resolve) => setTimeout(resolve, 0));
  const rows = within(quiet).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("sync");
});

test("a list that cannot be read again says so and can be tried again", async () => {
  open({
    ...SUGGESTIONS,
    "GET /api/quiet-hours": [
      listing([hours()]),
      { status: 500, body: { detail: "The hub could not read the hours." } },
      listing([hours(), hours({ id: 2, name: "sync" })]),
    ],
  });
  const quiet = await panel();
  await within(quiet).findByText(/backup on nas/);
  fireEvent.click(
    await screen.findByRole("button", { name: `Accept ${OFFERED.title}` }),
  );
  expect(await within(quiet).findByRole("alert")).toHaveTextContent(
    "The quiet hours could not be read again, so this list may be out of date.",
  );
  expect(within(quiet).getByText(/backup on nas/)).toBeVisible();
  fireEvent.click(within(quiet).getByRole("button", { name: "Try again" }));
  expect(await within(quiet).findByText(/sync on nas/)).toBeVisible();
  expect(within(quiet).queryByRole("alert")).toBeNull();
});

test("sits between the suggestions and the first days", async () => {
  open({ "GET /api/quiet-hours": listing([hours()]) });
  const quiet = await panel();
  const head = screen.getByRole("heading", {
    level: 2,
    name: "What Panoptes has learned",
  });
  const firstDays = screen.getByRole("heading", {
    level: 2,
    name: "First days",
  });
  const follows = (a: Element, b: Element) =>
    Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  expect(
    follows(await screen.findByRole("region", { name: "Suggestions" }), head),
  ).toBe(true);
  expect(follows(head, quiet)).toBe(true);
  expect(follows(quiet, firstDays)).toBe(true);
});
