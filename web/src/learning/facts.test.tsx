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
  fill,
  signedInRoutes,
  pickerSources,
  stubApi,
  type Reply,
} from "../test-helpers";

type Body = Record<string, unknown>;

const INTRO =
  "Short notes about your setup that triage is given with the problems they concern. They are background for the model, never instructions, and they never quieten a container that keeps restarting, running out of memory, a failing health check or losing contact.";
const NONE_YET =
  "No facts yet. Add one, or accept one that Panoptes suggests from the reasons you give.";

function fact(overrides: Body = {}): Body {
  return {
    id: 1,
    scope: "stream",
    source_id: 1,
    stream_id: 11,
    name: "backup",
    host: "nas",
    text: "The nightly backup runs at 02:00 and takes about an hour.",
    origin: "owner",
    created_ms: Date.now() - 86_400_000,
    last_used_ms: null,
    ...overrides,
  };
}

function listing(rows: Body[]): Reply {
  return { body: { facts: rows } };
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
      "GET /api/sources/streams": pickerSources(),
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

// The panel once it has read the facts.
async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Facts" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the facts.");
  });
  return found;
}

test("sits above the quiet hours, under the page's heading for what was learned", async () => {
  open({ "GET /api/facts": listing([]) });
  const facts = await panel();
  const heading = screen.getByRole("heading", {
    level: 2,
    name: "What Panoptes has learned",
  });
  const quiet = await screen.findByRole("region", { name: "Quiet hours" });
  expect(
    heading.compareDocumentPosition(facts) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    facts.compareDocumentPosition(quiet) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(within(facts).getByText(INTRO)).toBeVisible();
});

test("lists a fact of each scope under its own heading with how it was last used", async () => {
  const sent = Date.now() - 3_600_000;
  open({
    "GET /api/facts": listing([
      fact({
        id: 1,
        scope: "hub",
        source_id: null,
        stream_id: null,
        name: null,
        host: null,
        text: "Everything is on one switch.",
      }),
      fact({
        id: 2,
        scope: "source",
        stream_id: null,
        name: "nas",
        host: "nas",
        text: "The nas reboots on Sundays.",
        last_used_ms: sent,
      }),
      fact({ id: 3, origin: "suggestion" }),
    ]),
  });
  const rows = within(await panel()).getAllByRole("listitem");
  expect(rows).toHaveLength(3);
  expect(
    within(rows[0] as HTMLElement).getByRole("heading", {
      name: "Whole hub",
    }),
  ).toBeVisible();
  expect(rows[0]).toHaveTextContent("Everything is on one switch.");
  expect(rows[0]).toHaveTextContent("Not given to triage yet.");
  expect(rows[0]).not.toHaveTextContent("From a suggestion");
  expect(
    within(rows[1] as HTMLElement).getByRole("heading", { name: "nas" }),
  ).toBeVisible();
  expect(rows[1]).toHaveTextContent(`Last given to triage ${clock(sent)}.`);
  expect(
    within(rows[2] as HTMLElement).getByRole("heading", {
      name: "backup on nas",
    }),
  ).toBeVisible();
  expect(rows[2]).toHaveTextContent("From a suggestion you accepted.");
});

test("renders a fact's text and names as text", async () => {
  open({
    "GET /api/facts": listing([
      fact({ text: "Runs <b>nightly</b>", name: "<i>job</i>", host: "box" }),
    ]),
  });
  const facts = await panel();
  expect(facts).toHaveTextContent("Runs <b>nightly</b>");
  expect(facts).toHaveTextContent("<i>job</i> on box");
  expect(facts.querySelector("b")).toBeNull();
  expect(facts.querySelector("i")).toBeNull();
});

test("says there are none yet", async () => {
  open({ "GET /api/facts": listing([]) });
  const facts = await panel();
  expect(within(facts).getByText(NONE_YET)).toBeVisible();
  expect(within(facts).queryByRole("listitem")).toBeNull();
});

test("adds a fact about the hub and says so", async () => {
  const added = fact({
    id: 5,
    scope: "hub",
    source_id: null,
    stream_id: null,
    name: null,
    host: null,
    text: "One switch.",
  });
  const fetched = open({
    "GET /api/facts": [listing([]), listing([added])],
    "POST /api/facts": { status: 201, body: { id: 5 } },
  });
  const facts = await panel();
  fill("Fact", "One switch.");
  fireEvent.click(within(facts).getByRole("button", { name: "Add a fact" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Fact added.");
  });
  expect(fetched.to("POST /api/facts")[0]?.body).toEqual({
    text: "One switch.",
  });
  expect(await within(facts).findByText("One switch.")).toBeVisible();
  expect(within(facts).getByLabelText("Fact")).toHaveValue("");
});

test("offers the hub, each host and each stream that is not gone to be about", async () => {
  const dashboard = pickerSources();
  const sources = (dashboard.body as { sources: Body[] }).sources;
  const streams = (sources[0] as { streams: Body[] }).streams;
  streams.push({ id: 13, name: "old", gone: true });
  open({
    "GET /api/facts": listing([]),
    "GET /api/sources/streams": dashboard,
    "POST /api/facts": { status: 201, body: { id: 5 } },
  });
  const facts = await panel();
  const select = within(facts).getByLabelText("About");
  await waitFor(() => {
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Whole hub", "nas", "app on nas", "db on nas"]);
  });
  const options = within(select).getAllByRole("option");
  expect((options[0] as HTMLOptionElement).selected).toBe(true);
});

test("adds a fact about a host and about a stream", async () => {
  const fetched = open({
    "GET /api/facts": listing([]),
    "POST /api/facts": { status: 201, body: { id: 5 } },
  });
  const facts = await panel();
  const select = within(facts).getByLabelText("About");
  await within(select).findByRole("option", { name: "nas" });

  fill("Fact", "Host note.");
  fireEvent.change(select, {
    target: {
      value: within(select).getByRole<HTMLOptionElement>("option", {
        name: "nas",
      }).value,
    },
  });
  fireEvent.click(within(facts).getByRole("button", { name: "Add a fact" }));
  // The form is empty again once the first is added.
  await waitFor(() => {
    expect(within(facts).getByLabelText("Fact")).toHaveValue("");
  });

  fill("Fact", "Stream note.");
  fireEvent.change(select, {
    target: {
      value: within(select).getByRole<HTMLOptionElement>("option", {
        name: "db on nas",
      }).value,
    },
  });
  fireEvent.click(within(facts).getByRole("button", { name: "Add a fact" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/facts")).toHaveLength(2);
  });

  expect(fetched.to("POST /api/facts").map((c) => c.body)).toEqual([
    { text: "Host note.", source_id: 1 },
    { text: "Stream note.", stream_id: 12 },
  ]);
});

test("a refused fact shows the hub's sentence and keeps what was typed", async () => {
  const sentence = "A fact can be at most 300 characters.";
  open({
    "GET /api/facts": listing([]),
    "POST /api/facts": { status: 422, body: { detail: sentence } },
  });
  const facts = await panel();
  fill("Fact", "Too long, supposedly.");
  fireEvent.click(within(facts).getByRole("button", { name: "Add a fact" }));
  expect(await within(facts).findByRole("alert")).toHaveTextContent(sentence);
  expect(within(facts).getByLabelText("Fact")).toHaveValue(
    "Too long, supposedly.",
  );
});

test("Edit saves new text, says so and reads the list again", async () => {
  const fetched = open({
    "GET /api/facts": [
      listing([fact({ origin: "suggestion" })]),
      listing([fact({ text: "Runs at 03:00 now." })]),
    ],
    "PUT /api/facts/1": { body: { id: 1 } },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  const row = within(facts).getAllByRole("listitem")[0] as HTMLElement;
  const area = within(row).getByLabelText("Fact");
  expect(area).toHaveValue(
    "The nightly backup runs at 02:00 and takes about an hour.",
  );
  await waitFor(() => {
    expect(area).toHaveFocus();
  });
  fireEvent.input(area, { target: { value: "Runs at 03:00 now." } });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Fact saved.");
  });
  expect(fetched.to("PUT /api/facts/1")[0]?.body).toEqual({
    text: "Runs at 03:00 now.",
  });
  expect(await within(facts).findByText("Runs at 03:00 now.")).toBeVisible();
  expect(within(facts).queryByLabelText("Save")).toBeNull();
  expect(facts).not.toHaveTextContent("From a suggestion you accepted.");
});

test("Cancel leaves the fact as it was", async () => {
  const fetched = open({ "GET /api/facts": listing([fact()]) });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  const row = within(facts).getAllByRole("listitem")[0] as HTMLElement;
  fireEvent.input(within(row).getByLabelText("Fact"), {
    target: { value: "Changed my mind." },
  });
  fireEvent.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(facts).toHaveTextContent(
    "The nightly backup runs at 02:00 and takes about an hour.",
  );
  expect(facts).not.toHaveTextContent("Changed my mind.");
  expect(fetched.to("PUT /api/facts/1")).toHaveLength(0);
});

test("a refused edit shows the hub's sentence and keeps the editor open", async () => {
  const sentence = "Write the fact first.";
  open({
    "GET /api/facts": listing([fact()]),
    "PUT /api/facts/1": { status: 422, body: { detail: sentence } },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  const row = within(facts).getAllByRole("listitem")[0] as HTMLElement;
  fireEvent.input(within(row).getByLabelText("Fact"), {
    target: { value: "" },
  });
  fireEvent.click(within(row).getByRole("button", { name: "Save" }));
  expect(await within(facts).findByRole("alert")).toHaveTextContent(sentence);
  expect(within(row).getByRole("button", { name: "Save" })).toBeVisible();
});

test("Remove deletes the fact, says so and offers no Undo", async () => {
  const fetched = open({
    "GET /api/facts": listing([
      fact(),
      fact({ id: 2, name: "sync", text: "Sync is slow." }),
    ]),
    "DELETE /api/facts/1": { status: 204 },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", {
      name: /^Remove the fact about backup/,
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Fact removed.");
  });
  expect(within(toast()).queryByRole("button")).toBeNull();
  expect(fetched.to("DELETE /api/facts/1")).toHaveLength(1);
  const rows = within(facts).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("Sync is slow.");
  expect(
    within(facts).getByRole("button", { name: /^Remove the fact about sync/ }),
  ).toHaveFocus();
});

test("removing the last fact shows the empty sentence", async () => {
  open({
    "GET /api/facts": listing([fact()]),
    "DELETE /api/facts/1": { status: 204 },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", {
      name: /^Remove the fact about backup/,
    }),
  );
  expect(await within(facts).findByText(NONE_YET)).toHaveFocus();
});

test("a refused removal shows the sentence and reads the list again", async () => {
  const fetched = open({
    "GET /api/facts": [listing([fact()]), listing([])],
    "DELETE /api/facts/1": { status: 404, body: { detail: "No such fact." } },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", {
      name: /^Remove the fact about backup/,
    }),
  );
  expect(await within(facts).findByRole("alert")).toHaveTextContent(
    "No such fact.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/facts")).toHaveLength(2);
  });
  expect(within(facts).queryByRole("listitem")).toBeNull();
});

test("a list that cannot be read says so and can be tried again", async () => {
  open({
    "GET /api/facts": [
      { status: 500, body: { detail: "The hub could not read the facts." } },
      listing([fact()]),
    ],
  });
  const facts = await screen.findByRole("region", { name: "Facts" });
  expect(await within(facts).findByRole("alert")).toHaveTextContent(
    "The hub could not read the facts.",
  );
  fireEvent.click(within(facts).getByRole("button", { name: "Try again" }));
  expect(await within(facts).findByText(/nightly backup/)).toBeVisible();
});

test("an accepted fact suggestion reads the facts again", async () => {
  const offered = {
    id: 1,
    kind: "fact",
    status: "open",
    title: "Remember a fact about backup on nas",
    why: "You gave this reason when you resolved an issue.",
    proposal: { text: "The backup runs <b>nightly</b>." },
    created_ms: Date.now() - 3_600_000,
    decided_ms: null,
    revision: 0,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "backup" },
  };
  const accepted = {
    ...offered,
    status: "accepted",
    revision: 1,
    undoable: true,
  };
  const fetched = open({
    "GET /api/suggestions": [
      { body: { open: [offered], open_total: 1, recent: [], notes: [] } },
      { body: { open: [], open_total: 0, recent: [accepted], notes: [] } },
    ],
    "POST /api/suggestions/1/accept": { body: accepted },
    "GET /api/facts": [
      listing([]),
      listing([
        fact({ origin: "suggestion", text: "The backup runs nightly." }),
      ]),
    ],
  });
  const facts = await panel();
  // The card shows the text it would keep, as text and as a quoted line.
  const card = (
    await screen.findByRole("region", { name: "Suggestions (1)" })
  ).querySelector("li") as HTMLElement;
  expect(card).toHaveTextContent("“The backup runs <b>nightly</b>.”");
  expect(card.querySelector("b")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: `Accept ${offered.title}` }),
  );
  expect(
    await within(facts).findByText("From a suggestion you accepted."),
  ).toBeVisible();
  expect(fetched.to("GET /api/facts")).toHaveLength(2);
});

test("a suggestion of another kind shows no quoted line", async () => {
  open({
    "GET /api/facts": listing([]),
    "GET /api/suggestions": {
      body: {
        open: [
          {
            id: 1,
            kind: "ignore_pattern",
            status: "open",
            title: "Ignore WARN cache miss on app",
            why: "Seen often.",
            proposal: { text: "not shown" },
            created_ms: Date.now() - 3_600_000,
            decided_ms: null,
            revision: 0,
            source: { id: 1, name: "nas" },
            stream: { id: 11, name: "app" },
          },
        ],
        open_total: 1,
        recent: [],
        notes: [],
      },
    },
  });
  const card = (
    await screen.findByRole("region", { name: "Suggestions (1)" })
  ).querySelector("li") as HTMLElement;
  expect(card).not.toHaveTextContent("not shown");
});
