import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { beforeEach, expect, test } from "vitest";

import { clock } from "../format";
import { deletedClassesIn, pinClock } from "../test-helpers";
import { byWords, type Entry, sinceWords, whatWords } from "./ledger";
import { DAY, HOUR, openAt, rowOf } from "./test-kit";

beforeEach(() => {
  pinClock();
});

function entry(overrides: Partial<Entry> = {}): Entry {
  return {
    kind: "rule",
    at_ms: Date.now() - 3 * DAY,
    by: "owner",
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    what: { rule: "regex", value: "cache (hit|miss)", note: null },
    since: { matches: 1204, last_matched_ms: Date.now() - 2 * DAY },
    ...overrides,
  };
}

function open(entries: Entry[], total = entries.length) {
  return openAt("/tuning/learning", {
    "GET /api/tuning/ledger": { body: { entries, total } },
  });
}

async function panel(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "What has been changed" });
}

test("lists each change with when, what, who and what it has done since", async () => {
  const fetched = open([
    entry(),
    entry({
      kind: "pin",
      by: "trial",
      at_ms: Date.now() - DAY,
      stream: { id: 12, name: "runner-1" },
      source: { id: 2, name: "build-1" },
      what: { pin: "digest" },
      since: { held: 2, escalated: 0 },
    }),
  ]);
  const table = await within(await panel()).findByRole("table", {
    name: "Changes",
  });
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent),
  ).toEqual(["When", "What", "By", "Since then"]);
  const rule = rowOf(
    within(table).getByText(
      "Ignore lines matching cache (hit|miss) on app on nas",
    ),
  );
  expect(
    within(rule)
      .getAllByRole("cell")
      .map((cell) => cell.textContent),
  ).toEqual([
    clock(Date.now() - 3 * DAY),
    "You",
    "Taken 1,204 lines, the last 2 days ago",
  ]);
  const pin = rowOf(
    within(table).getByText("runner-1 on build-1 pinned to the digest"),
  );
  expect(pin).toHaveTextContent("Panoptes, on trial");
  expect(pin).toHaveTextContent("Holding 2 open issues back");
  expect(fetched.to("GET /api/tuning/ledger")[0]?.path).toBe(
    "/api/tuning/ledger?offset=0&limit=20",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("words what each kind of change is", () => {
  const what = (overrides: Partial<Entry>) => whatWords(entry(overrides));
  expect(what({})).toBe("Ignore lines matching cache (hit|miss) on app on nas");
  expect(
    what({
      what: { rule: "regex", value: "health" },
      source: null,
      stream: null,
    }),
  ).toBe("Ignore lines matching health on every host");
  expect(what({ what: { rule: "stream", value: "" } })).toBe(
    "Ignore everything from app on nas",
  );
  expect(what({ what: { rule: "title", value: "ERROR job <n> failed" } })).toBe(
    "Ignore the pattern ERROR job <n> failed on app on nas",
  );
  expect(what({ kind: "fact", what: { text: "Backups run nightly." } })).toBe(
    "Fact about app on nas: “Backups run nightly.”",
  );
  expect(
    what({
      kind: "fact",
      what: { text: "The NAS sleeps at night." },
      source: null,
      stream: null,
    }),
  ).toBe("Fact about the whole hub: “The NAS sleeps at night.”");
  expect(
    what({
      kind: "quiet_hours",
      what: { days: ["mon", "sun"], start: "01:30", minutes: 120 },
    }),
  ).toBe("Quiet hours for app on nas: Mon and Sun from 01:30, for 2 h");
  expect(
    what({
      kind: "quiet_hours",
      stream: null,
      what: {
        days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        start: "23:45",
        minutes: 45,
      },
    }),
  ).toBe("Quiet hours for nas: every day from 23:45, for 45 min");
  expect(what({ kind: "pin", what: { pin: "digest" } })).toBe(
    "app on nas pinned to the digest",
  );
  expect(what({ kind: "pin", what: { pin: "alert" } })).toBe(
    "app on nas pinned to alert",
  );
  expect(what({ kind: "pin", what: { pin: "ignore" } })).toBe(
    "app on nas pinned to noise",
  );
  expect(what({ kind: "routine", what: { name: "Nightly backup" } })).toBe(
    "Routine Nightly backup on app on nas",
  );
  expect(
    what({
      kind: "watch",
      what: { scope: "topic", title: "Disk space", loud: "alert" },
    }),
  ).toBe("Watch on anything about “Disk space”: an alert");
  expect(
    what({
      kind: "watch",
      what: { scope: "issue", title: "Backup <b>failed</b>", loud: "digest" },
    }),
  ).toBe("Watch on “Backup <b>failed</b>”: the digest");
  expect(
    what({ kind: "rule_removed", what: { title: "Stop ignoring deprecated" } }),
  ).toBe("Stop ignoring deprecated");
  // A kind from a later hub is not guessed at.
  expect(what({ kind: "something_new", what: {} })).toBe("A change");
});

test("words who made each change", () => {
  expect(byWords("owner")).toBe("You");
  expect(byWords("accepted")).toBe("A suggestion you accepted");
  expect(byWords("panoptes")).toBe("Panoptes");
  expect(byWords("trial")).toBe("Panoptes, on trial");
  expect(byWords("someone_new")).toBe("");
});

test("words what each change has done since, and nothing where nothing can be counted", () => {
  const now = Date.now();
  const since = (overrides: Partial<Entry>) =>
    sinceWords(entry(overrides), now);
  expect(since({ since: { matches: 1, last_matched_ms: now - HOUR } })).toBe(
    "Taken 1 line, the last today",
  );
  expect(since({ since: { matches: 0, last_matched_ms: null } })).toBe(
    "Has matched nothing yet",
  );
  expect(
    since({ kind: "fact", since: { uses: 12, last_used_ms: now - DAY } }),
  ).toBe("Sent with 12 assessments, the last yesterday");
  expect(since({ kind: "fact", since: { uses: 0, last_used_ms: null } })).toBe(
    "Not sent yet",
  );
  expect(since({ kind: "quiet_hours", since: { held: 6, stopped: 4 } })).toBe(
    "Held 6 alerts, of which 4 stopped before the hours ended",
  );
  expect(since({ kind: "quiet_hours", since: { held: 1, stopped: 0 } })).toBe(
    "Held 1 alert",
  );
  expect(since({ kind: "quiet_hours", since: { held: 0, stopped: 0 } })).toBe(
    "Has held nothing yet",
  );
  expect(
    since({
      kind: "pin",
      what: { pin: "digest" },
      since: { held: 2, escalated: 1 },
    }),
  ).toBe("Holding 2 open issues back; 1 issue got worse since");
  expect(
    since({
      kind: "pin",
      what: { pin: "digest" },
      since: { held: 0, escalated: 0 },
    }),
  ).toBe("Holding nothing back now");
  expect(since({ kind: "pin", what: { pin: "alert" }, since: {} })).toBe("");
  expect(since({ kind: "routine", since: { missed: 2 } })).toBe(
    "2 runs did not come",
  );
  expect(since({ kind: "routine", since: { missed: 0 } })).toBe(
    "No run has been missed",
  );
  expect(since({ kind: "fact_removed", since: {} })).toBe("");
});

test("text from a rule, a fact or a routine is shown as text", async () => {
  open([
    entry({
      kind: "fact",
      what: { text: "<b>bold</b> <script>x</script>" },
    }),
  ]);
  const shown = await panel();
  await within(shown).findByText(/Fact about app on nas/);
  expect(shown.querySelector("b, script")).toBeNull();
  expect(shown).toHaveTextContent("<b>bold</b> <script>x</script>");
});

test("says so when nothing has been changed", async () => {
  open([]);
  expect(
    await within(await panel()).findByText(
      "Nothing has been changed yet: no rule, fact, pin, quiet hours, routine or watch.",
    ),
  ).toBeInTheDocument();
  expect(within(await panel()).queryByRole("table")).toBeNull();
});

test("shows more of a long ledger when asked", async () => {
  const first = Array.from({ length: 20 }, (_, n) =>
    entry({
      at_ms: Date.now() - n * HOUR,
      what: { rule: "regex", value: `rule ${String(n)}` },
    }),
  );
  const fetched = openAt("/tuning/learning", {
    "GET /api/tuning/ledger?offset=0&limit=20": {
      body: { entries: first, total: 21 },
    },
    "GET /api/tuning/ledger?offset=20&limit=20": {
      body: {
        entries: [entry({ what: { rule: "regex", value: "the last rule" } })],
        total: 21,
      },
    },
  });
  const shown = await panel();
  expect(await within(shown).findByText("20 of 21 shown.")).toBeInTheDocument();
  fireEvent.click(within(shown).getByRole("button", { name: "Show more" }));
  await within(shown).findByText(/the last rule/);
  expect(within(shown).getAllByRole("row")).toHaveLength(22);
  expect(within(shown).queryByRole("button", { name: "Show more" })).toBeNull();
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning/ledger")).toHaveLength(2);
  });
});

test("a read that fails says so and can be tried again", async () => {
  openAt("/tuning/learning", {
    "GET /api/tuning/ledger": [
      { status: 500, body: { detail: "The hub could not answer." } },
      { body: { entries: [entry()], total: 1 } },
    ],
  });
  const shown = await panel();
  expect(await within(shown).findByRole("alert")).toHaveTextContent(
    "The hub could not answer.",
  );
  fireEvent.click(within(shown).getByRole("button", { name: "Try again" }));
  expect(await within(shown).findByRole("table")).toBeInTheDocument();
});
