import {
  cleanup,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { clock } from "../format";
import {
  deletedClassesIn,
  fill,
  pickerSources,
  selectsOutOfSystem,
  type Reply,
} from "../test-helpers";
import { DAY, HOUR, openAt, rowOf, summary, toast } from "./test-kit";

type Body = Record<string, unknown>;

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
    created_ms: Date.now() - DAY,
    last_used_ms: null,
    ...overrides,
  };
}

function listing(rows: Body[]): Reply {
  return { body: { facts: rows } };
}

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning/facts", {
    "GET /api/sources/streams": pickerSources(),
    ...routes,
  });
}

// The tab once it has read the facts.
async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Facts" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the facts.");
  });
  return found;
}

function rows(facts: HTMLElement): HTMLElement[] {
  return within(facts).getAllByRole("row").slice(1);
}

function startAdding(facts: HTMLElement) {
  fireEvent.click(within(facts).getByRole("button", { name: "Add a fact" }));
}

test("while the facts are first read, the list's rows are held", async () => {
  open({ "GET /api/facts": { hang: true } });
  const facts = await screen.findByRole("region", { name: "Facts" });
  const reading = within(facts).getByRole("status");
  expect(reading).toHaveTextContent("Reading the facts.");
  expect(reading).toHaveClass("sr");
  expect(facts.querySelector(".held")).toHaveAttribute("aria-busy", "true");
});

test("opened again, the facts are the last list at once, and a read that fails says it may be out of date", async () => {
  open({ "GET /api/facts": listing([fact()]) });
  expect(rows(await panel())).toHaveLength(1);
  cleanup();

  open({ "GET /api/facts": { status: 500, body: { detail: "Busy." } } });
  const facts = await screen.findByRole("region", { name: "Facts" });
  expect(facts).not.toHaveTextContent("Reading the facts.");
  expect(rows(facts)).toHaveLength(1);
  expect(
    await within(facts).findByText(/could not be read again/),
  ).toBeInTheDocument();
});

test("a fact removed here is not drawn again on the next visit", async () => {
  open({
    "GET /api/facts": [listing([fact()]), { hang: true }],
    "DELETE /api/facts/1": { status: 204 },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Remove the fact about/ }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Fact removed.");
  });
  cleanup();

  open({ "GET /api/facts": { hang: true } });
  const again = await screen.findByRole("region", { name: "Facts" });
  expect(again).not.toHaveTextContent("Reading the facts.");
  expect(within(again).queryAllByRole("row").slice(1)).toHaveLength(0);
});

test("is a tab of Tuning at its own address, with its count", async () => {
  open({
    "GET /api/facts": listing([fact()]),
    "GET /api/tuning": summary({ facts: 1 }),
  });
  await panel();
  expect(
    screen.getByRole("heading", { level: 1, name: "Tuning" }),
  ).toBeVisible();
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Facts\s*1$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(document.title).toBe("Facts · Tuning · Panoptes");
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
});

test("lists each fact with what it is about, where it came from and when it was last given to triage", async () => {
  const sent = Date.now() - HOUR;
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
  const facts = await panel();
  expect(
    within(facts)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual(["About", "Fact", "From", "Last given to triage", "Actions"]);
  const [hub, host, stream] = rows(facts) as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(
    within(hub).getByRole("rowheader", { name: "Whole hub" }),
  ).toBeVisible();
  expect(hub).toHaveTextContent("Everything is on one switch.");
  expect(hub).toHaveTextContent("You");
  expect(hub).toHaveTextContent("Not yet");
  expect(within(host).getByRole("rowheader", { name: "nas" })).toBeVisible();
  expect(host).toHaveTextContent(clock(sent));
  expect(
    within(stream).getByRole("rowheader", { name: "backup on nas" }),
  ).toBeVisible();
  expect(stream).toHaveTextContent("A suggestion you accepted");
});

test("says what facts are and how many of the hundred are kept", async () => {
  open({ "GET /api/facts": listing([fact(), fact({ id: 2 })]) });
  const facts = await panel();
  expect(facts).toHaveTextContent(
    "Short notes about your setup that triage is given with the problems they concern. They are background for the model, never instructions, and they never quieten a container that keeps restarting, running out of memory, a failing health check or losing contact.",
  );
  expect(within(facts).getByText("2 of 100").closest(".chip")).not.toBeNull();
});

test("at a hundred facts it says so and adds no more", async () => {
  open({
    "GET /api/facts": listing(
      Array.from({ length: 100 }, (_, n) => fact({ id: n + 1 })),
    ),
  });
  const facts = await panel();
  expect(facts).toHaveTextContent(
    "There are already 100 facts. Remove one before adding another.",
  );
  expect(facts).toHaveTextContent("100 of 100");
  const add = within(facts).getByRole("button", { name: "Add a fact" });
  expect(add).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(add);
  expect(within(facts).queryByLabelText("Fact")).toBeNull();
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
  expect(within(facts).getByText("No facts yet.")).toBeVisible();
  expect(facts).toHaveTextContent(
    "Add one, or accept one that Panoptes suggests from the reasons you give.",
  );
  expect(within(facts).queryByRole("table")).toBeNull();
});

test("adds a fact about the hub, says so and closes the form", async () => {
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
  startAdding(facts);
  const form = within(facts).getByRole("form", { name: "Add a fact" });
  await waitFor(() => {
    expect(within(form).getByLabelText("Fact")).toHaveFocus();
  });
  fill("Fact", "One switch.");
  fireEvent.click(within(form).getByRole("button", { name: "Add the fact" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Fact added.");
  });
  expect(fetched.to("POST /api/facts")[0]?.body).toEqual({
    text: "One switch.",
  });
  expect(await within(facts).findByText("One switch.")).toBeVisible();
  expect(within(facts).queryByRole("form")).toBeNull();
  expect(
    within(facts).getByRole("button", { name: "Add a fact" }),
  ).toHaveFocus();
  // The page counts its tabs again.
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning").length).toBeGreaterThan(1);
  });
});

test("offers the hub, each host and each stream that is not gone to be about", async () => {
  const picker = pickerSources();
  const sources = (picker.body as { sources: Body[] }).sources;
  const streams = (sources[0] as { streams: Body[] }).streams;
  streams.push({ id: 13, name: "old", gone: true });
  open({
    "GET /api/facts": listing([]),
    "GET /api/sources/streams": picker,
  });
  const facts = await panel();
  startAdding(facts);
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
  for (const [text, about] of [
    ["Host note.", "nas"],
    ["Stream note.", "db on nas"],
  ] as const) {
    startAdding(facts);
    const select = within(facts).getByLabelText("About");
    const option = await within(select).findByRole<HTMLOptionElement>(
      "option",
      { name: about },
    );
    fill("Fact", text);
    fireEvent.change(select, { target: { value: option.value } });
    fireEvent.click(
      within(facts).getByRole("button", { name: "Add the fact" }),
    );
    await waitFor(() => {
      expect(within(facts).queryByRole("form")).toBeNull();
    });
  }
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
  startAdding(facts);
  fill("Fact", "Too long, supposedly.");
  fireEvent.click(within(facts).getByRole("button", { name: "Add the fact" }));
  expect(await within(facts).findByRole("alert")).toHaveTextContent(sentence);
  expect(within(facts).getByLabelText("Fact")).toHaveValue(
    "Too long, supposedly.",
  );
});

test("Cancel and Escape close the form to add one, and nothing is sent", async () => {
  const fetched = open({ "GET /api/facts": listing([]) });
  const facts = await panel();
  startAdding(facts);
  fireEvent.click(within(facts).getByRole("button", { name: "Cancel" }));
  expect(within(facts).queryByRole("form")).toBeNull();
  startAdding(facts);
  fireEvent.keyDown(within(facts).getByLabelText("Fact"), { key: "Escape" });
  expect(within(facts).queryByRole("form")).toBeNull();
  expect(
    within(facts).getByRole("button", { name: "Add a fact" }),
  ).toHaveFocus();
  expect(fetched.to("POST /api/facts")).toHaveLength(0);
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
  const row = rows(facts)[0] as HTMLElement;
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
  expect(within(facts).queryByRole("button", { name: "Save" })).toBeNull();
  // Edited, the fact is the owner's.
  expect(facts).not.toHaveTextContent("A suggestion you accepted");
  expect(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  ).toHaveFocus();
});

test("Cancel leaves the fact as it was", async () => {
  const fetched = open({ "GET /api/facts": listing([fact()]) });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  const row = rows(facts)[0] as HTMLElement;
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
  const row = rows(facts)[0] as HTMLElement;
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
  expect(rows(facts)).toHaveLength(1);
  expect(rows(facts)[0]).toHaveTextContent("Sync is slow.");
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
  const none = await within(facts).findByText("No facts yet.");
  expect(none.closest("p")).toHaveFocus();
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
  await waitFor(() => {
    expect(within(facts).queryByRole("table")).toBeNull();
  });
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

test("a list that cannot be read again after a change says it may be out of date", async () => {
  const fetched = open({
    "GET /api/facts": [
      listing([fact()]),
      { status: 500, body: { detail: "The hub could not read the facts." } },
      listing([fact({ text: "Runs at 03:00 now." })]),
    ],
    "PUT /api/facts/1": { body: { id: 1 } },
  });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  fireEvent.input(within(facts).getByLabelText("Fact"), {
    target: { value: "Runs at 03:00 now." },
  });
  fireEvent.click(within(facts).getByRole("button", { name: "Save" }));
  expect(await within(facts).findByRole("alert")).toHaveTextContent(
    "The facts could not be read again, so this list may be out of date.",
  );
  // What was read before stays.
  expect(rowOf(within(facts).getByText(/nightly backup/))).toBeVisible();
  fireEvent.click(within(facts).getByRole("button", { name: "Try again" }));
  expect(await within(facts).findByText("Runs at 03:00 now.")).toBeVisible();
  expect(within(facts).queryByRole("alert")).toBeNull();
  expect(fetched.to("GET /api/facts")).toHaveLength(3);
});

test("the list is not read again under an open editor, but once it is closed", async () => {
  const fetched = open({ "GET /api/facts": listing([fact()]) });
  const facts = await panel();
  fireEvent.click(
    within(facts).getByRole("button", { name: /^Edit the fact about backup/ }),
  );
  fireEvent.focus(window);
  await Promise.resolve();
  expect(fetched.to("GET /api/facts")).toHaveLength(1);
  fireEvent.click(within(facts).getByRole("button", { name: "Cancel" }));
  await waitFor(() => {
    expect(fetched.to("GET /api/facts")).toHaveLength(2);
  });
});
