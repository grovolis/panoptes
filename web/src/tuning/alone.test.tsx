import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { beforeEach, expect, test } from "vitest";

import { clock, dateOf } from "../format";
import { deletedClassesIn, pinClock, type Reply } from "../test-helpers";
import { aloneWords } from "./suggestions";
import { DAY, HOUR, openAt, toast } from "./test-kit";

type Body = Record<string, unknown>;

beforeEach(() => {
  pinClock();
});

const BEGUN = { on: true, since_ms: 1, noticed: true };

function suggestion(overrides: Body = {}): Body {
  return {
    id: 1,
    kind: "calibration",
    status: "open",
    title: "Send the log issues of runner-1 to the digest only",
    why: "3 alerts in 30 days; after 3 of them you muted the issue.",
    proposal: { pin: "digest" },
    evidence: {},
    created_ms: Date.now() - 2 * DAY,
    decided_ms: null,
    revision: 0,
    undoable: false,
    source: { id: 1, name: "build-1" },
    stream: { id: 11, name: "runner-1" },
    decided_by: null,
    trial_until_ms: null,
    trial_ended_ms: null,
    trial_end: null,
    ...overrides,
  };
}

function made(overrides: Body = {}): Body {
  return suggestion({
    status: "accepted",
    decided_by: "panoptes",
    decided_ms: Date.now() - 5 * HOUR,
    revision: 1,
    undoable: true,
    ...overrides,
  });
}

function trial(overrides: Body = {}): Body {
  return made({ trial_until_ms: Date.now() + 13 * DAY, ...overrides });
}

function fact(id: number, text: string, stream: string | null): Body {
  return suggestion({
    id,
    kind: "fact",
    title: `Remember a fact about ${stream ?? "nas"}`,
    why: "Suggested by the model from 3 reasons you gave.",
    proposal: { text },
    source: { id: 1, name: "nas" },
    stream: stream === null ? null : { id: 20 + id, name: stream },
  });
}

function listing(overrides: Body = {}): Reply {
  const open = (overrides.open as Body[] | undefined) ?? [];
  return {
    body: {
      open,
      open_total: open.length,
      recent: [],
      notes: [],
      alone: [],
      acting: BEGUN,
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

async function done(): Promise<HTMLElement> {
  return within(await panel()).findByRole("list", {
    name: "Done without you",
  });
}

test("the tab has two parts, what needs the owner and what was done without them", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [suggestion({ kind: "reflection" })],
      alone: [trial({ id: 2 })],
    }),
  });
  const shown = await panel();
  await within(shown).findByRole("list", { name: "Done without you" });
  expect(
    within(shown)
      .getAllByRole("heading", { level: 2 })
      .map((heading) => heading.textContent),
  ).toEqual([
    "Needs you",
    "Send the log issues of runner-1 to the digest only",
    "Done without you",
  ]);
  expect(shown).toHaveTextContent(
    "What could hide a problem for good, or what a model wrote.",
  );
  expect(shown).toHaveTextContent(
    "Nothing in this list is applied until you accept it.",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("a change on trial says until when, why it was made and how it ends, with Keep for good and Undo", async () => {
  const one = trial();
  open({ "GET /api/suggestions": listing({ alone: [one] }) });
  const [row] = within(await done()).getAllByRole("listitem");
  expect(row).toHaveTextContent(
    "Send the log issues of runner-1 to the digest only",
  );
  expect(row).toHaveTextContent(
    `On trial until ${dateOf(one.trial_until_ms as number)}`,
  );
  expect(row).toHaveTextContent(
    "3 alerts in 30 days; after 3 of them you muted the issue.",
  );
  expect(row).toHaveTextContent(
    `Made ${clock(one.decided_ms as number)}. It is taken back by itself if runner-1 on build-1 gets worse, and kept on ${dateOf(one.trial_until_ms as number)} if not.`,
  );
  expect(
    within(row as HTMLElement)
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label")),
  ).toEqual([
    "Keep Send the log issues of runner-1 to the digest only for good",
    "Undo Send the log issues of runner-1 to the digest only",
  ]);
});

test("words what became of each change made alone", () => {
  const at = new Date(2026, 11, 10, 3, 30).getTime();
  const until = new Date(2026, 11, 24, 3, 30).getTime();
  const ended = new Date(2026, 11, 12, 3, 30).getTime();
  const say = (overrides: Body) =>
    aloneWords(
      made({ decided_ms: at, ...overrides }) as never,
      new Date(2026, 11, 13, 9).getTime(),
    );
  expect(say({})).toBe("Made 10 Dec 03:30.");
  expect(say({ trial_until_ms: until })).toBe(
    "Made 10 Dec 03:30. It is taken back by itself if runner-1 on build-1 gets worse, and kept on 24 Dec if not.",
  );
  expect(
    say({ trial_until_ms: until, trial_ended_ms: ended, trial_end: "kept" }),
  ).toBe("You kept it for good 12 Dec 03:30.");
  expect(
    say({ trial_until_ms: until, trial_ended_ms: ended, trial_end: "clean" }),
  ).toBe("Kept 12 Dec 03:30: its trial ended with nothing against it.");
  expect(
    say({ trial_until_ms: until, trial_ended_ms: ended, trial_end: "changed" }),
  ).toBe(
    "You changed it yourself, so its trial ended 12 Dec 03:30 and what you set stands.",
  );
  expect(
    say({
      status: "dismissed",
      decided_ms: ended,
      trial_until_ms: until,
      trial_ended_ms: ended,
      trial_end: "worse",
    }),
  ).toBe(
    "Taken back 12 Dec 03:30: runner-1 on build-1 got worse during its trial.",
  );
  expect(
    say({
      status: "dismissed",
      decided_ms: ended,
      trial_until_ms: until,
      trial_ended_ms: ended,
      trial_end: "undone",
    }),
  ).toBe("You took it back 12 Dec 03:30.");
  expect(say({ status: "dismissed", decided_ms: ended })).toBe(
    "You took it back 12 Dec 03:30.",
  );
  // A change about no one stream names none.
  expect(say({ trial_until_ms: until, stream: null, source: null })).toBe(
    "Made 10 Dec 03:30. It is taken back by itself if it gets worse, and kept on 24 Dec if not.",
  );
});

test("a change that is no trial has only Undo, and one taken back or changed has no button", async () => {
  open({
    "GET /api/suggestions": listing({
      alone: [
        made({ id: 2, kind: "stale_rule", title: "Delete a rule gone quiet" }),
        made({
          id: 3,
          title: "Quiet hours for scheduler",
          status: "dismissed",
          undoable: false,
          trial_until_ms: Date.now() + DAY,
          trial_ended_ms: Date.now() - HOUR,
          trial_end: "worse",
        }),
        made({
          id: 4,
          title: "Send the log issues of db to the digest only",
          trial_until_ms: Date.now() + DAY,
          trial_ended_ms: Date.now() - HOUR,
          trial_end: "changed",
        }),
      ],
    }),
  });
  const rows = within(await done()).getAllByRole("listitem");
  expect(
    rows.map((row) =>
      within(row)
        .queryAllByRole("button")
        .map((button) => button.textContent),
    ),
  ).toEqual([["Undo"], [], []]);
  expect(rows[0]).not.toHaveTextContent("On trial");
});

test("Keep for good posts the trial as it was shown and reads the list again", async () => {
  const one = trial();
  const kept = trial({
    revision: 2,
    trial_ended_ms: Date.now(),
    trial_end: "kept",
  });
  const fetched = open({
    "GET /api/suggestions": [
      listing({ alone: [one] }),
      listing({ alone: [kept] }),
    ],
    "POST /api/suggestions/1/keep": { body: kept },
  });
  fireEvent.click(
    await within(await done()).findByRole("button", {
      name: "Keep Send the log issues of runner-1 to the digest only for good",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/1/keep")[0]?.body).toEqual({
      revision: 1,
    });
  });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Kept for good.");
  });
  await within(await done()).findByText(/You kept it for good/);
  expect(
    within(await done()).queryByRole("button", { name: /^Keep/ }),
  ).toBeNull();
});

test("Undo takes a change made alone back and says it will not be made again", async () => {
  const one = trial();
  const undone = trial({
    status: "dismissed",
    revision: 2,
    undoable: false,
    trial_ended_ms: Date.now(),
    trial_end: "undone",
  });
  const fetched = open({
    "GET /api/suggestions": [
      listing({ alone: [one] }),
      listing({ alone: [undone] }),
    ],
    "POST /api/suggestions/1/undo": { body: undone },
  });
  fireEvent.click(
    await within(await done()).findByRole("button", {
      name: "Undo Send the log issues of runner-1 to the digest only",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/1/undo")[0]?.body).toEqual({
      revision: 1,
    });
  });
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "Taken back. Panoptes will not make this change again for 90 days.",
    );
  });
  await within(await done()).findByText(/You took it back/);
});

test("a refused Keep says why and reads the list again", async () => {
  const fetched = open({
    "GET /api/suggestions": listing({ alone: [trial()] }),
    "POST /api/suggestions/1/keep": {
      status: 409,
      body: { detail: "This change is not on trial." },
    },
  });
  fireEvent.click(
    await within(await done()).findByRole("button", { name: /^Keep/ }),
  );
  expect(await within(await panel()).findByRole("alert")).toHaveTextContent(
    "This change is not on trial.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/suggestions").length).toBeGreaterThan(1);
  });
});

test("the rule Panoptes acts by stands beside the switch that turns it off", async () => {
  const fetched = open({
    "GET /api/suggestions": [
      listing(),
      listing({ acting: { ...BEGUN, on: false } }),
    ],
    "PUT /api/suggestions/alone": { body: { ...BEGUN, on: false } },
  });
  const shown = await panel();
  const acting = await within(shown).findByRole("group", {
    name: "Changes without asking",
  });
  expect(within(acting).getByRole("button", { name: "On" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(shown).toHaveTextContent(
    "Panoptes makes a change by itself only when it makes it louder, or quieter in a way that ends by itself: a trial of 14 days, taken back at once if the service gets worse. Anything that could hide a problem for good, and anything a model wrote, waits for you above.",
  );
  expect(shown).toHaveTextContent("It has changed nothing in the last week.");
  fireEvent.click(within(acting).getByRole("button", { name: "Off" }));
  await waitFor(() => {
    expect(fetched.to("PUT /api/suggestions/alone")[0]?.body).toEqual({
      on: false,
    });
  });
  await waitFor(() => {
    expect(within(acting).getByRole("button", { name: "Off" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
  expect(shown).toHaveTextContent(
    "Panoptes asks before every change. A trial already going still runs to its end.",
  );
  expect(shown).not.toHaveTextContent("What could hide a problem for good, or");
});

test("a hub that has not had its first night says when it begins", async () => {
  open({
    "GET /api/suggestions": listing({
      acting: { on: true, since_ms: null, noticed: false },
    }),
  });
  const shown = await panel();
  await within(shown).findByRole("group", { name: "Changes without asking" });
  expect(shown).toHaveTextContent(
    "It begins with its next night, which only says so in the digest; the first changes come the night after.",
  );
  expect(within(shown).queryByRole("note")).toBeNull();
});

test("says once that Panoptes now acts alone, until the owner puts it away", async () => {
  const fetched = open({
    "GET /api/suggestions": listing({
      acting: { on: true, since_ms: 5, noticed: false },
    }),
    "PUT /api/suggestions/alone": {
      body: { on: true, since_ms: 5, noticed: true },
    },
  });
  const note = await within(await panel()).findByRole("note");
  expect(note).toHaveTextContent(
    "Panoptes now makes some changes by itself. Those that are safe to make are made each night and listed under Done without you, where you can undo any of them or turn this off.",
  );
  fireEvent.click(within(note).getByRole("button", { name: "Got it" }));
  await waitFor(() => {
    expect(fetched.to("PUT /api/suggestions/alone")[0]?.body).toEqual({
      noticed: true,
    });
  });
  await waitFor(() => {
    expect(within(document.body).queryByRole("note")).toBeNull();
  });
});

test("neither a hub that was told, nor one that has it off, shows the notice", async () => {
  open({ "GET /api/suggestions": listing() });
  await within(await panel()).findByRole("group", {
    name: "Changes without asking",
  });
  expect(screen.queryByRole("note")).toBeNull();
});

test("several proposed facts fold into one card of rows, each kept or dropped by itself", async () => {
  const facts = [
    fact(5, "Backups run nightly.", "backup"),
    fact(6, "The NAS sleeps at night.", null),
    fact(7, "Renovate opens pull requests on Mondays.", "renovate"),
  ];
  const accepted = { ...facts[1], status: "accepted", revision: 1 };
  const fetched = open({
    "GET /api/suggestions": [
      listing({ open: [suggestion({ kind: "reflection", id: 9 }), ...facts] }),
      listing({
        open: [suggestion({ kind: "reflection", id: 9 }), facts[0], facts[2]],
      }),
    ],
    "POST /api/suggestions/6/accept": { body: accepted },
  });
  const shown = await panel();
  const heading = await within(shown).findByRole("heading", {
    name: "Remember 3 facts",
  });
  const folded = heading.closest("li") as HTMLElement;
  expect(folded).toHaveTextContent(
    "A model wrote these from the reasons you gave, so each waits for you. Triage is given a fact with every problem it assesses where the fact applies.",
  );
  const rows = within(
    within(folded).getByRole("list", { name: "Proposed facts" }),
  ).getAllByRole("listitem");
  expect(rows.map((row) => row.querySelector("q")?.textContent)).toEqual([
    "Backups run nightly.",
    "The NAS sleeps at night.",
    "Renovate opens pull requests on Mondays.",
  ]);
  expect(rows[0]).toHaveTextContent("About backup on nas");
  expect(rows[1]).toHaveTextContent("About nas");
  // Each fact has no card of its own.
  expect(
    within(shown).queryByRole("heading", {
      name: "Remember a fact about backup",
    }),
  ).toBeNull();
  fireEvent.click(
    within(rows[1] as HTMLElement).getByRole("button", {
      name: "Keep the fact: The NAS sleeps at night.",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/6/accept")[0]?.body).toEqual({
      revision: 0,
    });
  });
  await within(shown).findByRole("heading", { name: "Remember 2 facts" });
  expect(
    within(rows[0] as HTMLElement).getByRole("button", {
      name: "Drop the fact: Backups run nightly.",
    }),
  ).toBeInTheDocument();
});

test("one proposed fact keeps its own card", async () => {
  open({
    "GET /api/suggestions": listing({
      open: [fact(5, "Backups run nightly.", "backup")],
    }),
  });
  expect(
    await within(await panel()).findByRole("heading", {
      name: "Remember a fact about backup",
    }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Proposed facts" })).toBeNull();
});
